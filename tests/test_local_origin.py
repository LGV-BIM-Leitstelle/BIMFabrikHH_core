"""Local coordinates: the model lies around the Nullpunktobjekt and the IfcMapConversion holds its x / y / z."""

from __future__ import annotations

from pathlib import Path
from typing import Tuple

import ifcopenshell
import numpy as np
import pytest
from ifcopenshell.util.placement import get_local_placement

from BIMFabrikHH_core.apps.boreholes.generic.app import BoreholesGenericApp
from BIMFabrikHH_core.apps.city.generic_entity.app import CityGenericEntityApp
from BIMFabrikHH_core.apps.city.generic_entity.models import BoundaryPolygon
from BIMFabrikHH_core.apps.city.processing import transform_buildings
from BIMFabrikHH_core.apps.flurstuecke.generic.app import FlurstueckeGenericApp
from BIMFabrikHH_core.apps.terrain.generic import app as terrain_generic
from BIMFabrikHH_core.apps.terrain.processing import transform_mesh
from BIMFabrikHH_core.apps.trees.generic.app import TreesGenericApp
from BIMFabrikHH_core.core.geometry import basepoint_xyz, local_transformer
from BIMFabrikHH_core.core.georeferencing import CoordinateTransformer, local_height
from BIMFabrikHH_core.core.model_creator import georeference_options
from BIMFabrikHH_core.core.model_creator.project_init import _compound_angle
from BIMFabrikHH_core.core.ogc_extractor import PolygonRings, extract_origin_mode
from BIMFabrikHH_core.data_models import TreeRecord
from BIMFabrikHH_core.data_models.boreholes import BoreholeLayer, BoreholeRecord
from BIMFabrikHH_core.data_models.flurstuecke import FlurstueckRecord
from BIMFabrikHH_core.data_models.params_basepoint import BasepointParams
from BIMFabrikHH_core.data_models.params_tree import Container, RequestParams
from BIMFabrikHH_core.data_models.pydantic_georeferencing import CoordinateOperation
from BIMFabrikHH_core.data_models.pydantic_psets_city_model import (
    Building,
    TypedCityBuilding,
    get_default_city_model_attributes,
)
from BIMFabrikHH_core.data_models.terrain_mesh import TerrainMesh

BBOX_WGS84 = (9.98, 53.54, 10.00, 53.56)
TREE_25832 = (565100.0, 5933600.0, 7.0)
NULLPUNKT_25832 = (565000.0, 5933500.0, 2.5)
GK = 10285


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


def _placement_xyz(model: ifcopenshell.file, name: str) -> Tuple[float, float, float]:
    (proxy,) = [p for p in model.by_type("IfcBuildingElementProxy") if p.Name == name]
    x, y, z = get_local_placement(proxy.ObjectPlacement)[:3, 3]
    return float(x), float(y), float(z)


def _map_conversion_xyz(model: ifcopenshell.file) -> Tuple[float, float, float]:
    (conversion,) = model.by_type("IfcMapConversion")
    return conversion.Eastings, conversion.Northings, conversion.OrthogonalHeight


# ---------------------------------------------------------------------------
# CoordinateTransformer
# ---------------------------------------------------------------------------


def test_with_origin_subtracts_the_origin_after_the_crs_transform() -> None:
    utm_to_gk = CoordinateTransformer.from_source_to_output(25832, GK)
    origin = (*utm_to_gk.transform_point(*NULLPUNKT_25832[:2])[:2], 2.5)
    local = utm_to_gk.with_origin(origin)

    expected = np.subtract(utm_to_gk.transform_point(*TREE_25832), origin)
    assert local.transform_point(*TREE_25832) == pytest.approx(expected)
    xs, ys = local.transform_xy_batch([TREE_25832[0]], [TREE_25832[1]])
    assert (xs[0], ys[0]) == pytest.approx(expected[:2])
    assert local.transform_xyz_array(np.array([TREE_25832]))[0] == pytest.approx(expected)
    assert local.transform_ring([TREE_25832[:2]])[0] == pytest.approx(expected[:2])


