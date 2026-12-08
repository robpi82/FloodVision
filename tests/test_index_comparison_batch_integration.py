"""Integration tests: NDWI/MNDWI comparison maps as optional batch output.

Every test runs the real :class:`BatchProcessor` on small synthetic,
georeferenced Sentinel-2-like GeoTIFFs and reads the written maps back
with Rasterio. Band values are Level-2A reflectances scaled by 10 000.
"""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from src import geotiff_export
from src.batch_processor import (
    INDEX_COMPARISON_FILENAMES,
    BatchProcessor,
    ProcessingStatus,
)
from src.image_loader import ImageLoader
from src.spectral_detector import SpectralWaterDetector
from src.spectral_index_comparison import IndexAgreement
from src.water_detection import HSVWaterDetector

HEIGHT, WIDTH = 4, 6
UTM32 = "EPSG:32632"
TRANSFORM = from_origin(699_960.0, 5_300_040.0, 10.0, 10.0)
PAIR = "scene.tif"

# (B03 green, B08 NIR, B11 SWIR)              NDWI     MNDWI
WATER = (800, 200, 100)  #                    0.600    0.778
NDWI_ONLY = (600, 300, 700)  #                0.333   -0.077
MNDWI_ONLY = (900, 1000, 300)  #             -0.053    0.500
DRY = (600, 3000, 1500)  #                   -0.667   -0.429
MODERATE = (750, 500, 500)  #                 0.200    0.200
NODATA = (0, 0, 0)

B, N, M, X, I = (
    IndexAgreement.BOTH_WATER,
    IndexAgreement.NDWI_ONLY_WATER,
    IndexAgreement.MNDWI_ONLY_WATER,
    IndexAgreement.NO_WATER,
    IndexAgreement.INVALID,
)

#: Pixels deviating from DRY, per scene. Before and after differ on purpose.
BEFORE_PIXELS = {(0, 0): NDWI_ONLY, (1, 2): WATER}
AFTER_PIXELS = {(0, 0): MNDWI_ONLY, (1, 2): WATER, (2, 4): WATER, (3, 1): NDWI_ONLY}


def expected_classes(pixels: dict[tuple[int, int], tuple[int, int, int]]) -> list:
    classes = np.full((HEIGHT, WIDTH), X, dtype=np.uint8)
    lookup = {WATER: B, NDWI_ONLY: N, MNDWI_ONLY: M, DRY: X, NODATA: I}
    for (row, col), pixel in pixels.items():
        classes[row, col] = lookup[pixel]
    return classes.tolist()


def write_scene(
    path: Path,
    pixels: dict[tuple[int, int], tuple[int, int, int]],
    *,
    with_b11: bool = True,
) -> None:
    """Write a Sentinel-2-like GeoTIFF (B02, B03, B04, B08[, B11])."""
    codes = ["B02", "B03", "B04", "B08"] + (["B11"] if with_b11 else [])
    green = np.full((HEIGHT, WIDTH), DRY[0], dtype=np.uint16)
    nir = np.full((HEIGHT, WIDTH), DRY[1], dtype=np.uint16)
    swir = np.full((HEIGHT, WIDTH), DRY[2], dtype=np.uint16)
    rgb_fill = np.full((HEIGHT, WIDTH), 500, dtype=np.uint16)
    blue, red = rgb_fill.copy(), rgb_fill.copy()
    for (row, col), (g, n, s) in pixels.items():
        green[row, col], nir[row, col], swir[row, col] = g, n, s
        if (g, n, s) == NODATA:
            blue[row, col] = red[row, col] = 0
    bands = [blue, green, red, nir] + ([swir] if with_b11 else [])

    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=WIDTH,
        height=HEIGHT,
        count=len(bands),
        dtype="uint16",
        crs=UTM32,
        transform=TRANSFORM,
        nodata=0,
    ) as dataset:
        dataset.write(np.stack(bands))
        for index, code in enumerate(codes, start=1):
            dataset.set_band_description(index, code)


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path, Path]:
    return tmp_path / "before", tmp_path / "after", tmp_path / "output"


def make_scenes(dirs: tuple[Path, Path, Path], *, after_has_b11: bool = True) -> None:
    before_dir, after_dir, _ = dirs
    write_scene(before_dir / PAIR, BEFORE_PIXELS)
    write_scene(after_dir / PAIR, AFTER_PIXELS, with_b11=after_has_b11)


def run_batch(
    dirs: tuple[Path, Path, Path],
    *,
    export_index_comparison: bool,
    detector=None,
):
    before_dir, after_dir, output_dir = dirs
    processor = BatchProcessor(
        loader=ImageLoader(),
        detector=detector or SpectralWaterDetector(ndwi_threshold=0.1),
        before_dir=before_dir,
        after_dir=after_dir,
        output_dir=output_dir,
        export_index_comparison=export_index_comparison,
    )
    return processor.run()


