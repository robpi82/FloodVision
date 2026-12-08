"""Tests for :mod:`src.spectral_index_comparison`.

Band values are Level-2A surface reflectances scaled by 10 000 (as in
real Sentinel-2 products), so every test pushes real band numbers through
the full NDWI/MNDWI calculation instead of injecting index values.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from src.geotiff_raster_loader import GeoTiffRasterData
from src.spectral_detector import DEFAULT_SPECTRAL_THRESHOLD, SpectralWaterDetector
from src.spectral_index_comparison import (
    IndexAgreement,
    compare_water_indices,
    compare_water_indices_from_bands,
)
from src.spectral_indices import SPECTRAL_INDEX_MNDWI, SPECTRAL_INDEX_NDWI

# (B03 green, B08 NIR, B11 SWIR) per land-cover type, with the indices
# they produce:
#                                           NDWI      MNDWI
OPEN_WATER = (800, 200, 100)  #            0.600     0.778  -> both
NDWI_ONLY = (600, 300, 700)  #             0.333    -0.077  -> NDWI only
MNDWI_ONLY = (900, 1000, 300)  #          -0.053     0.500  -> MNDWI only
VEGETATION = (600, 3000, 1500)  #         -0.667    -0.429  -> neither


def bands_from_pixels(
    pixels: list[list[tuple[int, int, int]]],
    dtype: type = np.uint16,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Split a 2-D grid of (B03, B08, B11) tuples into three band arrays."""
    stacked = np.array(pixels, dtype=dtype)
    return stacked[..., 0], stacked[..., 1], stacked[..., 2]


def make_raster(
    bands: dict[str, np.ndarray],
    valid_mask: np.ndarray | None = None,
) -> GeoTiffRasterData:
    """Build a raster whose band order follows the dict's key order."""
    first = next(iter(bands.values()))
    return GeoTiffRasterData(
        path=Path("sentinel2_test.tif"),
        data=np.stack(list(bands.values())),
        valid_mask=(
            np.ones(first.shape, dtype=bool) if valid_mask is None else valid_mask
        ),
        nodata=0,
        band_descriptions=tuple(bands),
    )


# ---------------------------------------------------------------------------
# The five classes
# ---------------------------------------------------------------------------
class TestClasses:
    def test_every_class_is_assigned_from_real_band_values(self) -> None:
        green, nir, swir = bands_from_pixels(
            [
                [OPEN_WATER, NDWI_ONLY, MNDWI_ONLY],
                [VEGETATION, OPEN_WATER, VEGETATION],
            ]
        )
        valid_mask = np.array([[True, True, True], [True, False, True]])

        result = compare_water_indices_from_bands(
            green, nir, swir, valid_mask=valid_mask
        )

        assert result.classes.dtype == np.uint8
        assert result.classes.tolist() == [
            [
                IndexAgreement.BOTH_WATER,
                IndexAgreement.NDWI_ONLY_WATER,
                IndexAgreement.MNDWI_ONLY_WATER,
            ],
            [
                IndexAgreement.NO_WATER,
                IndexAgreement.INVALID,
                IndexAgreement.NO_WATER,
            ],
        ]

    def test_counts_report_every_class(self) -> None:
        green, nir, swir = bands_from_pixels(
            [[OPEN_WATER, NDWI_ONLY, MNDWI_ONLY, VEGETATION, VEGETATION]]
        )
        valid_mask = np.array([[True, True, True, True, False]])

        counts = compare_water_indices_from_bands(
            green, nir, swir, valid_mask=valid_mask
        ).counts()

        assert counts == {
            IndexAgreement.INVALID: 1,
            IndexAgreement.BOTH_WATER: 1,
            IndexAgreement.NDWI_ONLY_WATER: 1,
            IndexAgreement.MNDWI_ONLY_WATER: 1,
            IndexAgreement.NO_WATER: 1,
        }

    def test_class_values_are_stable(self) -> None:
        """Pixel values are part of the contract for later export."""
        assert {agreement.name: int(agreement) for agreement in IndexAgreement} == {
            "INVALID": 0,
            "BOTH_WATER": 1,
            "NDWI_ONLY_WATER": 2,
            "MNDWI_ONLY_WATER": 3,
            "NO_WATER": 4,
        }