def test_with_origin_on_the_same_crs_is_no_identity() -> None:
    transformer = CoordinateTransformer.from_source_to_output(25832, None)
    local = transformer.with_origin(NULLPUNKT_25832)

    assert transformer.is_identity and transformer.origin is None
    assert not local.is_identity
    assert local.transform_point(*TREE_25832) == pytest.approx((100.0, 100.0, 4.5))
    assert local.with_origin(None).is_identity


def test_coordinate_operation_holds_the_origin() -> None:
    transformer = CoordinateTransformer.from_source_to_output(25832, None)
    operation = transformer.with_origin(NULLPUNKT_25832).coordinate_operation

    assert transformer.coordinate_operation is None
    assert (operation.eastings, operation.northings, operation.orthogonal_height) == NULLPUNKT_25832
    assert (operation.x_axis_abscissa, operation.x_axis_ordinate, operation.scale) == (1.0, 0.0, 1.0)


def test_georeference_options_pass_the_map_conversion() -> None:
    transformer = CoordinateTransformer.from_source_to_output(25832, None)

    assert "coordinate_operation" not in georeference_options(transformer)
    operation = georeference_options(transformer.with_origin(NULLPUNKT_25832))["coordinate_operation"]
    assert operation.eastings == NULLPUNKT_25832[0]


def test_georeference_options_keep_the_callers_coordinate_operation_only_without_origin() -> None:
    transformer = CoordinateTransformer.from_source_to_output(25832, None)
    own = CoordinateOperation(eastings=1.0, northings=2.0, orthogonal_height=3.0)

    assert georeference_options(transformer, own)["coordinate_operation"] is own
    assert georeference_options(None, own) == {"georeferenced": False, "coordinate_operation": own}
    with pytest.raises(ValueError, match="origin_mode"):
        georeference_options(transformer.with_origin(NULLPUNKT_25832), own)


def test_compound_angle_carries_rounded_microseconds() -> None:
    # dd2dms gives (9, 52, 38, 1000000) here
    assert _compound_angle(9.877499999999) == (9, 52, 39, 0)
    assert _compound_angle(-0.5) == (0, -30, 0, 0)
    assert _compound_angle(53.54) == (53, 32, 24, 0)


def test_local_height_is_map_height_zero_minus_the_origin_height() -> None:
    transformer = CoordinateTransformer.from_source_to_output(25832, None)

    assert local_height(None) == 0.0
    assert local_height(transformer) == 0.0
    assert local_height(transformer.with_origin(NULLPUNKT_25832)) == -NULLPUNKT_25832[2]


def test_transform_buildings_shifts_the_vertex_heights_by_the_origin() -> None:
    building = Building.model_construct(id="B", vertices=[TREE_25832], faces=[])
    transformer = CoordinateTransformer.from_source_to_output(25832, None).with_origin(NULLPUNKT_25832)

    (moved,) = transform_buildings([building], transformer)

    assert moved.vertices[0] == pytest.approx((100.0, 100.0, 4.5))


def test_transform_mesh_shifts_the_vertex_heights_by_the_origin() -> None:
    mesh = TerrainMesh(vertices=[list(TREE_25832)] * 3, faces=[[0, 1, 2]], nullpunkt=TREE_25832[:2])
    transformer = CoordinateTransformer.from_source_to_output(25832, None).with_origin(NULLPUNKT_25832)

    moved = transform_mesh(mesh, transformer)

    assert moved.vertices[0] == pytest.approx((100.0, 100.0, 4.5))
    assert moved.nullpunkt == pytest.approx((100.0, 100.0))


# ---------------------------------------------------------------------------
# Basepoint helpers
# ---------------------------------------------------------------------------