def comparison_paths(dirs: tuple[Path, Path, Path]) -> tuple[Path, Path]:
    product_dir = dirs[2] / "scene"
    return tuple(product_dir / name for name in INDEX_COMPARISON_FILENAMES)


def read_classes(path: Path) -> list:
    with rasterio.open(path) as dataset:
        return dataset.read(1).tolist()


def leftover_files(dirs: tuple[Path, Path, Path]) -> list[str]:
    product_dir = dirs[2] / "scene"
    if not product_dir.exists():
        return []
    return sorted(p.name for p in product_dir.iterdir() if "index_comparison" in p.name)


# ---------------------------------------------------------------------------
# Option enabled
# ---------------------------------------------------------------------------
class TestEnabled:
    def test_both_maps_are_written_with_their_own_scene_classes(
        self, dirs: tuple[Path, Path, Path]
    ) -> None:
        make_scenes(dirs)

        result = run_batch(dirs, export_index_comparison=True)

        assert result.records[0].status is ProcessingStatus.SUCCESS
        before_map, after_map = comparison_paths(dirs)
        assert before_map.name == "before_index_comparison.tif"
        assert after_map.name == "after_index_comparison.tif"
        assert read_classes(before_map) == expected_classes(BEFORE_PIXELS)
        assert read_classes(after_map) == expected_classes(AFTER_PIXELS)
        # Concrete pixels: the same position differs between the scenes.
        assert read_classes(before_map)[0][0] == N
        assert read_classes(after_map)[0][0] == M
        assert read_classes(before_map)[2][4] == X
        assert read_classes(after_map)[2][4] == B

    def test_maps_are_georeferenced_with_nodata_and_no_partial_files(
        self, dirs: tuple[Path, Path, Path]
    ) -> None:
        make_scenes(dirs)

        run_batch(dirs, export_index_comparison=True)

        for path in comparison_paths(dirs):
            with rasterio.open(path) as dataset:
                assert dataset.crs.to_string() == UTM32
                assert dataset.transform == TRANSFORM
                assert (dataset.height, dataset.width) == (HEIGHT, WIDTH)
                assert dataset.nodata == 0
        assert leftover_files(dirs) == sorted(INDEX_COMPARISON_FILENAMES)

    def test_existing_products_are_still_written(
        self, dirs: tuple[Path, Path, Path]
    ) -> None:
        make_scenes(dirs)

        run_batch(dirs, export_index_comparison=True)

        product_dir = dirs[2] / "scene"
        for name in ("new_flood_mask.tif", "before_index.tif", "after_index.tif"):
            assert (product_dir / name).is_file()

    def test_nodata_pixel_becomes_invalid_class(
        self, dirs: tuple[Path, Path, Path]
    ) -> None:
        before_dir, after_dir, _ = dirs
        write_scene(before_dir / PAIR, BEFORE_PIXELS)
        write_scene(after_dir / PAIR, {**AFTER_PIXELS, (3, 5): NODATA})

        run_batch(dirs, export_index_comparison=True)

        _, after_map = comparison_paths(dirs)
        assert read_classes(after_map)[3][5] == I
        assert read_classes(after_map) == expected_classes(
            {**AFTER_PIXELS, (3, 5): NODATA}
        )


class TestThreshold:
    @pytest.mark.parametrize(
        ("threshold", "expected"),
        [(0.1, IndexAgreement.BOTH_WATER), (0.3, IndexAgreement.NO_WATER)],
    )
    def test_configured_threshold_reaches_the_comparison(
        self,
        dirs: tuple[Path, Path, Path],
        threshold: float,
        expected: IndexAgreement,
    ) -> None:
        before_dir, after_dir, _ = dirs
        write_scene(before_dir / PAIR, {(2, 2): MODERATE})  # NDWI = MNDWI = 0.2
        write_scene(after_dir / PAIR, {(2, 2): MODERATE})

        run_batch(
            dirs,
            export_index_comparison=True,
            detector=SpectralWaterDetector(ndwi_threshold=threshold),
        )

        for path in comparison_paths(dirs):
            assert read_classes(path)[2][2] == expected
            with rasterio.open(path) as dataset:
                assert float(dataset.tags()["NDWI_THRESHOLD"]) == threshold
                assert float(dataset.tags()["MNDWI_THRESHOLD"]) == threshold