# ---------------------------------------------------------------------------
# Real band values through the calculation (B08/B11 must not be swapped)
# ---------------------------------------------------------------------------
class TestBandAssignment:
    def test_index_values_come_from_the_correct_bands(self) -> None:
        green, nir, swir = bands_from_pixels([[NDWI_ONLY, MNDWI_ONLY]])

        result = compare_water_indices_from_bands(green, nir, swir)

        # NDWI = (B03 - B08) / (B03 + B08); MNDWI = (B03 - B11) / (B03 + B11)
        np.testing.assert_allclose(result.ndwi, [[300 / 900, -100 / 1900]], rtol=1e-6)
        np.testing.assert_allclose(result.mndwi, [[-100 / 1300, 600 / 1200]], rtol=1e-6)
        assert result.classes.tolist() == [
            [IndexAgreement.NDWI_ONLY_WATER, IndexAgreement.MNDWI_ONLY_WATER]
        ]

    def test_bands_are_located_by_description_not_by_position(self) -> None:
        """With B11 stored first and B08 last, a positional lookup (or a
        B08/B11 mix-up) would swap the NDWI-only and MNDWI-only classes."""
        green, nir, swir = bands_from_pixels([[NDWI_ONLY, MNDWI_ONLY, OPEN_WATER]])
        raster = make_raster({"B11": swir, "B03": green, "B08": nir})

        result = compare_water_indices(raster)

        assert result.classes.tolist() == [
            [
                IndexAgreement.NDWI_ONLY_WATER,
                IndexAgreement.MNDWI_ONLY_WATER,
                IndexAgreement.BOTH_WATER,
            ]
        ]
        np.testing.assert_allclose(result.ndwi[0, 1], -100 / 1900, rtol=1e-6)
        np.testing.assert_allclose(result.mndwi[0, 1], 600 / 1200, rtol=1e-6)

    def test_raster_valid_mask_marks_nodata_invalid(self) -> None:
        green, nir, swir = bands_from_pixels([[OPEN_WATER, OPEN_WATER]])
        raster = make_raster(
            {"B03": green, "B08": nir, "B11": swir},
            valid_mask=np.array([[True, False]]),
        )

        result = compare_water_indices(raster)

        assert result.classes.tolist() == [
            [IndexAgreement.BOTH_WATER, IndexAgreement.INVALID]
        ]


# ---------------------------------------------------------------------------
# Invalid pixels are never dry land and never a disagreement
# ---------------------------------------------------------------------------
class TestInvalidPixels:
    def test_zero_denominator_for_mndwi_only_is_invalid_not_dry(self) -> None:
        """B03 = B11 = 0: NDWI is defined (-1), MNDWI is not. The existing
        MNDWI calculation maps this to 0.0, which must not count as dry."""
        green, nir, swir = bands_from_pixels([[(0, 500, 0), VEGETATION]])

        result = compare_water_indices_from_bands(green, nir, swir)

        assert result.classes[0, 0] == IndexAgreement.INVALID
        assert np.isnan(result.mndwi[0, 0])
        assert result.ndwi[0, 0] == pytest.approx(-1.0)
        assert result.counts()[IndexAgreement.NO_WATER] == 1

    def test_zero_denominator_for_ndwi_only_is_invalid_not_a_disagreement(
        self,
    ) -> None:
        """B03 = B08 = 0 with B11 > 0: only MNDWI is defined, so the pixel
        must not become "MNDWI only" or "no water"."""
        green, nir, swir = bands_from_pixels([[(0, 0, 400)]])

        result = compare_water_indices_from_bands(green, nir, swir)

        assert result.classes[0, 0] == IndexAgreement.INVALID
        assert np.isnan(result.ndwi[0, 0])
        counts = result.counts()
        assert counts[IndexAgreement.MNDWI_ONLY_WATER] == 0
        assert counts[IndexAgreement.NO_WATER] == 0

    def test_non_finite_band_values_are_invalid(self) -> None:
        green, nir, swir = bands_from_pixels(
            [[OPEN_WATER, OPEN_WATER, OPEN_WATER]], dtype=np.float32
        )
        green[0, 0] = np.nan
        swir[0, 1] = np.inf

        result = compare_water_indices_from_bands(green, nir, swir)

        assert result.classes.tolist() == [
            [
                IndexAgreement.INVALID,
                IndexAgreement.INVALID,
                IndexAgreement.BOTH_WATER,
            ]
        ]

    def test_valid_mask_excludes_pixels_that_would_otherwise_be_water(self) -> None:
        green, nir, swir = bands_from_pixels([[OPEN_WATER, OPEN_WATER]])

        result = compare_water_indices_from_bands(
            green, nir, swir, valid_mask=np.array([[False, True]])
        )

        assert result.valid_mask.tolist() == [[False, True]]
        assert np.isnan(result.ndwi[0, 0])
        assert np.isnan(result.mndwi[0, 0])

    def test_fully_invalid_scene_yields_only_invalid_pixels(self) -> None:
        green, nir, swir = bands_from_pixels([[OPEN_WATER, VEGETATION]])

        result = compare_water_indices_from_bands(
            green, nir, swir, valid_mask=np.zeros((1, 2), dtype=bool)
        )

        assert result.counts()[IndexAgreement.INVALID] == 2
        assert not result.valid_mask.any()