def test_local_transformer_takes_the_nullpunkt_of_basepoint_xyz() -> None:
    transformer = CoordinateTransformer.from_source_to_output(25832, GK)
    expected = basepoint_xyz(bbox_wgs84=BBOX_WGS84, transformer=transformer)

    local = local_transformer(transformer, "map_conversion", bbox_wgs84=BBOX_WGS84)

    assert local.origin == pytest.approx(expected)
    assert basepoint_xyz(bbox_wgs84=BBOX_WGS84, transformer=local) == pytest.approx(expected)
    assert basepoint_xyz(basepoint_origin=NULLPUNKT_25832[:2], transformer=local) == pytest.approx(
        basepoint_xyz(basepoint_origin=NULLPUNKT_25832[:2], transformer=transformer)
    )


def test_local_transformer_per_origin_mode() -> None:
    transformer = CoordinateTransformer.from_source_to_output(25832, None)

    assert local_transformer(transformer, "absolute", basepoint=NULLPUNKT_25832) is transformer
    site = local_transformer(transformer, "site", basepoint=NULLPUNKT_25832)
    assert site.origin == NULLPUNKT_25832 and site.origin_in_site
    assert site.coordinate_operation is None
    with pytest.raises(ValueError, match="origin_mode"):
        local_transformer(transformer, "local", basepoint=NULLPUNKT_25832)


def test_extract_origin_mode_from_the_slider() -> None:
    def slider(value: object) -> list:
        return [
            Container(containerId="origin_mode", components={"origin_mode": {"title": "Koordinaten", "value": value}})
        ]

    assert [extract_origin_mode(slider(value)) for value in (1, 2, 3, "2")] == [
        "absolute",
        "map_conversion",
        "site",
        "map_conversion",
    ]
    assert extract_origin_mode([]) == "absolute"
    assert extract_origin_mode(None, default="site") == "site"
    assert extract_origin_mode(slider(None), default="site") == "site"
    with pytest.raises(ValueError, match="slider"):
        extract_origin_mode(slider(4))


def test_local_transformer_needs_a_crs_and_a_nullpunkt() -> None:
    with pytest.raises(ValueError, match="source_epsg"):
        local_transformer(None, "map_conversion", basepoint=NULLPUNKT_25832)
    with pytest.raises(ValueError, match="Nullpunkt"):
        local_transformer(CoordinateTransformer.from_source_to_output(25832, None), "site")


# ---------------------------------------------------------------------------
# Trees
# ---------------------------------------------------------------------------


def _build(tmp_path: Path, name: str, **kwargs) -> ifcopenshell.file:
    return ifcopenshell.open(str(TreesGenericApp.build_ifc([_tree()], output_path=tmp_path / f"{name}.ifc", **kwargs)))


@pytest.mark.parametrize("output_epsg", [None, GK])
def test_trees_generic_map_conversion_moves_the_model_around_the_nullpunkt(tmp_path: Path, output_epsg) -> None:
    common = dict(source_epsg=25832, output_epsg=output_epsg, bbox_wgs84=BBOX_WGS84)
    world = _build(tmp_path, "world", **common)
    local = _build(tmp_path, "local", origin_mode="map_conversion", **common)

    nullpunkt = _placement_xyz(world, "Nullpunktobjekt")
    assert _map_conversion_xyz(world) == (0.0, 0.0, 0.0)
    assert _map_conversion_xyz(local) == pytest.approx(nullpunkt)
    assert _placement_xyz(local, "Nullpunktobjekt") == pytest.approx((0.0, 0.0, 0.0))
    assert np.add(_placement_xyz(local, "Baum_A"), nullpunkt) == pytest.approx(_placement_xyz(world, "Baum_A"))
    assert get_local_placement(local.by_type("IfcSite")[0].ObjectPlacement)[:3, 3] == pytest.approx((0, 0, 0))


