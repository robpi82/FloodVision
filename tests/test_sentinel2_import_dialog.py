"""Tests for :mod:`src.gui.sentinel2_import_dialog`.

``QMessageBox`` and ``QFileDialog`` are mocked throughout: both are
modal/blocking in real use, which would hang an automated test that
doesn't drive them interactively. Mocking them also lets these tests
assert exactly which dialog was shown (or wasn't) for a given
situation, which is the thing actually worth verifying here.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import numpy as np
import rasterio
from rasterio.transform import from_origin

from src.gui.sentinel2_import_dialog import Sentinel2ImportDialog, guess_band_code

UTM32 = "EPSG:32632"


def write_band(
    path: Path, width: int, height: int, pixel_size: float, value: int
) -> None:
    """Write a single-band GeoTIFF standing in for a Sentinel-2 band file."""
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=1,
        dtype="uint16",
        crs=UTM32,
        transform=from_origin(699960.0, 5300040.0, pixel_size, pixel_size),
    ) as dataset:
        dataset.write(np.full((height, width), value, dtype=np.uint16), 1)


# ---------------------------------------------------------------------------
# Band-code detection (pure function, no Qt involved)
# ---------------------------------------------------------------------------
class TestGuessBandCode:
    def test_detects_band_code_in_realistic_filename(self) -> None:
        assert (
            guess_band_code("T33UUP_20230615T101031_B03_10m.jp2") == "B03"
        )

    def test_detects_20m_band_code(self) -> None:
        assert guess_band_code("T33UUP_20230615T101031_B11_20m.jp2") == "B11"

    def test_detects_alphanumeric_band_code(self) -> None:
        assert guess_band_code("T33UUP_20230615T101031_B8A_20m.jp2") == "B8A"

    def test_returns_none_for_unrelated_filename(self) -> None:
        assert guess_band_code("MTD_MSIL2A.xml") is None

    def test_does_not_match_a_code_inside_a_longer_alphanumeric_run(self) -> None:
        """A band code embedded in an unrelated longer token must not match."""
        assert guess_band_code("XB03X_report.pdf") is None


# ---------------------------------------------------------------------------
# Dialog construction and default state
# ---------------------------------------------------------------------------
def test_dialog_starts_with_empty_table_and_before_selected(qtbot, tmp_path) -> None:
    dialog = Sentinel2ImportDialog(
        before_dir=str(tmp_path / "before"), after_dir=str(tmp_path / "after")
    )
    qtbot.addWidget(dialog)

    assert dialog._table.rowCount() == 0
    assert dialog._target_before.isChecked()
    assert not dialog._target_after.isChecked()


# ---------------------------------------------------------------------------
# Adding band files
# ---------------------------------------------------------------------------
class TestAddBandFile:
    def test_recognised_file_is_added_to_table_and_dict(
        self, qtbot, tmp_path: Path
    ) -> None:
        write_band(tmp_path / "b03.tif", 10, 10, 10.0, 100)
        dialog = Sentinel2ImportDialog(
            before_dir=str(tmp_path), after_dir=str(tmp_path)
        )
        qtbot.addWidget(dialog)

        added = dialog._add_band_file(tmp_path / "b03.tif", warn_if_unrecognised=True)

        assert added is True
        assert dialog._table.rowCount() == 1
        assert dialog._band_files["B03"] == tmp_path / "b03.tif"
        assert dialog._table.item(0, 0).text() == "B03"
        assert dialog._table.item(0, 1).text() == "10 m"

    def test_unrecognised_file_warns_when_explicitly_selected(
        self, qtbot, tmp_path: Path
    ) -> None:
        (tmp_path / "metadata.xml").write_text("not a band file")
        dialog = Sentinel2ImportDialog(
            before_dir=str(tmp_path), after_dir=str(tmp_path)
        )
        qtbot.addWidget(dialog)

        with patch(
            "src.gui.sentinel2_import_dialog.QMessageBox.warning"
        ) as mock_warning:
            added = dialog._add_band_file(
                tmp_path / "metadata.xml", warn_if_unrecognised=True
            )

        assert added is False
        assert dialog._table.rowCount() == 0
        mock_warning.assert_called_once()

    def test_unrecognised_file_is_silently_skipped_during_folder_scan(
        self, qtbot, tmp_path: Path
    ) -> None:
        (tmp_path / "metadata.xml").write_text("not a band file")
        dialog = Sentinel2ImportDialog(
            before_dir=str(tmp_path), after_dir=str(tmp_path)
        )
        qtbot.addWidget(dialog)

        with patch(
            "src.gui.sentinel2_import_dialog.QMessageBox.warning"
        ) as mock_warning:
            added = dialog._add_band_file(
                tmp_path / "metadata.xml", warn_if_unrecognised=False
            )

        assert added is False
        mock_warning.assert_not_called()

    def test_duplicate_band_is_rejected(self, qtbot, tmp_path: Path) -> None:
        write_band(tmp_path / "b03_a.tif", 10, 10, 10.0, 100)
        write_band(tmp_path / "b03_b.tif", 10, 10, 10.0, 200)
        dialog = Sentinel2ImportDialog(
            before_dir=str(tmp_path), after_dir=str(tmp_path)
        )
        qtbot.addWidget(dialog)

        dialog._add_band_file(tmp_path / "b03_a.tif", warn_if_unrecognised=True)
        with patch("src.gui.sentinel2_import_dialog.QMessageBox.warning"):
            added_again = dialog._add_band_file(
                tmp_path / "b03_b.tif", warn_if_unrecognised=True
            )

        assert added_again is False
        assert dialog._table.rowCount() == 1
        # The original file must still be the one on record, not overwritten.
        assert dialog._band_files["B03"] == tmp_path / "b03_a.tif"


# ---------------------------------------------------------------------------
# Removing band files
# ---------------------------------------------------------------------------
def test_remove_selected_clears_row_and_dict_entry(qtbot, tmp_path: Path) -> None:
    write_band(tmp_path / "b03.tif", 10, 10, 10.0, 100)
    write_band(tmp_path / "b08.tif", 10, 10, 10.0, 200)
    dialog = Sentinel2ImportDialog(before_dir=str(tmp_path), after_dir=str(tmp_path))
    qtbot.addWidget(dialog)
    dialog._add_band_file(tmp_path / "b03.tif", warn_if_unrecognised=True)
    dialog._add_band_file(tmp_path / "b08.tif", warn_if_unrecognised=True)

    dialog._table.selectRow(0)
    dialog._on_remove_selected()

    assert dialog._table.rowCount() == 1
    assert "B03" not in dialog._band_files
    assert "B08" in dialog._band_files


# ---------------------------------------------------------------------------
# Combining
# ---------------------------------------------------------------------------
class TestCombine:
    def test_successful_combine_writes_file_and_reports_success(
        self, qtbot, tmp_path: Path
    ) -> None:
        write_band(tmp_path / "b03.tif", 10, 10, 10.0, 100)
        write_band(tmp_path / "b08.tif", 10, 10, 10.0, 50)
        before_dir = tmp_path / "before"
        before_dir.mkdir()
        dialog = Sentinel2ImportDialog(
            before_dir=str(before_dir), after_dir=str(tmp_path / "after")
        )
        qtbot.addWidget(dialog)
        dialog._add_band_file(tmp_path / "b03.tif", warn_if_unrecognised=True)
        dialog._add_band_file(tmp_path / "b08.tif", warn_if_unrecognised=True)
        dialog._filename_edit.setText("scene.tif")

        with patch("src.gui.sentinel2_import_dialog.QMessageBox.information"):
            dialog._on_combine()

        assert (before_dir / "scene.tif").is_file()
        assert "Saved" in dialog._status_label.text()

    def test_combine_targets_after_folder_when_selected(
        self, qtbot, tmp_path: Path
    ) -> None:
        write_band(tmp_path / "b03.tif", 10, 10, 10.0, 100)
        after_dir = tmp_path / "after"
        after_dir.mkdir()
        dialog = Sentinel2ImportDialog(
            before_dir=str(tmp_path / "before"), after_dir=str(after_dir)
        )
        qtbot.addWidget(dialog)
        dialog._add_band_file(tmp_path / "b03.tif", warn_if_unrecognised=True)
        dialog._target_after.setChecked(True)
        dialog._filename_edit.setText("scene.tif")

        with patch("src.gui.sentinel2_import_dialog.QMessageBox.information"):
            dialog._on_combine()

        assert (after_dir / "scene.tif").is_file()

    def test_combine_without_band_files_shows_inline_message_not_a_popup(
        self, qtbot, tmp_path: Path
    ) -> None:
        dialog = Sentinel2ImportDialog(
            before_dir=str(tmp_path), after_dir=str(tmp_path)
        )
        qtbot.addWidget(dialog)

        with patch(
            "src.gui.sentinel2_import_dialog.QMessageBox.information"
        ) as mock_info:
            dialog._on_combine()

        mock_info.assert_not_called()
        assert "Add at least one band file" in dialog._status_label.text()

    def test_combine_with_empty_filename_shows_inline_message(
        self, qtbot, tmp_path: Path
    ) -> None:
        write_band(tmp_path / "b03.tif", 10, 10, 10.0, 100)
        dialog = Sentinel2ImportDialog(
            before_dir=str(tmp_path), after_dir=str(tmp_path)
        )
        qtbot.addWidget(dialog)
        dialog._add_band_file(tmp_path / "b03.tif", warn_if_unrecognised=True)
        dialog._filename_edit.setText("")

        dialog._on_combine()

        assert "Enter an output file name" in dialog._status_label.text()

    def test_combine_failure_is_shown_inline_not_as_a_crash(
        self, qtbot, tmp_path: Path
    ) -> None:
        """A domain-level failure (mismatched CRS) surfaces in the status
        label instead of propagating as an unhandled exception."""
        write_band(tmp_path / "b03.tif", 10, 10, 10.0, 100)
        with rasterio.open(
            tmp_path / "b08.tif",
            "w",
            driver="GTiff",
            width=10,
            height=10,
            count=1,
            dtype="uint16",
            crs="EPSG:32633",  # different UTM zone on purpose
            transform=from_origin(699960.0, 5300040.0, 10.0, 10.0),
        ) as dataset:
            dataset.write(np.full((10, 10), 200, dtype=np.uint16), 1)

        dialog = Sentinel2ImportDialog(
            before_dir=str(tmp_path), after_dir=str(tmp_path)
        )
        qtbot.addWidget(dialog)
        dialog._add_band_file(tmp_path / "b03.tif", warn_if_unrecognised=True)
        dialog._add_band_file(tmp_path / "b08.tif", warn_if_unrecognised=True)
        dialog._filename_edit.setText("scene.tif")

        dialog._on_combine()

        assert dialog._status_label.text().startswith("Failed:")
        assert not (tmp_path / "scene.tif").is_file()


# ---------------------------------------------------------------------------
# Folder scanning (QFileDialog mocked)
# ---------------------------------------------------------------------------
def test_add_folder_adds_all_recognised_files_and_skips_the_rest(
    qtbot, tmp_path: Path
) -> None:
    band_dir = tmp_path / "R10m"
    band_dir.mkdir()
    write_band(band_dir / "T33UUP_B03_10m.tif", 10, 10, 10.0, 100)
    write_band(band_dir / "T33UUP_B08_10m.tif", 10, 10, 10.0, 200)
    (band_dir / "MTD.xml").write_text("not a band file")

    dialog = Sentinel2ImportDialog(before_dir=str(tmp_path), after_dir=str(tmp_path))
    qtbot.addWidget(dialog)

    with patch(
        "src.gui.sentinel2_import_dialog.QFileDialog.getExistingDirectory",
        return_value=str(band_dir),
    ):
        dialog._on_add_folder()

    assert dialog._table.rowCount() == 2
    assert set(dialog._band_files) == {"B03", "B08"}
    assert "Added 2 band file(s)" in dialog._status_label.text()


def test_add_folder_reports_when_nothing_recognisable_found(
    qtbot, tmp_path: Path
) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    (empty_dir / "MTD.xml").write_text("not a band file")

    dialog = Sentinel2ImportDialog(before_dir=str(tmp_path), after_dir=str(tmp_path))
    qtbot.addWidget(dialog)

    with patch(
        "src.gui.sentinel2_import_dialog.QFileDialog.getExistingDirectory",
        return_value=str(empty_dir),
    ):
        dialog._on_add_folder()

    assert dialog._table.rowCount() == 0
    assert "No recognisable" in dialog._status_label.text()


def test_add_folder_does_nothing_when_dialog_is_cancelled(
    qtbot, tmp_path: Path
) -> None:
    dialog = Sentinel2ImportDialog(before_dir=str(tmp_path), after_dir=str(tmp_path))
    qtbot.addWidget(dialog)

    with patch(
        "src.gui.sentinel2_import_dialog.QFileDialog.getExistingDirectory",
        return_value="",  # Qt returns "" when the user cancels
    ):
        dialog._on_add_folder()

    assert dialog._table.rowCount() == 0


def test_add_files_adds_each_selected_path(qtbot, tmp_path: Path) -> None:
    write_band(tmp_path / "b03.tif", 10, 10, 10.0, 100)
    write_band(tmp_path / "b08.tif", 10, 10, 10.0, 200)

    dialog = Sentinel2ImportDialog(before_dir=str(tmp_path), after_dir=str(tmp_path))
    qtbot.addWidget(dialog)

    with patch(
        "src.gui.sentinel2_import_dialog.QFileDialog.getOpenFileNames",
        return_value=([str(tmp_path / "b03.tif"), str(tmp_path / "b08.tif")], ""),
    ):
        dialog._on_add_files()

    assert dialog._table.rowCount() == 2
    assert set(dialog._band_files) == {"B03", "B08"}


# ---------------------------------------------------------------------------
# .SAFE product selection (QFileDialog mocked)
# ---------------------------------------------------------------------------
SAFE_NAME = "S2B_MSIL2A_20230615T101559_N0509_R065_T32UPU_20230615T130246.SAFE"
SAFE_PREFIX = "T32UPU_20230615T101559"
DIALOG_MODULE = "src.gui.sentinel2_import_dialog"


def build_safe_product(root: Path, omit: tuple[str, ...] = ()) -> Path:
    """Create an unpacked Level-2A ``.SAFE`` tree with readable band rasters.

    The band files carry GeoTIFF content under their real ``.jp2`` names
    (GDAL detects the format from the content), so the tree exercises
    both discovery and the actual GeoTIFF creation. Besides the required
    bands, each resolution folder also holds the same band at a coarser
    resolution and non-band products, as a real product does.

    Args:
        root: Folder to create the product in.
        omit: Band codes to leave out at their required resolution.

    Returns:
        The ``.SAFE`` folder.
    """
    safe = root / SAFE_NAME
    img_data = safe / "GRANULE" / "L2A_T32UPU_A032742_20230615T101559" / "IMG_DATA"
    for folder in ("R10m", "R20m", "R60m"):
        (img_data / folder).mkdir(parents=True)
    (safe / "MTD_MSIL2A.xml").write_text("<metadata/>")

    for value, code in enumerate(("B02", "B03", "B04", "B08"), start=1):
        if code not in omit:
            write_band(
                img_data / "R10m" / f"{SAFE_PREFIX}_{code}_10m.jp2",
                10, 10, 10.0, value * 100,
            )  # fmt: skip
    if "B11" not in omit:
        write_band(img_data / "R20m" / f"{SAFE_PREFIX}_B11_20m.jp2", 5, 5, 20.0, 500)
    write_band(img_data / "R20m" / f"{SAFE_PREFIX}_B03_20m.jp2", 5, 5, 20.0, 999)
    write_band(img_data / "R60m" / f"{SAFE_PREFIX}_B11_60m.jp2", 2, 2, 60.0, 999)
    for name in ("TCI_10m", "AOT_10m", "WVP_10m"):
        (img_data / "R10m" / f"{SAFE_PREFIX}_{name}.jp2").write_bytes(b"")
    (img_data / "R20m" / f"{SAFE_PREFIX}_SCL_20m.jp2").write_bytes(b"")
    return safe


def make_dialog(qtbot, tmp_path: Path) -> Sentinel2ImportDialog:
    before_dir = tmp_path / "before"
    after_dir = tmp_path / "after"
    before_dir.mkdir(exist_ok=True)
    after_dir.mkdir(exist_ok=True)
    dialog = Sentinel2ImportDialog(before_dir=str(before_dir), after_dir=str(after_dir))
    qtbot.addWidget(dialog)
    return dialog


def select_safe(dialog: Sentinel2ImportDialog, folder: str) -> None:
    """Trigger "Select .SAFE product..." with ``folder`` as the user's choice."""
    with patch(
        f"{DIALOG_MODULE}.QFileDialog.getExistingDirectory", return_value=folder
    ):
        dialog._safe_button.click()


