"""Tests for :mod:`src.sentinel2_safe_discovery`.

Each test builds a small but realistic unpacked Level-2A ``.SAFE`` tree
with empty ``.jp2`` files: discovery only looks at folders and filenames,
so no real raster content (and no Sentinel-2 download) is needed.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from src.exceptions import FloodVisionError, Sentinel2SafeProductError
from src.sentinel2_safe_discovery import (
    SAFE_BAND_SELECTION,
    discover_safe_bands,
)

PRODUCT_NAME = "S2B_MSIL2A_20230615T101559_N0509_R065_T32UPU_20230615T130246.SAFE"
GRANULE_NAME = "L2A_T32UPU_A032742_20230615T101559"
FILE_PREFIX = "T32UPU_20230615T101559"

#: Contents of a real Level-2A IMG_DATA folder (bands plus non-band products).
R10M_FILES = ("B02", "B03", "B04", "B08", "AOT", "TCI", "WVP")
R20M_FILES = (
    "B01", "B02", "B03", "B04", "B05", "B06", "B07", "B8A", "B11", "B12",
    "AOT", "SCL", "TCI", "WVP",
)  # fmt: skip
R60M_FILES = (
    "B01", "B02", "B03", "B04", "B05", "B06", "B07", "B8A", "B09", "B11", "B12",
    "AOT", "SCL", "TCI", "WVP",
)  # fmt: skip


def touch(path: Path) -> Path:
    """Create an empty file, including its parent folders."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


def build_granule(
    product: Path,
    granule_name: str = GRANULE_NAME,
    omit: tuple[str, ...] = (),
) -> Path:
    """Create one granule with R10m/R20m/R60m folders, QI data and metadata.

    Args:
        product: The ``.SAFE`` folder.
        granule_name: Folder name of the granule.
        omit: Files to leave out, as ``"<code>_<res>m"`` (e.g. ``"B11_20m"``).

    Returns:
        The granule's ``IMG_DATA`` folder.
    """
    granule = product / "GRANULE" / granule_name
    img_data = granule / "IMG_DATA"
    for resolution, names in ((10, R10M_FILES), (20, R20M_FILES), (60, R60M_FILES)):
        for name in names:
            stem = f"{name}_{resolution}m"
            if stem not in omit:
                touch(img_data / f"R{resolution}m" / f"{FILE_PREFIX}_{stem}.jp2")
    touch(granule / "MTD_TL.xml")
    touch(granule / "QI_DATA" / "MSK_CLDPRB_20m.jp2")
    touch(granule / "QI_DATA" / "MSK_CLASSI_B00.jp2")
    touch(granule / "QI_DATA" / "T32UPU_20230615T101559_PVI.jp2")
    return img_data


@pytest.fixture
def product(tmp_path: Path) -> Path:
    """An empty ``.SAFE`` folder with product-level metadata."""
    safe = tmp_path / PRODUCT_NAME
    touch(safe / "MTD_MSIL2A.xml")
    touch(safe / "manifest.safe")
    touch(safe / "INSPIRE.xml")
    touch(
        safe / "DATASTRIP" / "DS_2BPS_20230615T130246_S20230615T101552" / "MTD_DS.xml"
    )
    (safe / "AUX_DATA").mkdir()
    (safe / "HTML").mkdir()
    return safe


def band_path(img_data: Path, code: str, resolution: int) -> Path:
    return img_data / f"R{resolution}m" / f"{FILE_PREFIX}_{code}_{resolution}m.jp2"


class TestCompleteProduct:
    def test_returns_the_five_expected_band_files(self, product: Path) -> None:
        img_data = build_granule(product)

        result = discover_safe_bands(product)

        assert result.is_complete
        assert result.missing == ()
        assert result.band_files == {
            "B02": band_path(img_data, "B02", 10),
            "B03": band_path(img_data, "B03", 10),
            "B04": band_path(img_data, "B04", 10),
            "B08": band_path(img_data, "B08", 10),
            "B11": band_path(img_data, "B11", 20),
        }

    def test_reports_resolution_and_granule(self, product: Path) -> None:
        build_granule(product)

        result = discover_safe_bands(product)

        assert {code: band.resolution_m for code, band in result.bands.items()} == {
            "B02": 10, "B03": 10, "B04": 10, "B08": 10, "B11": 20,
        }  # fmt: skip
        assert result.product_path == product
        assert result.granule_path == product / "GRANULE" / GRANULE_NAME

    def test_bands_follow_selection_order(self, product: Path) -> None:
        build_granule(product)

        result = discover_safe_bands(product)

        assert tuple(result.band_files) == tuple(SAFE_BAND_SELECTION)