def test_trees_generic_reference_point_of_the_site_is_the_nullpunkt_only_in_local_modes(tmp_path: Path) -> None:
    common = dict(source_epsg=25832, bbox_wgs84=BBOX_WGS84)
    sites = {
        mode: _build(tmp_path, mode, origin_mode=mode, **common).by_type("IfcSite")[0]
        for mode in ("absolute", "map_conversion", "site")
    }

    assert sites["absolute"].RefLatitude is None and sites["absolute"].RefElevation is None
    # BBOX_WGS84 lower-left 9.98 / 53.54 at height 0
    assert sites["map_conversion"].RefLatitude == (53, 32, 24, 0)
    assert sites["map_conversion"].RefLongitude == (9, 58, 48, 0)
    assert sites["map_conversion"].RefElevation == 0.0
    assert sites["site"].RefLatitude == sites["map_conversion"].RefLatitude
    assert sites["site"].RefLongitude == sites["map_conversion"].RefLongitude


@pytest.mark.parametrize("output_epsg", [None, GK])
def test_trees_generic_site_puts_the_nullpunkt_into_the_site_placement(tmp_path: Path, output_epsg) -> None:
    common = dict(source_epsg=25832, output_epsg=output_epsg, bbox_wgs84=BBOX_WGS84)
    world = _build(tmp_path, "world", **common)
    site_model = _build(tmp_path, "site", origin_mode="site", **common)

    nullpunkt = _placement_xyz(world, "Nullpunktobjekt")
    (site,) = site_model.by_type("IfcSite")
    assert _map_conversion_xyz(site_model) == (0.0, 0.0, 0.0)
    assert get_local_placement(site.ObjectPlacement)[:3, 3] == pytest.approx(nullpunkt)
    assert _placement_xyz(site_model, "Nullpunktobjekt") == pytest.approx(nullpunkt)
    assert _placement_xyz(site_model, "Baum_A") == pytest.approx(_placement_xyz(world, "Baum_A"))
    (tree,) = [p for p in site_model.by_type("IfcBuildingElementProxy") if p.Name == "Baum_A"]
    assert tree.ObjectPlacement.PlacementRelTo == site.ObjectPlacement


def test_trees_generic_local_origin_shifts_z_by_the_entered_height(tmp_path: Path) -> None:
    common = dict(source_epsg=25832, basepoint=NULLPUNKT_25832)
    local = _build(tmp_path, "local", origin_mode="map_conversion", **common)
    site_model = _build(tmp_path, "site", origin_mode="site", **common)

    assert _map_conversion_xyz(local) == pytest.approx(NULLPUNKT_25832)
    assert _placement_xyz(local, "Nullpunktobjekt") == pytest.approx((0.0, 0.0, 0.0))
    assert _placement_xyz(local, "Baum_A") == pytest.approx((100.0, 100.0, 4.5))
    assert local.by_type("IfcSite")[0].RefElevation == NULLPUNKT_25832[2]
    assert site_model.by_type("IfcSite")[0].RefElevation == NULLPUNKT_25832[2]
    assert _placement_xyz(site_model, "Baum_A") == pytest.approx(TREE_25832)


def test_trees_generic_local_origin_needs_source_epsg(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="source_epsg"):
        _build(tmp_path, "trees", basepoint=NULLPUNKT_25832, origin_mode="site")


# ---------------------------------------------------------------------------
# Apps with RequestParams (products in the building or the site)
# ---------------------------------------------------------------------------


def _request(mode: str) -> RequestParams:
    return RequestParams(source_epsg=25832, basepoint=BasepointParams(x=565000.0, y=5933500.0, z=2.5), origin_mode=mode)


def _flurstuecke(tmp_path: Path, mode: str) -> ifcopenshell.file:
    x, y = TREE_25832[:2]
    exterior = [(x, y), (x + 20.0, y), (x + 20.0, y + 20.0), (x, y + 20.0), (x, y)]
    record = FlurstueckRecord(feature_id=1, polygons=[PolygonRings(exterior=exterior, holes=[])], idflurst="DEHHALKA1")
    path = FlurstueckeGenericApp.build_ifc(
        [record], request_params=_request(mode), output_path=tmp_path / f"{mode}.ifc"
    )
    return ifcopenshell.open(str(path))