def table_rows(dialog: Sentinel2ImportDialog) -> list[tuple[str, str, str]]:
    return [
        tuple(dialog._table.item(row, column).text() for column in range(3))
        for row in range(dialog._table.rowCount())
    ]


def fill_manually(dialog: Sentinel2ImportDialog, tmp_path: Path) -> dict[str, Path]:
    """Populate the table via the manual import, as a previous selection."""
    manual = {"B03": tmp_path / "manual_b03.tif", "B08": tmp_path / "manual_b08.tif"}
    for path in manual.values():
        write_band(path, 10, 10, 10.0, 100)
    with patch(
        f"{DIALOG_MODULE}.QFileDialog.getOpenFileNames",
        return_value=([str(path) for path in manual.values()], ""),
    ):
        dialog._on_add_files()
    return manual


class TestSelectSafeProduct:
    def test_button_is_labelled_for_the_english_ui(self, qtbot, tmp_path) -> None:
        dialog = make_dialog(qtbot, tmp_path)

        assert dialog._safe_button.text() == "Select .SAFE product..."

    def test_complete_product_fills_table_with_code_resolution_and_path(
        self, qtbot, tmp_path: Path
    ) -> None:
        safe = build_safe_product(tmp_path)
        img_data = safe / "GRANULE" / "L2A_T32UPU_A032742_20230615T101559" / "IMG_DATA"
        dialog = make_dialog(qtbot, tmp_path)

        select_safe(dialog, str(safe))

        expected = {
            "B02": img_data / "R10m" / f"{SAFE_PREFIX}_B02_10m.jp2",
            "B03": img_data / "R10m" / f"{SAFE_PREFIX}_B03_10m.jp2",
            "B04": img_data / "R10m" / f"{SAFE_PREFIX}_B04_10m.jp2",
            "B08": img_data / "R10m" / f"{SAFE_PREFIX}_B08_10m.jp2",
            "B11": img_data / "R20m" / f"{SAFE_PREFIX}_B11_20m.jp2",
        }
        assert dialog._band_files == expected
        assert table_rows(dialog) == [
            ("B02", "10 m", str(expected["B02"])),
            ("B03", "10 m", str(expected["B03"])),
            ("B04", "10 m", str(expected["B04"])),
            ("B08", "10 m", str(expected["B08"])),
            ("B11", "20 m", str(expected["B11"])),
        ]
        status = dialog._status_label.text()
        assert "Loaded 5 band(s)" in status
        assert "All required bands found" in status
        assert "Missing" not in status

    def test_missing_b11_explains_ndwi_possible_and_mndwi_needs_b11(
        self, qtbot, tmp_path: Path
    ) -> None:
        safe = build_safe_product(tmp_path, omit=("B11",))
        dialog = make_dialog(qtbot, tmp_path)

        select_safe(dialog, str(safe))

        assert set(dialog._band_files) == {"B02", "B03", "B04", "B08"}
        assert [row[0] for row in table_rows(dialog)] == ["B02", "B03", "B04", "B08"]
        status = dialog._status_label.text()
        assert "Loaded 4 band(s)" in status
        assert "Missing: B11 (20 m)." in status
        assert "RGB and NDWI are available" in status
        assert "MNDWI requires B11" in status

    def test_product_with_missing_b11_still_imports_as_geotiff(
        self, qtbot, tmp_path: Path
    ) -> None:
        safe = build_safe_product(tmp_path, omit=("B11",))
        dialog = make_dialog(qtbot, tmp_path)
        select_safe(dialog, str(safe))
        dialog._filename_edit.setText("scene.tif")

        with patch(f"{DIALOG_MODULE}.QMessageBox.information"):
            dialog._on_combine()

        output = tmp_path / "before" / "scene.tif"
        assert output.is_file()
        with rasterio.open(output) as dataset:
            assert dataset.count == 4
            assert dataset.crs.to_string() == UTM32
        assert "Saved" in dialog._status_label.text()

    def test_complete_product_writes_a_five_band_geotiff(
        self, qtbot, tmp_path: Path
    ) -> None:
        safe = build_safe_product(tmp_path)
        dialog = make_dialog(qtbot, tmp_path)
        select_safe(dialog, str(safe))
        dialog._target_after.setChecked(True)
        dialog._filename_edit.setText("scene.tif")

        with patch(f"{DIALOG_MODULE}.QMessageBox.information"):
            dialog._on_combine()

        with rasterio.open(tmp_path / "after" / "scene.tif") as dataset:
            assert dataset.count == 5
            assert dataset.res == (10.0, 10.0)
            assert (dataset.width, dataset.height) == (10, 10)

    def test_discovered_paths_are_passed_to_geotiff_creation(
        self, qtbot, tmp_path: Path
    ) -> None:
        safe = build_safe_product(tmp_path)
        dialog = make_dialog(qtbot, tmp_path)
        select_safe(dialog, str(safe))
        discovered = dict(dialog._band_files)
        dialog._filename_edit.setText("scene.tif")

        with (
            patch(f"{DIALOG_MODULE}.combine_sentinel2_bands_to_geotiff") as combine,
            patch(f"{DIALOG_MODULE}.QMessageBox.information"),
        ):
            dialog._on_combine()

        combine.assert_called_once()
        band_files, output_path = combine.call_args.args
        assert dict(band_files) == discovered
        assert band_files["B03"].parent.name == "R10m"
        assert band_files["B11"].parent.name == "R20m"
        assert output_path == tmp_path / "before" / "scene.tif"

    def test_new_product_replaces_a_previous_selection(
        self, qtbot, tmp_path: Path
    ) -> None:
        dialog = make_dialog(qtbot, tmp_path)
        fill_manually(dialog, tmp_path)
        safe = build_safe_product(tmp_path)

        select_safe(dialog, str(safe))

        assert dialog._table.rowCount() == 5
        assert all(path.is_relative_to(safe) for path in dialog._band_files.values())

    def test_combine_receives_only_the_paths_of_the_newly_selected_product(
        self, qtbot, tmp_path: Path
    ) -> None:
        first = build_safe_product(tmp_path / "first")
        second = build_safe_product(tmp_path / "second", omit=("B11",))
        dialog = make_dialog(qtbot, tmp_path)
        fill_manually(dialog, tmp_path)
        select_safe(dialog, str(first))
        select_safe(dialog, str(second))
        dialog._filename_edit.setText("scene.tif")

        with (
            patch(f"{DIALOG_MODULE}.combine_sentinel2_bands_to_geotiff") as combine,
            patch(f"{DIALOG_MODULE}.QMessageBox.information"),
        ):
            dialog._on_combine()

        band_files, _ = combine.call_args.args
        img_data = (
            second / "GRANULE" / "L2A_T32UPU_A032742_20230615T101559" / "IMG_DATA"
        )
        assert dict(band_files) == {
            code: img_data / "R10m" / f"{SAFE_PREFIX}_{code}_10m.jp2"
            for code in ("B02", "B03", "B04", "B08")
        }
        assert [row[2] for row in table_rows(dialog)] == [
            str(path) for path in band_files.values()
        ]


