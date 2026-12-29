"""The helpers every wildfire dataset shares: odd WFIGS pages, odd geometry, and empty polygon lookups."""

import io
import json
import zipfile

import polars as pl
import pytest
from wildfire_helpers import fixture

from datasites_wildfire import _common, admin1


def test_pages_without_records_or_ids_are_refused():
    with pytest.raises(ValueError, match="no WFIGS pages"):
        _common.read_pages({})
    with pytest.raises(ValueError, match="page-000: feature without OBJECTID"):
        _common.read_pages(
            {"page-000": json.dumps({"features": [{"attributes": {"x": 1}}]}).encode()}
        )


def test_numbers_that_are_not_numbers_are_null():
    assert [_common.number(v) for v in (None, "n/a", [], "NaN", "1.5", 2)] == [
        None,
        None,
        None,
        None,
        1.5,
        2.0,
    ]


def test_only_areas_have_rings():
    square = [[0, 0], [0, 1], [1, 1], [0, 0]]
    assert _common.rings_of({"type": "Polygon", "coordinates": [square]}) == [square]
    assert _common.rings_of(
        {"type": "MultiPolygon", "coordinates": [[square], [square]]}
    ) == [square, square]
    assert _common.rings_of({"type": "Point", "coordinates": [0, 0]}) == []


def test_lookups_with_no_polygons_or_points_find_nothing():
    points = pl.DataFrame({"pid": [1], "x": [0.5], "y": [0.5]})
    nothing = _common.PolygonIndex(
        _common.edges_frame([("speck", [[[0, 0], [1, 1]]])]), tile_deg=1.0, band_deg=0.1
    )
    assert nothing.contains(points).is_empty() and nothing.near(points, 5).is_empty()
    box = _common.PolygonIndex(
        _common.edges_frame([("box", [[[0, 0], [0, 1], [1, 1], [1, 0]]])]),
        tile_deg=1.0,
        band_deg=0.1,
    )
    assert box.contains(points)["poly"].to_list() == ["box"]
    assert box.contains(points.clear()).is_empty() and box.near(
        points.clear(), 5
    ).columns == ["pid", "poly", "km"]


def test_a_boundary_file_without_its_parts_is_refused():
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(fixture("ne_10m_admin_1_excerpt.zip"))) as src,
        zipfile.ZipFile(out, "w") as z,
    ):
        for name in src.namelist():
            if not name.endswith(".dbf"):
                z.writestr(name, src.read(name))
    with pytest.raises(ValueError, match="Natural Earth zip is missing"):
        admin1._reader(out.getvalue())


def test_a_boundary_file_without_the_us_or_canada_is_refused(monkeypatch):
    monkeypatch.setattr(admin1, "LOADED_COUNTRIES", {"MEX"})
    with pytest.raises(ValueError, match="no US or Canadian polygons"):
        admin1._load.__wrapped__("test", fixture("ne_10m_admin_1_excerpt.zip"))
