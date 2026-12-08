"""Tests for :func:`src.geotiff_export.export_index_comparison_geotiff`.

Same strategy as ``test_geotiff_export.py``: build a
:class:`GeoTiffMetadata` directly, export a small synthetic raster, then
re-open the written file with Rasterio and verify every property
independently of the writer.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import rasterio
from affine import Affine
from rasterio.coords import BoundingBox
from rasterio.crs import CRS
from rasterio.transform import from_origin

from src.exceptions import GeoTiffExportError
from src.geotiff_export import (
    INDEX_COMPARISON_BAND_DESCRIPTION,
    INDEX_COMPARISON_LEGEND,
    INDEX_COMPARISON_NODATA,
    export_index_comparison_geotiff,
)
from src.geotiff_loader import GeoTiffMetadata
from src.geotiff_raster_loader import GeoTiffRasterData
from src.spectral_index_comparison import (
    IndexAgreement,
    SpectralIndexComparison,
    compare_water_indices,
)

UTM32 = CRS.from_epsg(32632)
# Different x and y pixel sizes, so a transposed transform would not match.
TRANSFORM = from_origin(699_960.0, 5_300_040.0, 10.0, 20.0)

I, B, N, M, X = (
    IndexAgreement.INVALID,
    IndexAgreement.BOTH_WATER,
    IndexAgreement.NDWI_ONLY_WATER,
    IndexAgreement.MNDWI_ONLY_WATER,
    IndexAgreement.NO_WATER,
)

#: 3 rows x 5 columns, every class present, no symmetry along any axis.
CLASS_GRID = [
    [B, N, M, X, I],
    [X, X, N, B, M],
    [I, M, X, X, N],
]


def make_metadata(
    width: int, height: int, transform: Affine = TRANSFORM
) -> GeoTiffMetadata:
    """Metadata of a synthetic 3-band Sentinel-2 reference GeoTIFF."""
    left, top = transform.c, transform.f
    return GeoTiffMetadata(
        filename="scene.tif",
        path=Path("/synthetic/scene.tif"),
        width=width,
        height=height,
        band_count=3,
        dtypes=("uint16", "uint16", "uint16"),
        driver="GTiff",
        crs=UTM32,
        epsg=32632,
        bounds=BoundingBox(
            left=left,
            bottom=top + height * transform.e,
            right=left + width * transform.a,
            top=top,
        ),
        pixel_size=(transform.a, -transform.e),
        transform=transform,
        nodata=0.0,
    )


def make_comparison(classes: np.ndarray) -> SpectralIndexComparison:
    nan = np.full(classes.shape, np.nan, dtype=np.float32)
    return SpectralIndexComparison(
        classes=classes,
        ndwi=nan,
        mndwi=nan.copy(),
        ndwi_threshold=0.1,
        mndwi_threshold=0.1,
    )


def grid_comparison() -> SpectralIndexComparison:
    return make_comparison(np.array(CLASS_GRID, dtype=np.uint8))


def export_grid(tmp_path: Path) -> Path:
    comparison = grid_comparison()
    height, width = comparison.classes.shape
    return export_index_comparison_geotiff(
        comparison, make_metadata(width, height), tmp_path / "out" / "comparison.tif"
    )


# ---------------------------------------------------------------------------
# A. GeoTIFF roundtrip
# ---------------------------------------------------------------------------
class TestRoundtrip:
    def test_file_is_written_and_path_returned(self, tmp_path: Path) -> None:
        output = export_grid(tmp_path)

        assert output == tmp_path / "out" / "comparison.tif"
        assert output.is_file()

    def test_band_count_dtype_and_dimensions(self, tmp_path: Path) -> None:
        with rasterio.open(export_grid(tmp_path)) as dataset:
            assert dataset.count == 1
            assert dataset.dtypes == ("uint8",)
            assert dataset.height == 3
            assert dataset.width == 5
            assert dataset.shape == (3, 5)

    def test_crs_and_transform_are_taken_from_the_reference(
        self, tmp_path: Path
    ) -> None:
        with rasterio.open(export_grid(tmp_path)) as dataset:
            assert dataset.crs == UTM32
            assert dataset.transform == TRANSFORM
            assert dataset.res == (10.0, 20.0)
            assert dataset.bounds == BoundingBox(
                699_960.0, 5_300_040.0 - 3 * 20.0, 699_960.0 + 5 * 10.0, 5_300_040.0
            )

    def test_every_pixel_value_is_preserved_at_its_position(
        self, tmp_path: Path
    ) -> None:
        with rasterio.open(export_grid(tmp_path)) as dataset:
            data = dataset.read(1)

        assert data.tolist() == np.array(CLASS_GRID, dtype=np.uint8).tolist()
        # Spot checks by (row, col): a transposed or flipped write fails these.
        assert data[0, 4] == I
        assert data[2, 0] == I
        assert data[0, 1] == N
        assert data[1, 4] == M

    def test_pixel_centres_map_to_the_same_coordinates(self, tmp_path: Path) -> None:
        with rasterio.open(export_grid(tmp_path)) as dataset:
            # Row 1, column 4 (MNDWI only): x = left + 4.5 * 10, y = top - 1.5 * 20
            x, y = dataset.xy(1, 4)
            assert (x, y) == (699_960.0 + 45.0, 5_300_040.0 - 30.0)
            row, col = dataset.index(x, y)
            assert dataset.read(1)[row, col] == M


# ---------------------------------------------------------------------------
# B. NoData and legend
# ---------------------------------------------------------------------------
class TestNoDataAndLegend:
    def test_invalid_class_is_the_nodata_value(self, tmp_path: Path) -> None:
        with rasterio.open(export_grid(tmp_path)) as dataset:
            assert dataset.nodata == 0
            assert dataset.nodatavals == (0.0,)

        assert INDEX_COMPARISON_NODATA == IndexAgreement.INVALID == 0

    def test_only_invalid_pixels_are_masked(self, tmp_path: Path) -> None:
        classes = np.array(CLASS_GRID, dtype=np.uint8)

        with rasterio.open(export_grid(tmp_path)) as dataset:
            masked = dataset.read(1, masked=True)

        np.testing.assert_array_equal(np.ma.getmaskarray(masked), classes == I)
        assert int(np.ma.getmaskarray(masked).sum()) == 2

    @pytest.mark.parametrize(
        "agreement",
        [
            IndexAgreement.NO_WATER,
            IndexAgreement.NDWI_ONLY_WATER,
            IndexAgreement.MNDWI_ONLY_WATER,
            IndexAgreement.BOTH_WATER,
        ],
    )
    def test_real_classes_remain_valid(
        self, tmp_path: Path, agreement: IndexAgreement
    ) -> None:
        classes = np.array(CLASS_GRID, dtype=np.uint8)

        with rasterio.open(export_grid(tmp_path)) as dataset:
            masked = dataset.read(1, masked=True)

        positions = classes == agreement
        assert positions.any()
        assert not np.ma.getmaskarray(masked)[positions].any()
        assert (masked[positions] == agreement).all()

    def test_band_description(self, tmp_path: Path) -> None:
        with rasterio.open(export_grid(tmp_path)) as dataset:
            assert dataset.descriptions == (INDEX_COMPARISON_BAND_DESCRIPTION,)
            assert dataset.descriptions[0] == "NDWI/MNDWI water agreement class"

    def test_legend_is_readable_from_band_tags(self, tmp_path: Path) -> None:
        with rasterio.open(export_grid(tmp_path)) as dataset:
            tags = dataset.tags(1)

        assert {
            int(key.removeprefix("CLASS_")): value
            for key, value in tags.items()
            if key.startswith("CLASS_") and not key.endswith("_DESCRIPTION")
        } == {
            0: "INVALID",
            1: "BOTH_WATER",
            2: "NDWI_ONLY_WATER",
            3: "MNDWI_ONLY_WATER",
            4: "NO_WATER",
        }
        assert tags["CLASS_2_DESCRIPTION"] == "Only NDWI detects water"
        assert tags["CLASS_3_DESCRIPTION"] == "Only MNDWI detects water"
        for agreement, description in INDEX_COMPARISON_LEGEND.items():
            assert tags[f"CLASS_{int(agreement)}_DESCRIPTION"] == description

    def test_legend_covers_every_class(self) -> None:
        assert set(INDEX_COMPARISON_LEGEND) == set(IndexAgreement)

    def test_thresholds_are_stored_as_dataset_tags(self, tmp_path: Path) -> None:
        classes = np.array(CLASS_GRID, dtype=np.uint8)
        comparison = SpectralIndexComparison(
            classes=classes,
            ndwi=np.zeros(classes.shape, dtype=np.float32),
            mndwi=np.zeros(classes.shape, dtype=np.float32),
            ndwi_threshold=0.05,
            mndwi_threshold=0.2,
        )

        output = export_index_comparison_geotiff(
            comparison, make_metadata(5, 3), tmp_path / "comparison.tif"
        )

        with rasterio.open(output) as dataset:
            tags = dataset.tags()
        assert float(tags["NDWI_THRESHOLD"]) == 0.05
        assert float(tags["MNDWI_THRESHOLD"]) == 0.2


# ---------------------------------------------------------------------------
# C. Interplay with the comparison from work block 3
# ---------------------------------------------------------------------------
def test_comparison_of_real_band_values_roundtrips_with_correct_classes(
    tmp_path: Path,
) -> None:
    """B03/B08/B11 reflectances (x 10 000) -> compare -> export -> read.

    The NDWI-only and MNDWI-only pixels sit at different positions; a
    B08/B11 mix-up or swapped classes would exchange them.
    """
    #          open water        NDWI only         MNDWI only
    #          vegetation        NoData            vegetation
    green = np.array([[800, 600, 900], [600, 800, 600]], dtype=np.uint16)
    nir = np.array([[200, 300, 1000], [3000, 200, 3000]], dtype=np.uint16)
    swir = np.array([[100, 700, 300], [1500, 100, 1500]], dtype=np.uint16)
    valid_mask = np.array([[True, True, True], [True, False, True]])
    transform = from_origin(699_960.0, 5_300_040.0, 10.0, 10.0)
    raster = GeoTiffRasterData(
        path=Path("scene.tif"),
        data=np.stack([green, nir, swir]),
        valid_mask=valid_mask,
        nodata=0,
        band_descriptions=("B03", "B08", "B11"),
    )

    comparison = compare_water_indices(raster)
    output = export_index_comparison_geotiff(
        comparison,
        make_metadata(width=3, height=2, transform=transform),
        tmp_path / "comparison.tif",
    )

    with rasterio.open(output) as dataset:
        data = dataset.read(1)
        masked = dataset.read(1, masked=True)
        tags = dataset.tags(1)

    assert data.tolist() == [[B, N, M], [X, I, X]]
    assert tags[f"CLASS_{data[0, 1]}"] == "NDWI_ONLY_WATER"
    assert tags[f"CLASS_{data[0, 2]}"] == "MNDWI_ONLY_WATER"
    assert np.ma.getmaskarray(masked).tolist() == [
        [False, False, False],
        [False, True, False],
    ]


# ---------------------------------------------------------------------------
# D. Error handling
# ---------------------------------------------------------------------------
class TestErrors:
    def test_mismatched_shape_is_rejected_with_a_clear_message(
        self, tmp_path: Path
    ) -> None:
        comparison = grid_comparison()  # 3 x 5

        with pytest.raises(ValueError) as info:
            export_index_comparison_geotiff(
                comparison, make_metadata(width=3, height=5), tmp_path / "c.tif"
            )

        assert str(info.value) == (
            "comparison classes shape (3, 5) does not match geo_metadata "
            "dimensions (5, 3) (height, width)."
        )

    def test_mismatched_shape_leaves_an_existing_file_untouched(
        self, tmp_path: Path
    ) -> None:
        output = export_grid(tmp_path)
        original = output.read_bytes()
        wrong = make_comparison(np.full((2, 2), B, dtype=np.uint8))

        with pytest.raises(ValueError, match="does not match"):
            export_index_comparison_geotiff(wrong, make_metadata(5, 3), output)

        assert output.read_bytes() == original
        with rasterio.open(output) as dataset:
            assert dataset.read(1).tolist() == (
                np.array(CLASS_GRID, dtype=np.uint8).tolist()
            )

    def test_mismatched_shape_does_not_create_a_file(self, tmp_path: Path) -> None:
        output = tmp_path / "new" / "comparison.tif"

        with pytest.raises(ValueError):
            export_index_comparison_geotiff(
                grid_comparison(), make_metadata(4, 4), output
            )

        assert not output.exists()
        assert not output.parent.exists()

    def test_wrong_dtype_is_rejected(self, tmp_path: Path) -> None:
        comparison = make_comparison(np.array(CLASS_GRID, dtype=np.int32))

        with pytest.raises(ValueError, match="2-D uint8"):
            export_index_comparison_geotiff(
                comparison, make_metadata(5, 3), tmp_path / "c.tif"
            )

    def test_unknown_class_value_is_rejected(self, tmp_path: Path) -> None:
        classes = np.array(CLASS_GRID, dtype=np.uint8)
        classes[1, 1] = 7

        with pytest.raises(ValueError, match=r"values \[7\]"):
            export_index_comparison_geotiff(
                make_comparison(classes), make_metadata(5, 3), tmp_path / "c.tif"
            )

    def test_unwritable_output_path_raises_geotiff_export_error(
        self, tmp_path: Path
    ) -> None:
        blocker = tmp_path / "blocker"
        blocker.write_text("a file, not a folder")

        with pytest.raises(GeoTiffExportError):
            export_index_comparison_geotiff(
                grid_comparison(), make_metadata(5, 3), blocker / "comparison.tif"
            )