class TestSelectSafeProductKeepsPreviousSelection:
    def test_cancel_keeps_filled_table_and_status(self, qtbot, tmp_path: Path) -> None:
        dialog = make_dialog(qtbot, tmp_path)
        manual = fill_manually(dialog, tmp_path)
        rows_before = table_rows(dialog)
        status_before = dialog._status_label.text()

        with patch(f"{DIALOG_MODULE}.discover_safe_bands") as discover:
            select_safe(dialog, "")  # Qt returns "" when the user cancels

        discover.assert_not_called()
        assert dialog._band_files == manual
        assert table_rows(dialog) == rows_before
        assert dialog._status_label.text() == status_before

    def test_invalid_product_shows_error_and_keeps_filled_table(
        self, qtbot, tmp_path: Path
    ) -> None:
        dialog = make_dialog(qtbot, tmp_path)
        manual = fill_manually(dialog, tmp_path)
        rows_before = table_rows(dialog)
        not_a_product = tmp_path / "Downloads"
        not_a_product.mkdir()

        select_safe(dialog, str(not_a_product))

        assert dialog._band_files == manual
        assert table_rows(dialog) == rows_before
        status = dialog._status_label.text()
        assert f"Invalid Sentinel-2 product '{not_a_product}'" in status
        assert "no 'GRANULE' folder found" in status
        assert "previous selection was kept" in status

    def test_ambiguous_product_shows_error_and_keeps_filled_table(
        self, qtbot, tmp_path: Path
    ) -> None:
        safe = build_safe_product(tmp_path)
        (safe / "GRANULE" / "L2A_T32UPV_second_granule" / "IMG_DATA").mkdir(
            parents=True
        )
        dialog = make_dialog(qtbot, tmp_path)
        manual = fill_manually(dialog, tmp_path)

        select_safe(dialog, str(safe))

        assert dialog._band_files == manual
        assert dialog._table.rowCount() == 2
        assert "2 granules" in dialog._status_label.text()

    def test_product_without_any_required_band_keeps_filled_table(
        self, qtbot, tmp_path: Path
    ) -> None:
        safe = build_safe_product(tmp_path, omit=("B02", "B03", "B04", "B08", "B11"))
        dialog = make_dialog(qtbot, tmp_path)
        manual = fill_manually(dialog, tmp_path)

        select_safe(dialog, str(safe))

        assert dialog._band_files == manual
        assert "No required band files found" in dialog._status_label.text()

    def test_manual_import_still_works_after_a_product_was_loaded(
        self, qtbot, tmp_path: Path
    ) -> None:
        safe = build_safe_product(tmp_path, omit=("B11",))
        dialog = make_dialog(qtbot, tmp_path)
        select_safe(dialog, str(safe))
        extra_b11 = tmp_path / "extra_B11_20m.tif"
        write_band(extra_b11, 5, 5, 20.0, 500)

        with patch(
            f"{DIALOG_MODULE}.QFileDialog.getOpenFileNames",
            return_value=([str(extra_b11)], ""),
        ):
            dialog._on_add_files()

        assert dialog._band_files["B11"] == extra_b11
        assert dialog._table.rowCount() == 5
