"""Georeferenced export of flood-detection results as GeoTIFF.

Writes FloodVision's binary "new flood" mask -- the same array already
rendered as ``new_flood_mask.png`` -- as a single-band, georeferenced
GeoTIFF that opens directly in GIS software (QGIS, ArcGIS Pro). This is
the write counterpart to :mod:`src.geotiff_loader` (read) and
:mod:`src.geotiff_compatibility` (compare); this module only writes.

Value convention:
    The exported raster reuses
    :class:`~src.change_detection.MaskComparison`'s existing convention
    verbatim -- ``0`` = no newly detected flood, ``255`` = newly
    detected flood -- so no pixel transformation happens here at all,
    only georeferencing is added around the same array that already
    produces ``new_flood_mask.png``.

NoData semantics:
    The output is written **without** a NoData value, even when the
    source raster defines one. The source's NoData marks *missing
    sensor data*; this mask is a derived two-class product where both
    ``0`` and ``255`` are equally valid, meaningful classifications.
    Reusing the source's NoData value (commonly ``0``) on this output
    would wrongly mark every "not flooded" pixel as missing data, which
    GIS software would then render as transparent/absent instead of as
    a real, negative detection result.

The NDWI/MNDWI comparison map (:func:`export_index_comparison_geotiff`)
is the one exception with a NoData value: its
:attr:`~src.spectral_index_comparison.IndexAgreement.INVALID` class
means "no comparison possible at this pixel", not a classification.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final

import numpy as np
import rasterio
from rasterio.errors import RasterioError

from src.exceptions import GeoTiffExportError
from src.geotiff_loader import GeoTiffMetadata
from src.mask_generator import MaskArray
from src.spectral_index_comparison import IndexAgreement, SpectralIndexComparison

logger = logging.getLogger(__name__)

#: GDAL driver used for the exported raster.
_DRIVER = "GTiff"

#: Pixel value -> meaning of the exported NDWI/MNDWI comparison map. The
#: pixel values are the :class:`IndexAgreement` values unchanged; this is
#: the single place that defines the exported legend.
INDEX_COMPARISON_LEGEND: Final[Mapping[IndexAgreement, str]] = MappingProxyType(
    {
        IndexAgreement.INVALID: "At least one index is invalid (NoData)",
        IndexAgreement.BOTH_WATER: "NDWI and MNDWI both detect water",
        IndexAgreement.NDWI_ONLY_WATER: "Only NDWI detects water",
        IndexAgreement.MNDWI_ONLY_WATER: "Only MNDWI detects water",
        IndexAgreement.NO_WATER: "Neither NDWI nor MNDWI detects water",
    }
)

#: NoData value of the comparison map: the INVALID class.
INDEX_COMPARISON_NODATA: Final[int] = int(IndexAgreement.INVALID)

#: Band description of the comparison map, shown by GIS software.
INDEX_COMPARISON_BAND_DESCRIPTION: Final[str] = "NDWI/MNDWI water agreement class"


def export_flood_mask_geotiff(
    mask: MaskArray,
    geo_metadata: GeoTiffMetadata,
    output_path: Path,
) -> Path:
    """Write a binary flood mask as a georeferenced single-band GeoTIFF.

    Args:
        mask: Binary flood mask, ``(height, width)`` uint8 with values
            ``0`` (no new flood) and ``255`` (new flood) -- the exact
            array underlying ``new_flood_mask.png``.
        geo_metadata: Metadata of the source GeoTIFF, providing the CRS,
            affine transform and raster dimensions used to georeference
            the output.
        output_path: Target ``.tif`` path; parent directories are
            created as needed.

    Returns:
        The path the GeoTIFF was written to (``output_path``).

    Raises:
        ValueError: If ``mask`` is not a 2-D uint8 array, or its shape
            does not match ``geo_metadata``'s dimensions -- a
            programmer-contract violation, not a runtime failure.
        GeoTiffExportError: If Rasterio or the filesystem cannot write
            the file (disk full, permission denied, invalid raster
            parameters).
    """
    _validate_mask_matches_metadata(mask, geo_metadata)
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(
            output_path,
            "w",
            driver=_DRIVER,
            width=geo_metadata.width,
            height=geo_metadata.height,
            count=1,
            dtype="uint8",
            crs=geo_metadata.crs,
            transform=geo_metadata.transform,
        ) as dataset:
            dataset.write(mask, 1)
    except (RasterioError, OSError) as error:
        raise GeoTiffExportError(output_path, str(error)) from error

    logger.info(
        "Georeferenced flood mask saved: %s (%d x %d px, CRS %s)",
        output_path,
        geo_metadata.width,
        geo_metadata.height,
        geo_metadata.crs_display,
    )
    return output_path


def export_spectral_index_geotiff(
    index_values: np.ndarray,
    geo_metadata: GeoTiffMetadata,
    output_path: Path,
) -> Path:
    """Write a spectral index raster (NDWI or MNDWI) as a georeferenced GeoTIFF.

    Unlike :func:`export_flood_mask_geotiff`, this writes the raw
    continuous index values -- not a binary classification -- as a
    single-band float32 raster, so it opens in GIS software with its
    actual [-1, 1]-ish values intact for further analysis (custom
    thresholds, overlays with other layers, etc.), rather than only the
    already-thresholded PNG preview.

    NoData semantics differ from the flood mask on purpose: a NaN entry
    here genuinely means "no index value could be computed for this
    pixel" (e.g. it was outside the source raster's valid-data mask),
    not a meaningful third classification -- so NaN is written as this
    raster's NoData value, unlike the flood mask's deliberate choice not
    to define one.

    Args:
        index_values: NDWI/MNDWI raster, ``(height, width)`` float array,
            typically in ``[-1, 1]`` with NaN at invalid pixels -- the
            same array ``colorize_spectral_index`` renders as PNG.
        geo_metadata: Metadata of the source GeoTIFF, providing the CRS,
            affine transform and raster dimensions used to georeference
            the output.
        output_path: Target ``.tif`` path; parent directories are
            created as needed.

    Returns:
        The path the GeoTIFF was written to (``output_path``).

    Raises:
        ValueError: If ``index_values`` is not a 2-D floating-point
            array, or its shape does not match ``geo_metadata``'s
            dimensions -- a programmer-contract violation, not a
            runtime failure.
        GeoTiffExportError: If Rasterio or the filesystem cannot write
            the file (disk full, permission denied, invalid raster
            parameters).
    """
    _validate_index_matches_metadata(index_values, geo_metadata)
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(
            output_path,
            "w",
            driver=_DRIVER,
            width=geo_metadata.width,
            height=geo_metadata.height,
            count=1,
            dtype="float32",
            crs=geo_metadata.crs,
            transform=geo_metadata.transform,
            nodata=float("nan"),
        ) as dataset:
            dataset.write(index_values.astype(np.float32), 1)
    except (RasterioError, OSError) as error:
        raise GeoTiffExportError(output_path, str(error)) from error

    logger.info(
        "Georeferenced spectral index saved: %s (%d x %d px, CRS %s)",
        output_path,
        geo_metadata.width,
        geo_metadata.height,
        geo_metadata.crs_display,
    )
    return output_path


def export_index_comparison_geotiff(
    comparison: SpectralIndexComparison,
    geo_metadata: GeoTiffMetadata,
    output_path: Path,
) -> Path:
    """Write an NDWI/MNDWI comparison map as a georeferenced GeoTIFF.

    Writes :attr:`SpectralIndexComparison.classes` unchanged as a single
    ``uint8`` band: the pixel values are the :class:`IndexAgreement`
    values (see :data:`INDEX_COMPARISON_LEGEND`), with no recalculation,
    scaling or resampling.

    ``INVALID`` (``0``) is set as the band's NoData value, so GIS software
    shows pixels without a valid comparison as absent. The four real
    classes -- including "neither detects water" and the two
    disagreement classes -- stay valid raster values.

    The file carries its own legend, readable with Rasterio:

    * band description: :data:`INDEX_COMPARISON_BAND_DESCRIPTION`;
    * band tags ``CLASS_<value>`` (class name, e.g. ``NDWI_ONLY_WATER``)
      and ``CLASS_<value>_DESCRIPTION`` (plain-language meaning);
    * dataset tags ``NDWI_THRESHOLD`` and ``MNDWI_THRESHOLD``.

    Args:
        comparison: Result of
            :func:`src.spectral_index_comparison.compare_water_indices`.
        geo_metadata: Metadata of the Sentinel-2 GeoTIFF the comparison
            was computed from, providing the CRS, affine transform and
            raster dimensions used to georeference the output.
        output_path: Target ``.tif`` path; parent directories are
            created as needed.

    Returns:
        The path the GeoTIFF was written to (``output_path``).

    Raises:
        ValueError: If the class raster is not 2-D uint8, its shape does
            not match ``geo_metadata``'s dimensions, or it contains a
            value that is not an :class:`IndexAgreement` -- a
            programmer-contract violation, checked before the output
            file is opened.
        GeoTiffExportError: If Rasterio or the filesystem cannot write
            the file (disk full, permission denied, invalid raster
            parameters).
    """
    classes = comparison.classes
    _validate_classes_match_metadata(classes, geo_metadata)
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(
            output_path,
            "w",
            driver=_DRIVER,
            width=geo_metadata.width,
            height=geo_metadata.height,
            count=1,
            dtype="uint8",
            crs=geo_metadata.crs,
            transform=geo_metadata.transform,
            nodata=INDEX_COMPARISON_NODATA,
        ) as dataset:
            dataset.write(classes, 1)
            dataset.set_band_description(1, INDEX_COMPARISON_BAND_DESCRIPTION)
            dataset.update_tags(1, **_legend_tags())
            dataset.update_tags(
                NDWI_THRESHOLD=str(comparison.ndwi_threshold),
                MNDWI_THRESHOLD=str(comparison.mndwi_threshold),
            )
    except (RasterioError, OSError) as error:
        raise GeoTiffExportError(output_path, str(error)) from error

    logger.info(
        "Georeferenced NDWI/MNDWI comparison saved: %s (%d x %d px, CRS %s)",
        output_path,
        geo_metadata.width,
        geo_metadata.height,
        geo_metadata.crs_display,
    )
    return output_path


def _legend_tags() -> dict[str, str]:
    """Band tags describing every pixel value of the comparison map."""
    tags: dict[str, str] = {}
    for agreement, description in INDEX_COMPARISON_LEGEND.items():
        tags[f"CLASS_{int(agreement)}"] = agreement.name
        tags[f"CLASS_{int(agreement)}_DESCRIPTION"] = description
    return tags


def _validate_classes_match_metadata(
    classes: np.ndarray, geo_metadata: GeoTiffMetadata
) -> None:
    """Fail fast on contract violations of the comparison class raster.

    Same rationale as :func:`_validate_mask_matches_metadata`; also
    rejects values outside :class:`IndexAgreement`, which no reader of
    the exported legend could interpret.

    Raises:
        ValueError: If dtype, shape or a pixel value is wrong.
    """
    if classes.ndim != 2 or classes.dtype != np.uint8:
        raise ValueError(
            "comparison classes must be 2-D uint8, got "
            f"ndim={classes.ndim}, dtype={classes.dtype}."
        )
    expected_shape = (geo_metadata.height, geo_metadata.width)
    if classes.shape != expected_shape:
        raise ValueError(
            f"comparison classes shape {classes.shape} does not match "
            f"geo_metadata dimensions {expected_shape} (height, width)."
        )
    unknown = sorted(
        set(np.unique(classes).tolist()) - {int(a) for a in IndexAgreement}
    )
    if unknown:
        raise ValueError(
            f"comparison classes contain values {unknown} that are not "
            "IndexAgreement classes."
        )


def _validate_mask_matches_metadata(
    mask: MaskArray, geo_metadata: GeoTiffMetadata
) -> None:
    """Fail fast on shape/dtype contract violations.

    Mirrors the validation style of
    :func:`src.change_detection.compare_masks` and
    :func:`src.mask_generator._validate_mask`: a wrong shape or dtype
    here is a bug in the calling code, not a runtime/environment
    failure, so it raises plain ``ValueError`` rather than a
    :class:`~src.exceptions.FloodVisionError` subclass.

    Args:
        mask: Candidate flood mask.
        geo_metadata: Metadata the mask is meant to be exported against.

    Raises:
        ValueError: If the mask's dtype or shape is wrong.
    """
    if mask.ndim != 2 or mask.dtype != np.uint8:
        raise ValueError(
            f"mask must be 2-D uint8, got ndim={mask.ndim}, dtype={mask.dtype}."
        )
    expected_shape = (geo_metadata.height, geo_metadata.width)
    if mask.shape != expected_shape:
        raise ValueError(
            f"mask shape {mask.shape} does not match geo_metadata "
            f"dimensions {expected_shape} (height, width)."
        )


def _validate_index_matches_metadata(
    index_values: np.ndarray, geo_metadata: GeoTiffMetadata
) -> None:
    """Fail fast on shape/dtype contract violations.

    Same rationale as :func:`_validate_mask_matches_metadata`: a wrong
    shape or dtype here is a programmer-contract violation, not a
    runtime failure, so it raises plain ``ValueError``.

    Args:
        index_values: Candidate spectral index raster.
        geo_metadata: Metadata the raster is meant to be exported against.

    Raises:
        ValueError: If the array's dtype or shape is wrong.
    """
    if index_values.ndim != 2 or not np.issubdtype(index_values.dtype, np.floating):
        raise ValueError(
            "index_values must be 2-D floating-point, got "
            f"ndim={index_values.ndim}, dtype={index_values.dtype}."
        )
    expected_shape = (geo_metadata.height, geo_metadata.width)
    if index_values.shape != expected_shape:
        raise ValueError(
            f"index_values shape {index_values.shape} does not match "
            f"geo_metadata dimensions {expected_shape} (height, width)."
        )