class TestResolutionSelection:
    def test_b03_is_taken_from_r10m_although_20m_and_60m_exist(
        self, product: Path
    ) -> None:
        img_data = build_granule(product)
        assert band_path(img_data, "B03", 20).is_file()
        assert band_path(img_data, "B03", 60).is_file()

        result = discover_safe_bands(product)

        assert result.bands["B03"].path == band_path(img_data, "B03", 10)
        assert result.bands["B03"].path.parent.name == "R10m"
        assert result.bands["B03"].resolution_m == 10

    def test_requested_resolution_is_honoured_for_custom_selection(
        self, product: Path
    ) -> None:
        img_data = build_granule(product)

        result = discover_safe_bands(product, selection={"B03": 20, "B11": 20})

        assert result.band_files == {
            "B03": band_path(img_data, "B03", 20),
            "B11": band_path(img_data, "B11", 20),
        }

    def test_file_with_wrong_resolution_in_folder_is_not_selected(
        self, product: Path
    ) -> None:
        img_data = build_granule(product, omit=("B11_20m",))
        touch(img_data / "R20m" / f"{FILE_PREFIX}_B11_60m.jp2")

        result = discover_safe_bands(product)

        assert result.missing == ("B11",)

    def test_early_level2a_naming_and_lowercase_are_recognised(
        self, product: Path
    ) -> None:
        r10m = product / "GRANULE" / GRANULE_NAME / "IMG_DATA" / "R10m"
        old_style = touch(r10m / f"L2A_{FILE_PREFIX}_B03_10m.jp2")
        lowercase = touch(r10m / f"{FILE_PREFIX.lower()}_b08_10m.JP2")

        result = discover_safe_bands(product, selection={"B03": 10, "B08": 10})

        assert result.band_files == {"B03": old_style, "B08": lowercase}


class TestMissingBands:
    def test_missing_b11_keeps_the_10m_bands_available(self, product: Path) -> None:
        img_data = build_granule(product, omit=("B11_20m",))

        result = discover_safe_bands(product)

        assert not result.is_complete
        assert result.missing == ("B11",)
        assert result.band_files == {
            code: band_path(img_data, code, 10) for code in ("B02", "B03", "B04", "B08")
        }
        assert result.has_bands("B02", "B03", "B04")
        assert result.has_bands("B03", "B08")
        assert not result.has_bands("B03", "B11")

    def test_b11_at_60m_does_not_replace_the_missing_20m_file(
        self, product: Path
    ) -> None:
        img_data = build_granule(product, omit=("B11_20m",))
        assert band_path(img_data, "B11", 60).is_file()

        result = discover_safe_bands(product)

        assert result.missing == ("B11",)
        assert "B11" not in result.bands

    def test_missing_resolution_folder_marks_its_bands_missing(
        self, product: Path
    ) -> None:
        img_data = product / "GRANULE" / GRANULE_NAME / "IMG_DATA"
        for code in ("B02", "B03", "B04", "B08"):
            touch(band_path(img_data, code, 10))

        result = discover_safe_bands(product)

        assert result.missing == ("B11",)
        assert len(result.bands) == 4

    def test_several_missing_bands_are_listed_in_selection_order(
        self, product: Path
    ) -> None:
        build_granule(product, omit=("B11_20m", "B02_10m", "B08_10m"))

        result = discover_safe_bands(product)

        assert result.missing == ("B02", "B08", "B11")
        assert tuple(result.bands) == ("B03", "B04")


class TestNonBandFilesAreIgnored:
    def test_selection_contains_no_preview_mask_or_metadata(
        self, product: Path
    ) -> None:
        build_granule(product)

        result = discover_safe_bands(product)

        for path in result.band_files.values():
            assert path.suffix == ".jp2"
            assert "IMG_DATA" in path.parts
            for token in ("TCI", "SCL", "AOT", "WVP", "MSK", "PVI", "MTD"):
                assert token not in path.name

    def test_folders_with_only_non_band_files_yield_no_bands(
        self, product: Path
    ) -> None:
        img_data = product / "GRANULE" / GRANULE_NAME / "IMG_DATA"
        for name in ("TCI_10m", "AOT_10m", "WVP_10m"):
            touch(img_data / "R10m" / f"{FILE_PREFIX}_{name}.jp2")
        for name in ("SCL_20m", "TCI_20m"):
            touch(img_data / "R20m" / f"{FILE_PREFIX}_{name}.jp2")
        touch(img_data / "R10m" / f"{FILE_PREFIX}_B03_10m.jp2.aux.xml")
        touch(img_data / "R10m" / "MTD_B03_10m.xml")

        result = discover_safe_bands(product)

        assert result.bands == {}
        assert result.missing == tuple(SAFE_BAND_SELECTION)