def test_flurstuecke_extrude_from_map_height_zero_in_local_modes(tmp_path: Path) -> None:
    heights = {
        mode: _flurstuecke(tmp_path, mode).by_type("IfcExtrudedAreaSolid")[0].Position.Location.Coordinates[2]
        for mode in ("absolute", "map_conversion", "site")
    }

    assert heights == {"absolute": 0.0, "map_conversion": -2.5, "site": -2.5}


def test_flurstuecke_site_hangs_the_building_on_the_site(tmp_path: Path) -> None:
    model = _flurstuecke(tmp_path, "site")
    (site,) = model.by_type("IfcSite")
    (building,) = model.by_type("IfcBuilding")
    (parcel,) = [p for p in model.by_type("IfcBuildingElementProxy") if p.Name != "Nullpunktobjekt"]

    assert get_local_placement(site.ObjectPlacement)[:3, 3] == pytest.approx(NULLPUNKT_25832)
    assert building.ObjectPlacement.PlacementRelTo == site.ObjectPlacement
    assert parcel.ObjectPlacement.PlacementRelTo == building.ObjectPlacement
    assert _placement_xyz(model, "Nullpunktobjekt") == pytest.approx(NULLPUNKT_25832)


def test_boreholes_heights_lose_the_origin_height_in_local_modes(tmp_path: Path) -> None:
    layer = BoreholeLayer(
        layer_id="BDHH_TEST1_0",
        from_depth=0.0,
        to_depth=2.3,
        upper_height=14.3,
        lower_height=12.0,
        thickness=2.3,
        hauptgemengteil="mS",
    )
    record = BoreholeRecord(
        borehole_id="BDHH_TEST1",
        archive_id="",
        easting=TREE_25832[0],
        northing=TREE_25832[1],
        ansatzhoehe_nn=14.3,
        groundwater=None,
        layers=[layer],
    )

    def cylinder_xyz(mode: str) -> Tuple[float, float, float]:
        path = BoreholesGenericApp.build_ifc(
            [record], request_params=_request(mode), output_path=tmp_path / f"{mode}.ifc"
        )
        model = ifcopenshell.open(str(path))
        (cylinder,) = [p for p in model.by_type("IfcBuildingElementProxy") if p.Name != "Nullpunktobjekt"]
        return cylinder.Representation.Representations[0].Items[0].Position.Location.Coordinates

    assert cylinder_xyz("absolute") == pytest.approx((*TREE_25832[:2], 12.0))
    assert cylinder_xyz("map_conversion") == pytest.approx((100.0, 100.0, 9.5))
    assert cylinder_xyz("site") == pytest.approx((100.0, 100.0, 9.5))


def _terrain(tmp_path: Path, mode: str, monkeypatch) -> ifcopenshell.file:
    x, y, z = TREE_25832
    mesh = TerrainMesh(vertices=[[x, y, z], [x + 10.0, y, z], [x, y + 10.0, z]], faces=[[0, 1, 2]], nullpunkt=(x, y))
    monkeypatch.setattr(terrain_generic, "extract_mesh_adaptive", lambda *args, **kwargs: mesh)
    path = terrain_generic.TerrainGenericApp.from_geotiffs(
        [], request_params=_request(mode), output_path=tmp_path / f"{mode}.ifc", export_landxml=True
    )
    return ifcopenshell.open(str(path))


def _terrain_first_vertex(model: ifcopenshell.file) -> Tuple[float, float, float]:
    (dgm,) = [p for p in model.by_type("IfcBuildingElementProxy") if p.Name != "Nullpunktobjekt"]
    (face_set,) = [i for i in dgm.Representation.Representations[0].Items if i.is_a("IfcTriangulatedFaceSet")]
    return face_set.Coordinates.CoordList[0]