# ---------------------------------------------------------------------------
# Missing bands and input validation
# ---------------------------------------------------------------------------
class TestMissingBands:
    def test_missing_b11_raises_the_projects_band_error(self) -> None:
        green, nir, _ = bands_from_pixels([[OPEN_WATER]])
        raster = make_raster({"B03": green, "B08": nir})

        with pytest.raises(
            ValueError, match="Required Sentinel-2 band B11 is not available"
        ):
            compare_water_indices(raster)

    def test_missing_b08_raises_the_projects_band_error(self) -> None:
        green, _, swir = bands_from_pixels([[OPEN_WATER]])
        raster = make_raster({"B03": green, "B11": swir})

        with pytest.raises(
            ValueError, match="Required Sentinel-2 band B08 is not available"
        ):
            compare_water_indices(raster)

    def test_bands_of_different_shape_are_rejected(self) -> None:
        green, nir, swir = bands_from_pixels([[OPEN_WATER, OPEN_WATER]])

        with pytest.raises(ValueError, match="same shape"):
            compare_water_indices_from_bands(green, nir, swir[:, :1])

    def test_valid_mask_of_different_shape_is_rejected(self) -> None:
        green, nir, swir = bands_from_pixels([[OPEN_WATER, OPEN_WATER]])

        with pytest.raises(ValueError, match="Valid mask"):
            compare_water_indices_from_bands(
                green, nir, swir, valid_mask=np.ones((2, 2), dtype=bool)
            )


# ---------------------------------------------------------------------------
# Threshold rule (water only if index > threshold)
# ---------------------------------------------------------------------------
class TestThreshold:
    def test_index_exactly_at_threshold_is_not_water(self) -> None:
        # 750/250 and 750/250: NDWI = MNDWI = 500 / 1000 = 0.5 exactly.
        green, nir, swir = bands_from_pixels([[(750, 250, 250)]])

        result = compare_water_indices_from_bands(
            green, nir, swir, ndwi_threshold=0.5, mndwi_threshold=0.5
        )

        assert result.ndwi[0, 0] == 0.5
        assert result.mndwi[0, 0] == 0.5
        assert result.classes[0, 0] == IndexAgreement.NO_WATER

    def test_index_just_above_threshold_is_water(self) -> None:
        green, nir, swir = bands_from_pixels([[(751, 250, 250)]])

        result = compare_water_indices_from_bands(
            green, nir, swir, ndwi_threshold=0.5, mndwi_threshold=0.5
        )

        assert result.classes[0, 0] == IndexAgreement.BOTH_WATER

    def test_index_at_zero_threshold_with_equal_bands_is_not_water(self) -> None:
        green, nir, swir = bands_from_pixels([[(500, 500, 500)]])

        result = compare_water_indices_from_bands(
            green, nir, swir, ndwi_threshold=0.0, mndwi_threshold=0.0
        )

        assert result.classes[0, 0] == IndexAgreement.NO_WATER

    def test_thresholds_apply_to_their_own_index(self) -> None:
        # NDWI = 0.5, MNDWI = 0.2
        green, nir, swir = bands_from_pixels([[(750, 250, 500)]])

        result = compare_water_indices_from_bands(
            green, nir, swir, ndwi_threshold=0.6, mndwi_threshold=0.1
        )

        assert result.classes[0, 0] == IndexAgreement.MNDWI_ONLY_WATER
        assert result.ndwi_threshold == 0.6
        assert result.mndwi_threshold == 0.1

    def test_default_thresholds_match_the_single_index_detection(self) -> None:
        green, nir, swir = bands_from_pixels([[OPEN_WATER]])

        result = compare_water_indices_from_bands(green, nir, swir)

        assert result.ndwi_threshold == DEFAULT_SPECTRAL_THRESHOLD
        assert result.mndwi_threshold == DEFAULT_SPECTRAL_THRESHOLD


# ---------------------------------------------------------------------------
# Consistency with the existing single-index detection
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("spectral_index", "water_classes"),
    [
        (
            SPECTRAL_INDEX_NDWI,
            {IndexAgreement.BOTH_WATER, IndexAgreement.NDWI_ONLY_WATER},
        ),
        (
            SPECTRAL_INDEX_MNDWI,
            {IndexAgreement.BOTH_WATER, IndexAgreement.MNDWI_ONLY_WATER},
        ),
    ],
)
def test_comparison_agrees_with_single_index_detector_on_valid_pixels(
    spectral_index: str, water_classes: set[IndexAgreement]
) -> None:
    rng = np.random.default_rng(seed=7)
    shape = (20, 20)
    green = rng.integers(1, 3000, size=shape, dtype=np.uint16)
    nir = rng.integers(1, 3000, size=shape, dtype=np.uint16)
    swir = rng.integers(1, 3000, size=shape, dtype=np.uint16)
    valid_mask = rng.random(shape) > 0.1
    raster = make_raster({"B03": green, "B08": nir, "B11": swir}, valid_mask=valid_mask)

    comparison = compare_water_indices(
        raster, ndwi_threshold=0.05, mndwi_threshold=0.05
    )
    single = SpectralWaterDetector(
        ndwi_threshold=0.05, spectral_index=spectral_index
    ).detect(raster)

    valid = comparison.valid_mask
    assert valid.sum() > 0
    comparison_water = np.isin(comparison.classes, list(water_classes))
    np.testing.assert_array_equal(comparison_water[valid], single.mask[valid] == 255)