# ---------------------------------------------------------------------------
# Option disabled / not applicable
# ---------------------------------------------------------------------------
class TestNotWritten:
    def test_option_is_off_by_default(self, dirs: tuple[Path, Path, Path]) -> None:
        make_scenes(dirs)
        before_dir, after_dir, output_dir = dirs

        result = BatchProcessor(
            loader=ImageLoader(),
            detector=SpectralWaterDetector(ndwi_threshold=0.1),
            before_dir=before_dir,
            after_dir=after_dir,
            output_dir=output_dir,
        ).run()

        assert result.records[0].status is ProcessingStatus.SUCCESS
        assert (output_dir / "scene" / "after_index.tif").is_file()
        assert leftover_files(dirs) == []

    def test_hsv_mode_writes_no_maps_even_when_requested(
        self, dirs: tuple[Path, Path, Path], caplog: pytest.LogCaptureFixture
    ) -> None:
        make_scenes(dirs)
        caplog.set_level(logging.WARNING, logger="src.batch_processor")

        result = run_batch(
            dirs, export_index_comparison=True, detector=HSVWaterDetector()
        )

        assert result.records[0].status is ProcessingStatus.SUCCESS
        assert (dirs[2] / "scene" / "new_flood_mask.tif").is_file()
        assert leftover_files(dirs) == []
        assert any("require spectral detection" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# Missing B11 in the after scene only
# ---------------------------------------------------------------------------
class TestMissingBand:
    def test_ndwi_analysis_succeeds_without_any_comparison_map(
        self, dirs: tuple[Path, Path, Path], caplog: pytest.LogCaptureFixture
    ) -> None:
        make_scenes(dirs, after_has_b11=False)
        caplog.set_level(logging.WARNING, logger="src.batch_processor")

        result = run_batch(dirs, export_index_comparison=True)

        record = result.records[0]
        assert record.status is ProcessingStatus.SUCCESS
        assert record.error_message is None
        assert record.water_after_percent == pytest.approx(3 / 24 * 100)
        assert (dirs[2] / "scene" / "after_index.tif").is_file()
        # Neither map -- in particular not the before map whose bands exist.
        assert leftover_files(dirs) == []

        messages = [r.getMessage() for r in caplog.records]
        reason = next(m for m in messages if "comparison maps skipped" in m)
        assert "the after image" in reason
        assert "lacks B11" in reason
        assert str(dirs[1] / PAIR) in reason
        assert "the before image" not in reason


# ---------------------------------------------------------------------------
# Repeated runs in the same output directory
# ---------------------------------------------------------------------------
class TestRepeatedRuns:
    def test_disabled_rerun_removes_maps_of_the_previous_run(
        self, dirs: tuple[Path, Path, Path]
    ) -> None:
        make_scenes(dirs)
        run_batch(dirs, export_index_comparison=True)
        assert leftover_files(dirs) == sorted(INDEX_COMPARISON_FILENAMES)

        run_batch(dirs, export_index_comparison=False)

        assert leftover_files(dirs) == []
        assert (dirs[2] / "scene" / "after_index.tif").is_file()

    def test_rerun_with_missing_band_removes_maps_of_the_previous_run(
        self, dirs: tuple[Path, Path, Path]
    ) -> None:
        make_scenes(dirs)
        run_batch(dirs, export_index_comparison=True)

        write_scene(dirs[1] / PAIR, AFTER_PIXELS, with_b11=False)
        result = run_batch(dirs, export_index_comparison=True)

        assert result.records[0].status is ProcessingStatus.SUCCESS
        assert leftover_files(dirs) == []

    def test_rerun_overwrites_maps_with_the_current_data(
        self, dirs: tuple[Path, Path, Path]
    ) -> None:
        make_scenes(dirs)
        run_batch(dirs, export_index_comparison=True)

        new_after = {(3, 3): MNDWI_ONLY}
        write_scene(dirs[1] / PAIR, new_after)
        run_batch(dirs, export_index_comparison=True)

        before_map, after_map = comparison_paths(dirs)
        assert read_classes(before_map) == expected_classes(BEFORE_PIXELS)
        assert read_classes(after_map) == expected_classes(new_after)

    def test_stale_single_map_and_partial_file_are_removed(
        self, dirs: tuple[Path, Path, Path]
    ) -> None:
        """Leftovers of an interrupted earlier run never survive."""
        make_scenes(dirs, after_has_b11=False)
        product_dir = dirs[2] / "scene"
        product_dir.mkdir(parents=True)
        (product_dir / "before_index_comparison.tif").write_bytes(b"stale")
        (product_dir / "after_index_comparison.partial.tif").write_bytes(b"stale")

        run_batch(dirs, export_index_comparison=True)

        assert leftover_files(dirs) == []

    def test_failure_while_writing_leaves_no_half_pair(
        self,
        dirs: tuple[Path, Path, Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        make_scenes(dirs)
        run_batch(dirs, export_index_comparison=True)  # leaves a complete pair

        real_export = geotiff_export.export_index_comparison_geotiff
        calls: list[Path] = []

        def fail_on_second_map(comparison, geo_metadata, output_path):
            calls.append(output_path)
            if len(calls) == 2:
                raise OSError("disk full")
            return real_export(comparison, geo_metadata, output_path)

        monkeypatch.setattr(
            geotiff_export, "export_index_comparison_geotiff", fail_on_second_map
        )

        result = run_batch(dirs, export_index_comparison=True)

        assert len(calls) == 2
        assert result.records[0].status is ProcessingStatus.FAILED
        assert "disk full" in (result.records[0].error_message or "")
        assert leftover_files(dirs) == []
