"""Local coordinates in the Rust apps: Rust shifts every position by the Nullpunkt (needs ``bimfabrikhh_core_rs``)."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import ifcopenshell
import numpy as np
import pytest
from ifcopenshell.util.placement import get_local_placement
from pyproj import Transformer

from BIMFabrikHH_core.apps.boreholes.generic_rust.app import BoreholesRustApp
from BIMFabrikHH_core.apps.city.generic_rust.app import CityRustApp
from BIMFabrikHH_core.apps.terrain.generic_rust.app import TerrainRustApp
from BIMFabrikHH_core.apps.trees.generic.app import TreesGenericApp
from BIMFabrikHH_core.apps.trees.generic_rust.app import TreesRustApp
from BIMFabrikHH_core.core.georeferencing import CoordinateTransformer
from BIMFabrikHH_core.core.model_creator import rust_origin_options
from BIMFabrikHH_core.data_models import TreeRecord
from BIMFabrikHH_core.data_models.boreholes import BoreholeLayer, BoreholeRecord
from BIMFabrikHH_core.data_models.params_basepoint import BasepointParams
from BIMFabrikHH_core.data_models.params_tree import RequestParams
from BIMFabrikHH_core.data_models.terrain_mesh import TerrainMesh

pytest.importorskip("bimfabrikhh_core_rs")

TREE_25832 = (565100.0, 5933600.0, 7.0)
NULLPUNKT_25832 = (565000.0, 5933500.0, 2.5)
GK = 10285
MODES = ("absolute", "map_conversion", "site")
CITY_TILE = Path(__file__).resolve().parents[1] / "examples" / "assets" / "LoD1_32_564_5934_1_HH.xml"
CITY_BUILDING = "DEHHALKAJ0000p7f"


def _tree() -> TreeRecord:
    return TreeRecord(
        name="Baum_A",
        position=TREE_25832,
        kronendurchmesser=5.0,
        stammdurchmesser=0.4,
        detail=1,
        segments=8,
        baumhoehe=10.0,
    )


def _borehole() -> BoreholeRecord:
    layer = BoreholeLayer(
        layer_id="BDHH_TEST1_0",
        from_depth=0.0,
        to_depth=2.3,
        upper_height=14.3,
        lower_height=12.0,
        thickness=2.3,
        hauptgemengteil="mS",
    )
    return BoreholeRecord(
        borehole_id="BDHH_TEST1",
        archive_id="",
        easting=TREE_25832[0],
        northing=TREE_25832[1],
        ansatzhoehe_nn=14.3,
        groundwater=None,
        layers=[layer],
    )


def _request(mode: str, **kwargs) -> RequestParams:
    return RequestParams(
        source_epsg=25832, basepoint=BasepointParams(x=565000.0, y=5933500.0, z=2.5), origin_mode=mode, **kwargs
    )


def _world_points(model: ifcopenshell.file, name: str) -> np.ndarray:
    """Vertices of the ``name`` proxies (``"*"``: all but the Nullpunktobjekt) in map coordinates."""
    (conversion,) = model.by_type("IfcMapConversion")
    shift = np.array([conversion.Eastings, conversion.Northings, conversion.OrthogonalHeight])
    points = []
    for proxy in model.by_type("IfcBuildingElementProxy"):
        if (proxy.Name == "Nullpunktobjekt") != (name == "Nullpunktobjekt"):
            continue
        matrix = get_local_placement(proxy.ObjectPlacement)
        for representation in proxy.Representation.Representations:
            for item in representation.Items:
                coords = np.array(item.Coordinates.CoordList)
                points.append((matrix @ np.c_[coords, np.ones(len(coords))].T).T[:, :3] + shift)
    return np.vstack(points)


def _local_placement_xyz(model: ifcopenshell.file, name: str) -> np.ndarray:
    (proxy,) = [p for p in model.by_type("IfcBuildingElementProxy") if p.Name == name]
    return get_local_placement(proxy.ObjectPlacement)[:3, 3]


def _site(model: ifcopenshell.file) -> tuple:
    (site,) = model.by_type("IfcSite")
    (conversion,) = model.by_type("IfcMapConversion")
    return (
        site.RefLatitude,
        site.RefLongitude,
        site.RefElevation,
        tuple(get_local_placement(site.ObjectPlacement)[:3, 3]),
        (conversion.Eastings, conversion.Northings, conversion.OrthogonalHeight),
    )


def test_rust_origin_options() -> None:
    transformer = CoordinateTransformer.from_source_to_output(25832, None)
    lon, lat = Transformer.from_crs(25832, 4326, always_xy=True).transform(*NULLPUNKT_25832[:2])

    assert rust_origin_options(None) == {}
    assert rust_origin_options(transformer) == {}
    options = rust_origin_options(transformer.with_origin(NULLPUNKT_25832, in_site=True))
    assert options["origin"] == NULLPUNKT_25832 and options["origin_in_site"] is True
    assert options["origin_ref_lat_lon"] == pytest.approx((lat, lon))


def _trees(tmp_path: Path, mode: str) -> ifcopenshell.file:
    path = TreesRustApp.build_ifc(
        [_tree()],
        output_path=tmp_path / f"trees_{mode}.ifc",
        source_epsg=25832,
        basepoint=NULLPUNKT_25832,
        origin_mode=mode,
    )
    return ifcopenshell.open(str(path))


def _boreholes(tmp_path: Path, mode: str) -> ifcopenshell.file:
    path = BoreholesRustApp.build_ifc(
        [_borehole()],
        output_path=tmp_path / f"boreholes_{mode}.ifc",
        source_epsg=25832,
        basepoint=NULLPUNKT_25832,
        origin_mode=mode,
    )
    return ifcopenshell.open(str(path))


def _terrain(tmp_path: Path, mode: str) -> ifcopenshell.file:
    x, y, z = TREE_25832
    mesh = TerrainMesh(vertices=[[x, y, z], [x + 10.0, y, z], [x, y + 10.0, z]], faces=[[0, 1, 2]], nullpunkt=(x, y))
    path = TerrainRustApp.build_ifc(mesh, request_params=_request(mode), output_path=tmp_path / f"dgm_{mode}.ifc")
    return ifcopenshell.open(str(path))


def _terrain_parts(tmp_path: Path, mode: str) -> ifcopenshell.file:
    x, y, z = TREE_25832
    road = TerrainMesh(vertices=[[x, y, z], [x + 10.0, y, z], [x, y + 10.0, z]], faces=[[0, 1, 2]])
    rest = TerrainMesh(vertices=[[x + 10.0, y, z], [x + 10.0, y + 10.0, z], [x, y + 10.0, z]], faces=[[0, 1, 2]])
    path = TerrainRustApp.build_parts_ifc(
        [("Fahrbahn", road), ("DGM", rest)], request_params=_request(mode), output_path=tmp_path / f"parts_{mode}.ifc"
    )
    return ifcopenshell.open(str(path))


def _city(tmp_path: Path, mode: str) -> ifcopenshell.file:
    path = CityRustApp.from_gml_files(
        [str(CITY_TILE)],
        request_params=_request(mode, vertical_epsg=7837),
        building_id_filter=CITY_BUILDING,
        mode="typed",
        output_path=tmp_path / f"city_{mode}.ifc",
    )
    return ifcopenshell.open(str(path))


@pytest.mark.parametrize("build", [_trees, _boreholes, _terrain, _terrain_parts, _city])
def test_rust_apps_write_the_model_around_the_nullpunkt(
    tmp_path: Path, build: Callable[[Path, str], ifcopenshell.file]
) -> None:
    models = {mode: build(tmp_path, mode) for mode in MODES}
    absolute = _world_points(models["absolute"], "*")

    for mode in ("map_conversion", "site"):
        model = models[mode]
        assert np.allclose(_world_points(model, "*"), absolute, atol=1e-6)
        assert np.allclose(
            _world_points(model, "Nullpunktobjekt"), _world_points(models["absolute"], "Nullpunktobjekt")
        )
        assert _local_placement_xyz(model, "Nullpunktobjekt") == pytest.approx(
            NULLPUNKT_25832 if mode == "site" else (0.0, 0.0, 0.0)
        )
    sites = {mode: _site(model) for mode, model in models.items()}
    assert sites["map_conversion"][4] == pytest.approx(NULLPUNKT_25832)
    assert sites["site"][4] == (0.0, 0.0, 0.0)
    assert sites["site"][3] == pytest.approx(NULLPUNKT_25832)
    assert sites["absolute"][:3] == (None, None, None)
    assert sites["map_conversion"][2] == sites["site"][2] == NULLPUNKT_25832[2]


@pytest.mark.parametrize("mode", MODES)
def test_trees_rust_georeferences_like_trees_generic(tmp_path: Path, mode: str) -> None:
    generic = TreesGenericApp.build_ifc(
        [_tree()],
        output_path=tmp_path / f"generic_{mode}.ifc",
        source_epsg=25832,
        basepoint=NULLPUNKT_25832,
        origin_mode=mode,
    )
    rust, generic = _site(_trees(tmp_path, mode)), _site(ifcopenshell.open(str(generic)))

    assert rust[:3] == generic[:3]
    assert rust[3] == pytest.approx(generic[3])
    assert rust[4] == pytest.approx(generic[4])


@pytest.mark.parametrize("mode", ["map_conversion", "site"])
def test_rust_apps_need_source_epsg_for_local_coordinates(tmp_path: Path, mode: str) -> None:
    with pytest.raises(ValueError, match="source_epsg"):
        TreesRustApp.build_ifc([_tree()], output_path=tmp_path / "x.ifc", basepoint=NULLPUNKT_25832, origin_mode=mode)
