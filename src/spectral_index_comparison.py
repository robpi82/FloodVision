"""Pixel-wise comparison of NDWI and MNDWI water detection for one scene.

NDWI (B03 vs. B08, near infrared) and MNDWI (B03 vs. B11, short-wave
infrared) do not always agree: MNDWI separates water from built-up areas
better, NDWI is less affected by some shadow and snow effects. Comparing
both on the *same* Sentinel-2 acquisition shows where they disagree.

:func:`compare_water_indices` evaluates both indices with the existing
calculations (:func:`src.spectral_indices.calculate_ndwi`,
:func:`src.spectral_indices.calculate_mndwi`) and the existing threshold
rule (:func:`src.spectral_water_detection.ndwi_to_mask`: water if the
index is strictly greater than the threshold), and assigns each pixel one
:class:`IndexAgreement` class.

A pixel at which at least one index cannot be evaluated -- NoData or
outside the raster's valid mask, a non-finite band value, or a zero
denominator (``green + other == 0``) -- is :attr:`IndexAgreement.INVALID`.
It is never counted as dry land and never as a disagreement. This is
determined here independently of :func:`calculate_mndwi`, which maps
zero-denominator pixels to ``0.0`` for backward compatibility of the
single-index detection.

The module is independent of Qt.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Final

import numpy as np

from src.geotiff_raster_loader import GeoTiffRasterData
from src.sentinel2_bands import get_sentinel2_band_indices
from src.spectral_band_extractor import get_spectral_band
from src.spectral_detector import DEFAULT_SPECTRAL_THRESHOLD
from src.spectral_indices import calculate_mndwi, calculate_ndwi
from src.spectral_water_detection import ndwi_to_mask

#: Bands :func:`compare_water_indices` reads from a raster.
COMPARISON_BANDS: Final[tuple[str, ...]] = ("B03", "B08", "B11")


class IndexAgreement(IntEnum):
    """Per-pixel result of comparing NDWI and MNDWI water detection.

    The integer values are the pixel values of
    :attr:`SpectralIndexComparison.classes`.
    """

    INVALID = 0
    """At least one of the two indices cannot be evaluated at this pixel."""

    BOTH_WATER = 1
    """NDWI and MNDWI both detect water."""

    NDWI_ONLY_WATER = 2
    """Only NDWI detects water."""

    MNDWI_ONLY_WATER = 3
    """Only MNDWI detects water."""

    NO_WATER = 4
    """Neither index detects water."""


@dataclass(frozen=True)
class SpectralIndexComparison:
    """Result of :func:`compare_water_indices`.

    Attributes:
        classes: ``uint8`` raster of :class:`IndexAgreement` values.
        ndwi: NDWI values; ``NaN`` where NDWI cannot be evaluated.
        mndwi: MNDWI values; ``NaN`` where MNDWI cannot be evaluated.
        ndwi_threshold: Threshold applied to NDWI.
        mndwi_threshold: Threshold applied to MNDWI.
    """

    classes: np.ndarray
    ndwi: np.ndarray
    mndwi: np.ndarray
    ndwi_threshold: float
    mndwi_threshold: float

    @property
    def valid_mask(self) -> np.ndarray:
        """Pixels at which both indices could be evaluated."""
        return self.classes != IndexAgreement.INVALID

    def counts(self) -> dict[IndexAgreement, int]:
        """Number of pixels per class, for every class (including zeros)."""
        return {
            agreement: int(np.count_nonzero(self.classes == agreement))
            for agreement in IndexAgreement
        }


def missing_comparison_bands(raster: GeoTiffRasterData) -> tuple[str, ...]:
    """Return the :data:`COMPARISON_BANDS` the raster does not provide.

    Uses the same band-description lookup as :func:`compare_water_indices`,
    so an empty result guarantees that the comparison can read its bands.

    Args:
        raster: A loaded Sentinel-2 GeoTIFF.

    Returns:
        The missing band codes in :data:`COMPARISON_BANDS` order; empty if
        all are present.
    """
    missing: list[str] = []
    for code in COMPARISON_BANDS:
        try:
            get_sentinel2_band_indices(
                (code,), available_codes=raster.band_descriptions
            )
        except ValueError:
            missing.append(code)
    return tuple(missing)


def compare_water_indices(
    raster: GeoTiffRasterData,
    ndwi_threshold: float = DEFAULT_SPECTRAL_THRESHOLD,
    mndwi_threshold: float = DEFAULT_SPECTRAL_THRESHOLD,
) -> SpectralIndexComparison:
    """Compare NDWI and MNDWI water detection pixel by pixel for one raster.

    B03, B08 and B11 are located by their band descriptions, exactly as
    the single-index detection does; the raster's valid mask excludes
    NoData pixels.

    Args:
        raster: A loaded Sentinel-2 GeoTIFF with B03, B08 and B11.
        ndwi_threshold: Minimum NDWI value classified as water.
        mndwi_threshold: Minimum MNDWI value classified as water.

    Returns:
        The per-pixel classes and both index rasters.

    Raises:
        ValueError: If B03, B08 or B11 is not available in the raster
            (raised by :func:`src.spectral_band_extractor.get_spectral_band`).
    """
    green = get_spectral_band(raster, "B03")
    nir = get_spectral_band(raster, "B08")
    swir = get_spectral_band(raster, "B11")

    return compare_water_indices_from_bands(
        green,
        nir,
        swir,
        valid_mask=raster.valid_mask,
        ndwi_threshold=ndwi_threshold,
        mndwi_threshold=mndwi_threshold,
    )


def compare_water_indices_from_bands(
    green: np.ndarray,
    nir: np.ndarray,
    swir: np.ndarray,
    valid_mask: np.ndarray | None = None,
    ndwi_threshold: float = DEFAULT_SPECTRAL_THRESHOLD,
    mndwi_threshold: float = DEFAULT_SPECTRAL_THRESHOLD,
) -> SpectralIndexComparison:
    """Compare NDWI and MNDWI water detection pixel by pixel.

    Args:
        green: Sentinel-2 B03.
        nir: Sentinel-2 B08, used for NDWI.
        swir: Sentinel-2 B11, used for MNDWI.
        valid_mask: Optional validity mask; ``False`` marks NoData pixels.
        ndwi_threshold: Minimum NDWI value classified as water.
        mndwi_threshold: Minimum MNDWI value classified as water.

    Returns:
        The per-pixel classes and both index rasters.

    Raises:
        ValueError: If the bands or the validity mask differ in shape, or
            the bands are not two-dimensional.
    """
    if not green.shape == nir.shape == swir.shape:
        raise ValueError("B03, B08 and B11 must have the same shape.")
    if green.ndim != 2:
        raise ValueError("Spectral bands must be two-dimensional arrays.")
    if valid_mask is not None and valid_mask.shape != green.shape:
        raise ValueError("Valid mask must have the same shape as the bands.")

    base_valid = (
        np.ones(green.shape, dtype=bool)
        if valid_mask is None
        else valid_mask.astype(bool, copy=False)
    )
    ndwi_valid = base_valid & _index_is_evaluable(green, nir)
    mndwi_valid = base_valid & _index_is_evaluable(green, swir)
    both_valid = ndwi_valid & mndwi_valid

    ndwi = calculate_ndwi(green, nir, valid_mask=ndwi_valid)
    mndwi = calculate_mndwi(green, swir)
    mndwi[~mndwi_valid] = np.nan

    ndwi_water = ndwi_to_mask(ndwi, threshold=ndwi_threshold, valid_mask=both_valid) > 0
    mndwi_water = (
        ndwi_to_mask(mndwi, threshold=mndwi_threshold, valid_mask=both_valid) > 0
    )

    classes = np.full(green.shape, IndexAgreement.INVALID, dtype=np.uint8)
    classes[both_valid & ndwi_water & mndwi_water] = IndexAgreement.BOTH_WATER
    classes[both_valid & ndwi_water & ~mndwi_water] = IndexAgreement.NDWI_ONLY_WATER
    classes[both_valid & ~ndwi_water & mndwi_water] = IndexAgreement.MNDWI_ONLY_WATER
    classes[both_valid & ~ndwi_water & ~mndwi_water] = IndexAgreement.NO_WATER

    return SpectralIndexComparison(
        classes=classes,
        ndwi=ndwi,
        mndwi=mndwi,
        ndwi_threshold=ndwi_threshold,
        mndwi_threshold=mndwi_threshold,
    )


def _index_is_evaluable(green: np.ndarray, other: np.ndarray) -> np.ndarray:
    """Pixels at which ``(green - other) / (green + other)`` is defined.

    Uses the same ``float32`` arithmetic as the index calculations.
    """
    green_float = green.astype(np.float32, copy=False)
    other_float = other.astype(np.float32, copy=False)
    with np.errstate(invalid="ignore", over="ignore"):
        denominator = green_float + other_float
    return (
        np.isfinite(green_float)
        & np.isfinite(other_float)
        & np.isfinite(denominator)
        & (denominator != 0)
    )