@pytest.mark.parametrize("mode", ["map_conversion", "site"])
def test_terrain_generic_writes_the_mesh_around_the_nullpunkt(tmp_path: Path, monkeypatch, mode: str) -> None:
    model = _terrain(tmp_path, mode, monkeypatch)
    (site,) = model.by_type("IfcSite")
    (dgm,) = [p for p in model.by_type("IfcBuildingElementProxy") if p.Name != "Nullpunktobjekt"]

    assert _terrain_first_vertex(model) == pytest.approx((100.0, 100.0, 4.5))
    assert site.RefElevation == NULLPUNKT_25832[2]
    if mode == "map_conversion":
        assert _map_conversion_xyz(model) == pytest.approx(NULLPUNKT_25832)
        assert _placement_xyz(model, "Nullpunktobjekt") == pytest.approx((0.0, 0.0, 0.0))
    else:
        assert _map_conversion_xyz(model) == (0.0, 0.0, 0.0)
        assert get_local_placement(site.ObjectPlacement)[:3, 3] == pytest.approx(NULLPUNKT_25832)
        assert dgm.ObjectPlacement.PlacementRelTo == site.ObjectPlacement
        assert _placement_xyz(model, "Nullpunktobjekt") == pytest.approx(NULLPUNKT_25832)


def _entity(tmp_path: Path, mode: str) -> ifcopenshell.file:
    x, y, z = TREE_25832
    wall = BoundaryPolygon(
        ring=[(x, y, z), (x + 10.0, y, z), (x + 10.0, y, z + 3.0), (x, y, z + 3.0)],
        interior_rings=[[(x + 4.0, y, z + 1.0), (x + 6.0, y, z + 1.0), (x + 6.0, y, z + 2.0)]],
        surface_type="WallSurface",
    )
    building = TypedCityBuilding(id="B1", lod="2", attributes=get_default_city_model_attributes(), boundaries=[wall])
    path = CityGenericEntityApp.build_ifc(
        [building], request_params=_request(mode), output_path=tmp_path / f"entity_{mode}.ifc"
    )
    return ifcopenshell.open(str(path))


def _entity_points(model: ifcopenshell.file) -> np.ndarray:
    (wall,) = model.by_type("IfcWall")
    (point_list,) = {
        i.Coordinates for i in wall.Representation.Representations[0].Items if i.is_a("IfcPolygonalFaceSet")
    }
    return np.array(point_list.CoordList)


@pytest.mark.parametrize("mode", ["map_conversion", "site"])
def test_city_generic_entity_writes_the_rings_around_the_nullpunkt(tmp_path: Path, mode: str) -> None:
    model = _entity(tmp_path, mode)
    (site,) = model.by_type("IfcSite")
    (wall,) = model.by_type("IfcWall")
    building = next(b for b in model.by_type("IfcBuilding") if b.Name == "B1")

    assert _entity_points(model) == pytest.approx(_entity_points(_entity(tmp_path, "absolute")) - NULLPUNKT_25832)
    assert _entity_points(model)[0] == pytest.approx((100.0, 100.0, 4.5))
    assert site.RefElevation == NULLPUNKT_25832[2]
    if mode == "map_conversion":
        assert _map_conversion_xyz(model) == pytest.approx(NULLPUNKT_25832)
    else:
        assert get_local_placement(site.ObjectPlacement)[:3, 3] == pytest.approx(NULLPUNKT_25832)
        assert building.ObjectPlacement.PlacementRelTo == site.ObjectPlacement
        assert wall.ObjectPlacement.PlacementRelTo == building.ObjectPlacement


@pytest.mark.parametrize("mode", ["absolute", "map_conversion", "site"])
def test_terrain_generic_landxml_stays_in_map_coordinates(tmp_path: Path, monkeypatch, mode: str) -> None:
    _terrain(tmp_path, mode, monkeypatch)
    x, y, z = TREE_25832

    assert f'<P id="1">{y:.4f} {x:.4f} {z:.4f}</P>' in (tmp_path / f"{mode}.xml").read_text(encoding="utf-8")
