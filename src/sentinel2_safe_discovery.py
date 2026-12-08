"""Locate the band files FloodVision needs inside an unpacked ``.SAFE`` product.

A Sentinel-2 Level-2A product, once unzipped, is a folder tree in which
every spectral band is stored as its own JPEG2000 file, grouped by
resolution::

    <Product>.SAFE/
        GRANULE/<Granule>/IMG_DATA/R10m/T32UPU_20230615T101031_B03_10m.jp2
        GRANULE/<Granule>/IMG_DATA/R20m/T32UPU_20230615T101031_B03_20m.jp2
        GRANULE/<Granule>/IMG_DATA/R20m/T32UPU_20230615T101031_B11_20m.jp2
        ...

The same band is usually present in several resolutions (B03 at 10 m,
20 m and 60 m), and the folders also contain products that are not
spectral bands at all (``TCI`` true-colour preview, ``SCL`` scene
classification, ``AOT``/``WVP``), plus XML metadata and quality masks
elsewhere in the tree.

:func:`discover_safe_bands` picks exactly one file per required band, at
the resolution the existing workflow expects (see
:data:`SAFE_BAND_SELECTION`), using only the directory structure and the
filenames. It does not open any raster: reading, resampling and writing
remain the job of :func:`src.sentinel2_import.combine_sentinel2_bands_to_geotiff`,
which accepts :attr:`SafeBandDiscovery.band_files` directly.

This module is deliberately independent of Qt so it can be tested and
reused without a GUI.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final

from src.exceptions import Sentinel2SafeProductError
from src.sentinel2_bands import get_sentinel2_band

#: Band code -> resolution in metres that FloodVision takes from a
#: ``.SAFE`` product: B02/B03/B04 for RGB, B03 + B08 for NDWI and
#: B03 + B11 for MNDWI. The order is the stacking order of the combined
#: GeoTIFF.
SAFE_BAND_SELECTION: Final[Mapping[str, int]] = MappingProxyType(
    {
        "B02": 10,
        "B03": 10,
        "B04": 10,
        "B08": 10,
        "B11": 20,
    }
)

_GRANULE_DIR: Final[str] = "GRANULE"
_IMG_DATA_DIR: Final[str] = "IMG_DATA"

#: Spectral band file in an ``IMG_DATA/R<res>m`` folder, e.g.
#: ``T32UPU_20230615T101031_B03_10m.jp2`` (current naming) or
#: ``L2A_T32UPU_20180615T101031_B03_10m.jp2`` (early Level-2A naming).
#: Non-band products in the same folders (``TCI_10m``, ``SCL_20m``,
#: ``AOT_10m``, ``WVP_10m``) do not match.
_BAND_FILE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:^|_)(?P<code>B(?:\d{2}|8A))_(?P<resolution>\d+)m\.jp2$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SafeBandFile:
    """One selected band file of a ``.SAFE`` product.

    Attributes:
        code: Canonical Sentinel-2 band code, e.g. ``"B03"``.
        resolution_m: Resolution of the selected file in metres.
        path: Path to the band's JPEG2000 file.
    """

    code: str
    resolution_m: int
    path: Path


@dataclass(frozen=True)
class SafeBandDiscovery:
    """Result of :func:`discover_safe_bands`.

    Attributes:
        product_path: The ``.SAFE`` folder that was inspected.
        granule_path: The single granule folder all bands were taken from.
        bands: Found band files keyed by band code, in selection order.
        missing: Required band codes for which no file was found, in
            selection order. Use :data:`SAFE_BAND_SELECTION` (or the
            ``selection`` passed to :func:`discover_safe_bands`) to look
            up the expected resolution of each.
    """

    product_path: Path
    granule_path: Path
    bands: Mapping[str, SafeBandFile]
    missing: tuple[str, ...]

    @property
    def is_complete(self) -> bool:
        """Whether every required band was found."""
        return not self.missing

    @property
    def band_files(self) -> dict[str, Path]:
        """Found bands as ``{code: path}``, ready for the import workflow."""
        return {code: band.path for code, band in self.bands.items()}

    def has_bands(self, *codes: str) -> bool:
        """Whether all given band codes were found (e.g. ``"B03", "B11"``)."""
        return all(get_sentinel2_band(code).code in self.bands for code in codes)


def discover_safe_bands(
    product_path: Path,
    selection: Mapping[str, int] = SAFE_BAND_SELECTION,
) -> SafeBandDiscovery:
    """Find the required band files in an unpacked Sentinel-2 ``.SAFE`` product.

    Each band is looked up only in the ``IMG_DATA/R<resolution>m`` folder
    of its required resolution, and only files whose name carries that
    same band code and resolution are accepted. The result therefore does
    not depend on file ordering: a B03 file in ``R20m`` can never be
    selected when B03 is required at 10 m.

    Bands absent from the product are listed in
    :attr:`SafeBandDiscovery.missing`; the bands that were found stay
    available.

    Args:
        product_path: The top-level ``.SAFE`` folder of an unpacked
            Level-2A product.
        selection: Band code -> required resolution in metres. Defaults
            to :data:`SAFE_BAND_SELECTION`.

    Returns:
        The selected band files of the product's single granule, plus the
        list of required bands that were not found.

    Raises:
        Sentinel2SafeProductError: If ``product_path`` does not exist, is
            not a directory, has no ``GRANULE`` folder or no granule with
            an ``IMG_DATA`` folder, contains several granules with image
            data, or holds more than one matching file for a band.
        ValueError: If ``selection`` contains an unknown band code -- a
            programmer-contract violation, not a runtime failure.
    """
    requirements = {
        get_sentinel2_band(code).code: resolution
        for code, resolution in selection.items()
    }

    granule_path = _find_single_granule(product_path)
    img_data = granule_path / _IMG_DATA_DIR

    bands: dict[str, SafeBandFile] = {}
    missing: list[str] = []
    for code, resolution in requirements.items():
        path = _find_band_file(product_path, img_data, code, resolution)
        if path is None:
            missing.append(code)
        else:
            bands[code] = SafeBandFile(code=code, resolution_m=resolution, path=path)

    return SafeBandDiscovery(
        product_path=product_path,
        granule_path=granule_path,
        bands=MappingProxyType(bands),
        missing=tuple(missing),
    )


def _find_single_granule(product_path: Path) -> Path:
    """Return the product's only granule folder that contains ``IMG_DATA``.

    Raises:
        Sentinel2SafeProductError: For a missing/non-directory path, a
            missing ``GRANULE`` folder, no granule with image data, or
            several granules with image data.
    """
    if not product_path.exists():
        raise Sentinel2SafeProductError(product_path, "the folder does not exist.")
    if not product_path.is_dir():
        raise Sentinel2SafeProductError(product_path, "the path is not a folder.")

    granule_root = product_path / _GRANULE_DIR
    if not granule_root.is_dir():
        raise Sentinel2SafeProductError(
            product_path,
            f"no '{_GRANULE_DIR}' folder found. Select the top-level .SAFE "
            "folder of an unpacked Sentinel-2 Level-2A product.",
        )

    granules = sorted(
        entry
        for entry in granule_root.iterdir()
        if entry.is_dir() and (entry / _IMG_DATA_DIR).is_dir()
    )
    if not granules:
        raise Sentinel2SafeProductError(
            product_path,
            f"no granule with an '{_IMG_DATA_DIR}' folder found in '{granule_root}'.",
        )
    if len(granules) > 1:
        names = ", ".join(granule.name for granule in granules)
        raise Sentinel2SafeProductError(
            product_path,
            f"the product contains {len(granules)} granules ({names}). Bands "
            "from different granules cannot be combined; import a product "
            "with a single granule.",
        )
    return granules[0]


def _find_band_file(
    product_path: Path,
    img_data: Path,
    code: str,
    resolution: int,
) -> Path | None:
    """Return the one file for ``code`` at ``resolution``, or ``None``.

    Raises:
        Sentinel2SafeProductError: If more than one file matches.
    """
    resolution_dir = img_data / f"R{resolution}m"
    if not resolution_dir.is_dir():
        return None

    matches = sorted(
        entry
        for entry in resolution_dir.iterdir()
        if entry.is_file() and _parse_band_filename(entry.name) == (code, resolution)
    )
    if len(matches) > 1:
        names = ", ".join(match.name for match in matches)
        raise Sentinel2SafeProductError(
            product_path,
            f"band {code} ({resolution} m) matches {len(matches)} files in "
            f"'{resolution_dir}': {names}.",
        )
    return matches[0] if matches else None


def _parse_band_filename(filename: str) -> tuple[str, int] | None:
    """Extract ``(band code, resolution in m)`` from a band filename.

    Returns ``None`` for anything that is not a spectral band file of a
    known Sentinel-2 band (previews, scene classification, metadata).
    """
    match = _BAND_FILE_PATTERN.search(filename)
    if match is None:
        return None
    try:
        code = get_sentinel2_band(match["code"]).code
    except ValueError:
        return None
    return code, int(match["resolution"])