class TestInvalidProductPath:
    def test_nonexistent_path(self, tmp_path: Path) -> None:
        missing = tmp_path / "does_not_exist.SAFE"

        with pytest.raises(Sentinel2SafeProductError, match="does not exist") as info:
            discover_safe_bands(missing)

        assert info.value.product_path == missing

    def test_file_instead_of_folder(self, tmp_path: Path) -> None:
        archive = touch(tmp_path / "S2B_MSIL2A_product.zip")

        with pytest.raises(Sentinel2SafeProductError, match="not a folder"):
            discover_safe_bands(archive)

    def test_folder_without_granule(self, tmp_path: Path) -> None:
        with pytest.raises(Sentinel2SafeProductError, match="no 'GRANULE' folder"):
            discover_safe_bands(tmp_path)

    def test_granule_folder_without_img_data(self, product: Path) -> None:
        touch(product / "GRANULE" / GRANULE_NAME / "MTD_TL.xml")

        with pytest.raises(Sentinel2SafeProductError, match="no granule"):
            discover_safe_bands(product)

    def test_error_is_a_floodvision_domain_error(self, tmp_path: Path) -> None:
        with pytest.raises(FloodVisionError):
            discover_safe_bands(tmp_path / "missing")

    def test_unknown_band_in_selection_is_a_programming_error(
        self, product: Path
    ) -> None:
        build_granule(product)

        with pytest.raises(ValueError, match="Unknown Sentinel-2 band"):
            discover_safe_bands(product, selection={"B99": 10})


class TestAmbiguousSelection:
    def test_multiple_granules_are_rejected_with_their_names(
        self, product: Path
    ) -> None:
        build_granule(product, granule_name="L2A_T32UPU_A032742_20230615T101559")
        build_granule(product, granule_name="L2A_T32UPV_A032742_20230615T101559")

        with pytest.raises(Sentinel2SafeProductError) as info:
            discover_safe_bands(product)

        message = str(info.value)
        assert "2 granules" in message
        assert "L2A_T32UPU_A032742_20230615T101559" in message
        assert "L2A_T32UPV_A032742_20230615T101559" in message

    def test_multiple_granules_are_rejected_even_if_each_is_incomplete(
        self, product: Path
    ) -> None:
        # Together the two granules would provide every band -- they must
        # still not be mixed.
        build_granule(product, granule_name="GRANULE_A", omit=("B11_20m",))
        build_granule(
            product,
            granule_name="GRANULE_B",
            omit=("B02_10m", "B03_10m", "B04_10m", "B08_10m"),
        )

        with pytest.raises(Sentinel2SafeProductError, match="2 granules"):
            discover_safe_bands(product)

    def test_granule_folder_without_img_data_does_not_count(
        self, product: Path
    ) -> None:
        build_granule(product)
        (product / "GRANULE" / "stray_folder").mkdir()
        touch(product / "GRANULE" / ".DS_Store")

        result = discover_safe_bands(product)

        assert result.is_complete
        assert result.granule_path.name == GRANULE_NAME

    def test_two_files_for_the_same_band_and_resolution(self, product: Path) -> None:
        img_data = build_granule(product)
        # e.g. a file from another acquisition copied into the folder
        touch(img_data / "R10m" / "T32UPU_20230620T101559_B03_10m.jp2")

        with pytest.raises(Sentinel2SafeProductError, match="band B03 \\(10 m\\)"):
            discover_safe_bands(product)


def test_module_does_not_import_qt() -> None:
    """Discovery must stay usable without a GUI."""
    project_root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import src.sentinel2_safe_discovery; "
        "sys.exit(1 if any(m.startswith('PySide6') for m in sys.modules) else 0)"
    )

    completed = subprocess.run(
        [sys.executable, "-c", code], cwd=project_root, check=False
    )

    assert completed.returncode == 0
