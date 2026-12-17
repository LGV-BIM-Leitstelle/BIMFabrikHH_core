"""Tests for the refactored terrain app and its processing helpers.

Covers the pure pieces that don't require a full IFC environment:
:class:`TerrainMesh` semantics, the Pydantic DGM pset defaults, the
Delaunay mesh generator, and the record-builder guard for empty input.
"""

from pathlib import Path
from xml.etree import ElementTree as ET

import ifcopenshell
import numpy as np
import pytest

from BIMFabrikHH_core.apps.terrain import (
    GuideRing,
    Pset_Objektinformation_DGM,
    TerrainBasicApp,
    TerrainMesh,
    collect_guide_rings,
    cut_water_from_parts,
    filter_bruchkante_segments,
    generate_constrained_mesh,
    generate_delaunay_mesh,
    merge_parcel_meshes,
    split_mesh_by_nutzart,
    terrain_mesh_to_landxml,
)
from BIMFabrikHH_core.apps.terrain.processing import (
    _fill_missing_ring_z_cyclic,
    _umring_segments,
    build_water_polygon_meshes,
    drop_points_inside_rings,
    drop_sliver_faces,
    flatten_planar_water_z,
    smooth_flowing_water_z,
    snap_vertices_to_planar_water_z,
)
from BIMFabrikHH_core.data_models import RequestParams
from BIMFabrikHH_core.data_models.nutzung import (
    ALKIS_NUTZUNG_WEITERE_GEOJSON,
    DEFAULT_NUTZARTEN,
    PARCELS_LABEL,
    WEITERE_NUTZARTEN,
    NutzungRecord,
    pset_for_parcel_group,
    write_nutzung_geojson,
)
from BIMFabrikHH_core.data_models.params_bbox import BoundingBoxParams

# ---------------------------------------------------------------------------
# TerrainMesh
# ---------------------------------------------------------------------------


def test_terrain_mesh_defaults_are_empty() -> None:
    mesh = TerrainMesh()
    assert mesh.vertices == []
    assert mesh.faces == []
    assert mesh.nullpunkt is None
    assert mesh.is_empty() is True


def test_terrain_mesh_is_not_empty_when_geometry_is_set() -> None:
    mesh = TerrainMesh(
        vertices=[[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        faces=[[0, 1, 2]],
        nullpunkt=(0.0, 0.0),
    )
    assert mesh.is_empty() is False
    assert mesh.nullpunkt == (0.0, 0.0)


def test_terrain_mesh_is_empty_when_only_vertices_exist() -> None:
    mesh = TerrainMesh(vertices=[[0.0, 0.0, 0.0]], faces=[])
    assert mesh.is_empty() is True


# ---------------------------------------------------------------------------
# Pset_Objektinformation_DGM
# ---------------------------------------------------------------------------


def test_pset_objektinformation_dgm_defaults_match_template() -> None:
    """Defaults must mirror the BIM.HH DGM property-set template."""
    data = Pset_Objektinformation_DGM().model_dump(by_alias=True)
    assert data["_ArtDGM"] == "Netz"
    assert data["_AufnahmedatumHinweis"] == "undefiniert"
    assert data["_AufnahmedatumVermessung"] == "undefiniert"
    assert data["_Bauphase"] == "Vorarbeiten"
    assert data["_Bemerkung"] == "undefiniert"
    assert data["_DatenHerkunft"] == "SDP"
    assert data["_IDEbene1"] == "Gelaende"
    assert data["_IDEbene2"] == "Erdoberflaeche"
    assert data["_IDEbene3"] == "Erdoberflaeche"
    assert data["_LoG"] == 300
    assert data["_LoI"] == 100


def test_pset_objektinformation_dgm_accepts_alias_inputs() -> None:
    pset = Pset_Objektinformation_DGM(
        _ArtDGM="TIN",
        _AufnahmedatumVermessung="2025-09-08",
        _LoG=200,
    )
    data = pset.model_dump(by_alias=True)
    assert data["_ArtDGM"] == "TIN"
    assert data["_AufnahmedatumVermessung"] == "2025-09-08"
    assert data["_LoG"] == 200


def test_pset_objektinformation_dgm_pset_name() -> None:
    assert Pset_Objektinformation_DGM.pset_name == "Pset_Objektinformation"


# ---------------------------------------------------------------------------
# generate_delaunay_mesh
# ---------------------------------------------------------------------------


def test_generate_delaunay_mesh_returns_expected_shapes() -> None:
    """A flat 4-corner square must produce 2 triangles over 4 vertices."""
    x = np.array([0.0, 1.0, 1.0, 0.0])
    y = np.array([0.0, 0.0, 1.0, 1.0])
    z = np.array([0.0, 0.0, 0.0, 0.0])

    vertices, faces = generate_delaunay_mesh(x, y, z)

    assert len(vertices) == 4
    assert len(faces) == 2
    for face in faces:
        assert len(face) == 3
        for idx in face:
            assert 0 <= idx < len(vertices)


def test_filter_bruchkante_segments_dedupes_and_drops_crop_frame() -> None:
    """Undirected dups and umring-rectangle edges are not sent to Triangle."""
    points = [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [5.0, 5.0]]
    bbox = (0.0, 0.0, 10.0, 10.0)
    segments = [
        [0, 1],
        [1, 0],
        [0, 1],
        [3, 1],
        [1, 2],
    ]
    kept, n_duplicate, n_frame = filter_bruchkante_segments(points, segments, bbox_utm=bbox, eps=1e-3)
    assert n_duplicate == 2
    assert n_frame == 2
    assert kept == [[1, 3]]


def test_fill_mesh_holes_adds_missing_triangle() -> None:
    """Unconstrained Delaunay fills vertices the CDT left unused."""
    from BIMFabrikHH_core.apps.terrain.processing import _fill_mesh_holes

    vertices = [
        [0.0, 0.0, 1.0],
        [1.0, 0.0, 1.0],
        [0.5, 0.8, 1.0],
        [4.0, 4.0, 1.0],
    ]
    faces = [[0, 1, 2]]
    out_v, out_f = _fill_mesh_holes(vertices, faces)
    assert out_v == vertices
    assert len(out_f) > 1
    used = {i for face in out_f for i in face}
    assert used == {0, 1, 2, 3}
    assert any(tuple(sorted(face)) == (0, 1, 2) for face in out_f)


def test_generate_constrained_mesh_uses_pslg_not_conforming(monkeypatch: pytest.MonkeyPatch) -> None:
    """Typ 2 must call Triangle with ``p`` (PSLG), not conforming ``pc``."""
    flags: list[str] = []

    def fake_triangulate(data, opts):
        flags.append(opts)
        verts = np.asarray(data["vertices"], dtype=float)
        return {"vertices": verts, "triangles": np.array([[0, 1, 2]], dtype=int)}

    import sys
    import types

    fake_mod = types.ModuleType("triangle")
    fake_mod.triangulate = fake_triangulate
    monkeypatch.setitem(sys.modules, "triangle", fake_mod)

    x = np.array([0.0, 1.0, 0.0, 0.5])
    y = np.array([0.0, 0.0, 1.0, 0.5])
    z = np.array([1.0, 1.0, 1.0, 1.0])
    ring_xy = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]])
    ring_z = np.array([1.0, 1.0, 1.0])
    vertices, faces = generate_constrained_mesh(x, y, z, [ring_xy], [ring_z])
    assert flags == ["p"]
    assert vertices
    assert faces


def test_umring_segments_one_line_per_side() -> None:
    """Corners, DGM boundary points and ring clip points form one line per side."""
    points = [
        [0.0, 0.0],
        [10.0, 0.0],
        [10.0, 10.0],
        [0.0, 10.0],
        [4.0, 0.0],
        [7.0, 0.0],
        [0.0, 5.0],
        [5.0, 5.0],
    ]
    segments = _umring_segments(points, (0.0, 0.0, 10.0, 10.0), 1e-3)
    assert segments == [[0, 6], [6, 3], [1, 2], [0, 4], [4, 5], [5, 1], [3, 2]]


def test_generate_constrained_mesh_closes_clipped_ring(monkeypatch: pytest.MonkeyPatch) -> None:
    """A clipped ring with a missing Z is closed by the filled Z and the umring line."""
    sent: list[np.ndarray] = []

    def fake_triangulate(data, opts):
        sent.append(np.asarray(data["segments"]))
        verts = np.asarray(data["vertices"], dtype=float)
        return {"vertices": verts, "triangles": np.array([[0, 1, 2]], dtype=int)}

    import sys
    import types

    fake_mod = types.ModuleType("triangle")
    fake_mod.triangulate = fake_triangulate
    monkeypatch.setitem(sys.modules, "triangle", fake_mod)

    x = np.array([0.0, 10.0, 10.0, 0.0])
    y = np.array([0.0, 0.0, 10.0, 10.0])
    z = np.ones(4)
    ring_xy = np.array([[0.0, 0.0], [4.0, 0.0], [4.0, 4.0], [0.0, 4.0]])
    ring_z = np.array([1.0, 1.0, np.nan, 1.0])
    vertices, faces = generate_constrained_mesh(x, y, z, [ring_xy], [ring_z], bbox_utm=(0.0, 0.0, 10.0, 10.0))
    assert faces == [[0, 1, 2]], "with bbox_utm the Delaunay refill must not run"

    xy = [tuple(v[:2]) for v in vertices]
    got = {frozenset((xy[a], xy[b])) for a, b in sent[0]}
    expected = {
        frozenset(pair)
        for pair in [
            ((4.0, 0.0), (4.0, 4.0)),
            ((4.0, 4.0), (0.0, 4.0)),
            ((0.0, 0.0), (4.0, 0.0)),
            ((4.0, 0.0), (10.0, 0.0)),
            ((10.0, 0.0), (10.0, 10.0)),
            ((0.0, 10.0), (10.0, 10.0)),
            ((0.0, 0.0), (0.0, 4.0)),
            ((0.0, 4.0), (0.0, 10.0)),
        ]
    }
    assert got == expected


UMRING_HANG_BBOX = BoundingBoxParams(
    min_x=9.978365813444057, min_y=53.568518537093276, max_x=9.988874079070033, max_y=53.57282014235683
)


def _umring_hang_hole_vertices() -> int:
    """Build the DGM for ``UMRING_HANG_BBOX`` and count border vertices off the umring."""
    import json

    from BIMFabrikHH_core.apps.terrain import processing
    from BIMFabrikHH_core.core.georeferencing.crs_transform import bbox_request_params_to_epsg25832
    from BIMFabrikHH_core.data_models.nutzung import GUIDE_NUTZARTEN, records_from_geojson_feature_collection

    data_dir = Path(__file__).parent / "data"
    nutzung = json.loads((data_dir / "alkis_nutzung_umring_hang.geojson").read_text(encoding="utf-8"))
    records = records_from_geojson_feature_collection(nutzung, nutzarten=GUIDE_NUTZARTEN)
    bbox_utm = bbox_request_params_to_epsg25832(RequestParams(bbox=UMRING_HANG_BBOX, containers=[]))
    mesh = processing.extract_mesh_adaptive(
        [data_dir / "dgm1_umring_hang.tif"],
        bbox_utm=bbox_utm,
        guide_records=records,
        water_meshes={},
    )
    if not mesh.faces:
        return -1

    edge_count: dict[tuple[int, int], int] = {}
    for face in mesh.faces:
        for i in range(3):
            a, b = face[i], face[(i + 1) % 3]
            key = (min(a, b), max(a, b))
            edge_count[key] = edge_count.get(key, 0) + 1
    border = {i for edge, n in edge_count.items() if n == 1 for i in edge}
    xy = np.asarray(mesh.vertices)[sorted(border), :2]
    min_x, min_y, max_x, max_y = bbox_utm
    on_umring = (
        np.isclose(xy[:, 0], min_x, atol=1e-2)
        | np.isclose(xy[:, 0], max_x, atol=1e-2)
        | np.isclose(xy[:, 1], min_y, atol=1e-2)
        | np.isclose(xy[:, 1], max_y, atol=1e-2)
    )
    return int((~on_umring).sum())


def test_dgm_umring_hang_box_finishes_without_holes() -> None:
    """Dense streets cut by the umring once made Triangle hang; the DGM must finish closed.

    ``tests/data`` holds a DGM1 excerpt (bbox + 105 m) and the ALKIS Nutzung of this
    bbox. Triangle holds the GIL, so the time limit needs a separate process.
    """
    pytest.importorskip("triangle")
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root / "src"), os.environ.get("PYTHONPATH", "")])}
    code = "from tests.test_app_terrain import _umring_hang_hole_vertices; print(_umring_hang_hole_vertices())"
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True, timeout=60
        )
    except subprocess.TimeoutExpired:
        pytest.fail("constrained triangulation did not finish within 60 s")
    assert proc.returncode == 0, proc.stderr[-2000:]
    holes = int(proc.stdout.strip().splitlines()[-1])
    assert holes == 0, f"{holes} hole vertices inside the umring"


@pytest.mark.parametrize(
    "width_x, width_y",
    [(1.0, 300.0), (300.0, 1.0), (5.0, 300.0), (300.0, 5.0)],
    ids=["1m_north_south", "1m_east_west", "5m_north_south", "5m_east_west"],
)
def test_dgm_narrow_umring_strip_covers_whole_strip(width_x: float, width_y: float) -> None:
    """A narrow umring cuts almost every ALKIS ring; the DGM must still fill the strip.

    Before the umring was closed, Triangle ate the open rings from outside and the
    guided DGM came back empty (``no non-empty parts``).
    """
    pytest.importorskip("triangle")
    import json

    from BIMFabrikHH_core.apps.terrain import processing
    from BIMFabrikHH_core.core.georeferencing.crs_transform import bbox_request_params_to_epsg25832
    from BIMFabrikHH_core.data_models.nutzung import GUIDE_NUTZARTEN, records_from_geojson_feature_collection

    data_dir = Path(__file__).parent / "data"
    nutzung = json.loads((data_dir / "alkis_nutzung_umring_hang.geojson").read_text(encoding="utf-8"))
    records = records_from_geojson_feature_collection(nutzung, nutzarten=GUIDE_NUTZARTEN)
    min_x, min_y, max_x, max_y = bbox_request_params_to_epsg25832(RequestParams(bbox=UMRING_HANG_BBOX, containers=[]))
    cx, cy = (min_x + max_x) / 2, (min_y + max_y) / 2
    bbox_utm = (cx - width_x / 2, cy - width_y / 2, cx + width_x / 2, cy + width_y / 2)

    mesh = processing.extract_mesh_adaptive(
        [data_dir / "dgm1_umring_hang.tif"], bbox_utm=bbox_utm, guide_records=records, water_meshes={}
    )
    assert mesh.faces, "guided DGM is empty"
    xy = np.asarray(mesh.vertices)[:, :2]
    tri = xy[np.asarray(mesh.faces)]
    area = 0.5 * np.abs(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])).sum()
    assert area == pytest.approx(width_x * width_y, rel=1e-3)
    parts = processing.build_landuse_parts(mesh, records, bbox_utm=bbox_utm, water_meshes={})
    assert parts, "no land-use parts"


def test_drop_sliver_faces_removes_collinear_frame_triangle() -> None:
    vertices = [[0.0, 0.0, 1.0], [1.0, 0.0, 1.0], [2.0, 0.0, 1.0], [1.0, 1.0, 1.0]]
    faces = [[0, 1, 2], [0, 1, 3]]
    verts, tris = drop_sliver_faces(vertices, faces)
    assert len(tris) == 1
    assert all(len(face) == 3 for face in tris)
    assert len(verts) == 3


def test_drop_sliver_faces_keeps_small_valid_triangle() -> None:
    """A 5 cm x 2 cm triangle between close ALKIS outlines is a real face, not a sliver."""
    vertices = [[0.0, 0.0, 1.0], [0.05, 0.0, 1.0], [0.0, 0.02, 1.0]]
    faces = [[0, 1, 2]]
    verts, tris = drop_sliver_faces(vertices, faces)
    assert tris == faces
    assert verts == vertices


def test_drop_sliver_faces_welds_duplicate_vertex_without_hole() -> None:
    """A zero-area face from a duplicate vertex collapses; its neighbours share the edge."""
    vertices = [
        [0.0, 0.0, 1.0],
        [1.0, 0.0, 1.0],
        [1.0, 1.0, 1.0],
        [2.0, 0.0, 1.0],
        [1.0, 1e-8, 1.0],
    ]
    faces = [[0, 1, 2], [1, 4, 2], [4, 3, 2]]
    verts, tris = drop_sliver_faces(vertices, faces)
    assert len(verts) == 4
    assert len(tris) == 2
    edges = [tuple(sorted((tri[i], tri[(i + 1) % 3]))) for tri in tris for i in range(3)]
    shared = [edge for edge in set(edges) if edges.count(edge) == 2]
    assert len(shared) == 1


def test_collect_guide_rings_clips_to_bbox() -> None:
    """Street outlines that leave the crop must be clipped so the TIN stays rectangular."""
    rec = NutzungRecord(
        feature_id=1,
        rings=[[(-10.0, -10.0), (20.0, -10.0), (20.0, 20.0), (-10.0, 20.0)]],
        nutzart="Strassenverkehr",
    )
    bbox = (0.0, 0.0, 10.0, 10.0)
    rings = collect_guide_rings([rec], spacing=100.0, bbox_utm=bbox)
    assert len(rings) == 1
    xs, ys = rings[0].xy[:, 0], rings[0].xy[:, 1]
    assert rings[0].nutzart == "Strassenverkehr"
    assert xs.min() >= 0.0 - 1e-9
    assert ys.min() >= 0.0 - 1e-9
    assert xs.max() <= 10.0 + 1e-9
    assert ys.max() <= 10.0 + 1e-9


def test_collect_guide_rings_drops_rings_outside_bbox() -> None:
    rec = NutzungRecord(
        feature_id=2,
        rings=[[(100.0, 100.0), (110.0, 100.0), (110.0, 110.0)]],
    )
    assert collect_guide_rings([rec], spacing=100.0, bbox_utm=(0.0, 0.0, 10.0, 10.0)) == []


def test_split_mesh_by_nutzart_keeps_unknown_types() -> None:
    mesh = TerrainMesh(
        vertices=[
            [0.0, 0.0, 0.0],
            [2.0, 0.0, 0.0],
            [1.0, 2.0, 0.0],
            [10.0, 10.0, 0.0],
            [12.0, 10.0, 0.0],
            [11.0, 12.0, 0.0],
        ],
        faces=[[0, 1, 2], [3, 4, 5]],
    )
    park = GuideRing(
        xy=np.array([[-0.1, -0.1], [2.1, -0.1], [2.1, 2.1], [-0.1, 2.1]]),
        nutzart="Sport Freizeit Und Erholungsflaeche",
        label="Sport Freizeit Und Erholungsflaeche",
    )
    parts = split_mesh_by_nutzart(mesh, [park])
    assert "Sport Freizeit Und Erholungsflaeche" in parts
    assert len(parts["Sport Freizeit Und Erholungsflaeche"].faces) == 1


def test_split_mesh_by_nutzart_groups_one_type() -> None:
    """Two street triangles become one Strassenverkehr mesh; the rest stays DGM."""
    mesh = TerrainMesh(
        vertices=[
            [0.0, 0.0, 0.0],
            [2.0, 0.0, 0.0],
            [2.0, 2.0, 0.0],
            [0.0, 2.0, 0.0],
            [10.0, 10.0, 0.0],
            [12.0, 10.0, 0.0],
            [10.0, 12.0, 0.0],
        ],
        faces=[[0, 1, 2], [0, 2, 3], [4, 5, 6]],
    )
    street = GuideRing(
        xy=np.array([[-0.1, -0.1], [2.1, -0.1], [2.1, 2.1], [-0.1, 2.1]]),
        nutzart="Strassenverkehr",
    )
    parts = split_mesh_by_nutzart(mesh, [street])
    assert set(parts) == {"DGM", "Strassenverkehr"}
    assert len(parts["Strassenverkehr"].faces) == 2
    assert len(parts["DGM"].faces) == 1


def test_split_mesh_does_not_bridge_separate_same_type_rings() -> None:
    """A CDT face that jumps the gap between two Wohnbau rings stays on DGM."""
    mesh = TerrainMesh(
        vertices=[
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [3.0, 0.0, 0.0],
            [4.0, 0.0, 0.0],
            [3.0, 1.0, 0.0],
        ],
        faces=[
            [0, 1, 2],  # inside left ring
            [3, 4, 5],  # inside right ring
            [1, 3, 2],  # bridge: verts on both rings, centroid in the gap / left
        ],
    )
    left = GuideRing(
        xy=np.array([[-0.1, -0.1], [1.1, -0.1], [1.1, 1.1], [-0.1, 1.1]]),
        nutzart="Wohnbauflaeche",
        label="Wohnbauflaeche",
    )
    right = GuideRing(
        xy=np.array([[2.9, -0.1], [4.1, -0.1], [4.1, 1.1], [2.9, 1.1]]),
        nutzart="Wohnbauflaeche",
        label="Wohnbauflaeche",
    )
    parts = split_mesh_by_nutzart(mesh, [left, right])
    assert len(parts["Wohnbauflaeche"].faces) == 2
    assert len(parts["DGM"].faces) == 1


def test_cut_water_from_parts_holes_the_flaeche_underneath() -> None:
    """A Wohnbau triangle whose centroid sits in a water ring is removed."""
    mesh = TerrainMesh(
        vertices=[
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [10.0, 10.0, 0.0],
            [12.0, 10.0, 0.0],
            [10.0, 12.0, 0.0],
        ],
        faces=[[0, 1, 2], [3, 4, 5]],
    )
    water = GuideRing(
        xy=np.array([[-0.2, -0.2], [1.2, -0.2], [1.2, 1.2], [-0.2, 1.2]]),
        nutzart="Fliessgewaesser",
        label="Fliessgewaesser",
    )
    water_mesh = TerrainMesh(
        vertices=[[0.0, 0.0, 1.0], [1.0, 0.0, 1.0], [0.0, 1.0, 1.0]],
        faces=[[0, 1, 2]],
    )
    parts = cut_water_from_parts(
        {"Wohnbauflaeche": mesh, "Fliessgewaesser": water_mesh},
        [water],
    )
    assert "Wohnbauflaeche" in parts
    assert len(parts["Wohnbauflaeche"].faces) == 1
    assert parts["Fliessgewaesser"].faces == [[0, 1, 2]]


def test_merge_parcel_meshes_folds_siedlung_and_unland_only() -> None:
    """Leftover DGM stays out so gap triangles cannot stitch getrennte Flächen."""
    tri = TerrainMesh(
        vertices=[[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        faces=[[0, 1, 2]],
    )
    parts = merge_parcel_meshes(
        {
            "DGM": tri,
            "Wohnbauflaeche": tri,
            "Unland Vegetationslose Flaeche": tri,
            "Strassenverkehr": tri,
            "Sport Freizeit Und Erholungsflaeche": tri,
            "Fliessgewaesser": tri,
        }
    )
    assert set(parts) == {
        PARCELS_LABEL,
        "DGM",
        "Strassenverkehr",
        "Sport Freizeit Und Erholungsflaeche",
        "Fliessgewaesser",
    }
    assert len(parts[PARCELS_LABEL].faces) == 2
    assert len(parts["DGM"].faces) == 1
    assert "Wohnbauflaeche" not in parts


def test_pset_for_parcel_group_summarizes_siedlung_records() -> None:
    records = [
        NutzungRecord(
            feature_id=1,
            rings=[[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)]],
            nutzart="Wohnbauflaeche",
            oid="a",
        ),
        NutzungRecord(
            feature_id=2,
            rings=[[(2.0, 2.0), (3.0, 2.0), (3.0, 3.0)]],
            nutzart="Unland Vegetationslose Flaeche",
            oid="b",
        ),
        NutzungRecord(
            feature_id=3,
            rings=[[(4.0, 4.0), (5.0, 4.0), (5.0, 5.0)]],
            nutzart="Weg",
            oid="c",
        ),
    ]
    pset = pset_for_parcel_group(records)
    data = pset.model_dump(by_alias=True)
    assert data["_IDEbene1"] == "Siedlung"
    assert data["_IDEbene2"] == PARCELS_LABEL
    assert "Wohnbauflaeche" in data["_Nutzart"]
    assert "Unland Vegetationslose Flaeche" in data["_Nutzart"]
    assert "Weg" not in data["_Nutzart"]
    assert data["_Oid"] == "a; b"
    assert data.get("_Aktualit") is None


def test_drop_points_inside_water_rings() -> None:
    ring = GuideRing(
        xy=np.array([[0.0, 0.0], [2.0, 0.0], [2.0, 2.0], [0.0, 2.0]]),
        nutzart="Fliessgewaesser",
    )
    x = np.array([1.0, 3.0])
    y = np.array([1.0, 3.0])
    z = np.array([5.0, 6.0])
    xo, yo, zo = drop_points_inside_rings(x, y, z, [ring])
    assert list(xo) == [3.0]
    assert list(zo) == [6.0]


def test_write_nutzung_geojson_filters_weitere(tmp_path: Path) -> None:
    data = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"nutzart": "Strassenverkehr"},
                "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
            },
            {
                "type": "Feature",
                "properties": {"nutzart": "Wohnbauflaeche"},
                "geometry": {"type": "Polygon", "coordinates": [[[2, 2], [3, 2], [3, 3], [2, 2]]]},
            },
        ],
    }
    dest = tmp_path / ALKIS_NUTZUNG_WEITERE_GEOJSON
    write_nutzung_geojson(data, dest, nutzarten=WEITERE_NUTZARTEN)
    written = dest.read_text(encoding="utf-8")
    assert "Wohnbauflaeche" in written
    assert "Strassenverkehr" not in written
    assert DEFAULT_NUTZARTEN.isdisjoint(WEITERE_NUTZARTEN)


def test_terrain_mesh_to_landxml_round_trip(tmp_path: Path) -> None:
    ns = {"lx": "http://www.landxml.org/schema/LandXML-1.2"}
    dgm = TerrainMesh(
        vertices=[[10.0, 20.0, 5.0], [12.0, 20.0, 5.5], [11.0, 22.0, 6.0]],
        faces=[[0, 1, 2]],
    )
    # A 4-vertex face must fan-triangulate to 2 <F> entries.
    water = TerrainMesh(
        vertices=[[0.0, 0.0, 1.0], [2.0, 0.0, 1.0], [2.0, 2.0, 1.0], [0.0, 2.0, 1.0]],
        faces=[[0, 1, 2], [0, 2, 3]],
    )
    dest = tmp_path / "dgm.xml"
    terrain_mesh_to_landxml([("DGM", dgm), ("Fliessgewaesser", water)], dest, epsg=25832)

    root = ET.parse(dest).getroot()
    surfaces = root.findall(".//lx:Surface", ns)
    assert [s.get("name") for s in surfaces] == ["DGM", "Fliessgewaesser"]

    cs = root.find(".//lx:CoordinateSystem", ns)
    assert cs is not None and cs.get("epsgCode") == "25832"

    dgm_surface = surfaces[0]
    points = dgm_surface.findall(".//lx:P", ns)
    faces = dgm_surface.findall(".//lx:F", ns)
    assert [p.get("id") for p in points] == ["1", "2", "3"]
    # Point ids are 1-based; face references them.
    assert faces[0].text.split() == ["1", "2", "3"]
    # LandXML order is northing easting elevation (Y X Z).
    assert points[0].text.split() == ["20.0000", "10.0000", "5.0000"]

    water_faces = surfaces[1].findall(".//lx:F", ns)
    assert len(water_faces) == 2


def test_build_water_meshes_drop_fans_outside_concave_ring() -> None:
    """A C-shaped water ring must not keep a triangle across the opening."""
    ring = GuideRing(
        xy=np.array(
            [
                [0.0, 0.0],
                [3.0, 0.0],
                [3.0, 1.0],
                [1.0, 1.0],
                [1.0, 2.0],
                [3.0, 2.0],
                [3.0, 3.0],
                [0.0, 3.0],
            ]
        ),
        nutzart="Fliessgewaesser",
    )
    z = np.ones(8)
    water = build_water_polygon_meshes([ring], [z])["Fliessgewaesser"]
    assert len(water.faces) >= 2
    verts = np.asarray(water.vertices)
    centroids = [(verts[face, 0].mean(), verts[face, 1].mean()) for face in water.faces]
    for cx, cy in centroids:
        # Opening of the C is around x>1, 1<y<2 — no kept centroid there.
        assert not (cx > 1.2 and 1.15 < cy < 1.85)
    # Constrained fill must reach both arms (Delaunay+centroid left gaps here).
    assert any(cx > 1.2 and cy < 1.0 for cx, cy in centroids)
    assert any(cx > 1.2 and cy > 2.0 for cx, cy in centroids)


def test_build_water_meshes_are_triangles() -> None:
    ring = GuideRing(
        xy=np.array([[0.0, 0.0], [2.0, 0.0], [2.0, 2.0], [0.0, 2.0]]),
        nutzart="Fliessgewaesser",
    )
    meshes = build_water_polygon_meshes([ring], [np.array([1.0, 1.1, 1.2, 1.0])])
    water = meshes["Fliessgewaesser"]
    # A 4-vertex ring Delaunay-triangulates to 2 triangles, no interior points.
    assert len(water.vertices) == 4
    assert all(len(face) == 3 for face in water.faces)
    assert len(water.faces) == 2


def test_flatten_planar_water_uses_median() -> None:
    ring = GuideRing(
        xy=np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]]),
        nutzart="Stehendes Gewaesser",
    )
    z = np.array([2.0, 4.0, np.nan])
    flatten_planar_water_z([ring], [z])
    assert np.allclose(z, 3.0)


def test_flatten_planar_water_levels_fliessgewaesser() -> None:
    """Opposite Ufer must not tilt a canal; one median Z per ring."""
    ring = GuideRing(
        xy=np.array([[0.0, 0.0], [10.0, 0.0], [10.0, 4.0], [0.0, 4.0]]),
        nutzart="Fliessgewaesser",
    )
    z = np.array([2.0, 2.0, 8.0, 8.0])
    flatten_planar_water_z([ring], [z])
    assert np.allclose(z, 5.0)


def test_smooth_flowing_water_kills_spike_keeps_slope() -> None:
    xs = np.arange(0.0, 101.0, 10.0)
    bottom = np.column_stack([xs, np.zeros_like(xs)])
    top = np.column_stack([xs[::-1], np.full(len(xs), 4.0)])
    xy = np.vstack([bottom, top])
    z_bottom = 10.0 - xs / 10.0
    z = np.concatenate([z_bottom, z_bottom[::-1]])
    spike_i = 5
    z[spike_i] = 50.0
    ring = GuideRing(xy=xy, nutzart="Fliessgewaesser")
    smooth_flowing_water_z([ring], [z], window_m=30.0, flowing_nutzarten={"Fliessgewaesser"})
    assert z[spike_i] < 10.0
    assert z[0] > z[10]
    assert abs(z[0] - 10.0) < 1.5
    assert abs(z[10] - 0.0) < 1.5


def test_smooth_flowing_water_leaves_standing() -> None:
    pond = GuideRing(
        xy=np.array([[0.0, 0.0], [2.0, 0.0], [2.0, 2.0], [0.0, 2.0]]),
        nutzart="Stehendes Gewaesser",
    )
    z = np.array([2.0, 4.0, 4.0, 2.0])
    smooth_flowing_water_z([pond], [z])
    assert np.array_equal(z, [2.0, 4.0, 4.0, 2.0])


def test_snap_vertices_to_planar_water_median() -> None:
    """Bank verts on any water ring take that ring's median plane."""
    pond = GuideRing(
        xy=np.array([[0.0, 0.0], [2.0, 0.0], [2.0, 2.0], [0.0, 2.0]]),
        nutzart="Stehendes Gewaesser",
    )
    river = GuideRing(
        xy=np.array([[10.0, 10.0], [12.0, 10.0], [12.0, 12.0], [10.0, 12.0]]),
        nutzart="Fliessgewaesser",
    )
    pond_z = np.array([2.0, 4.0, 4.0, 2.0])
    river_z = np.array([8.0, 8.0, 8.0, 8.0])
    flatten_planar_water_z([pond, river], [pond_z, river_z])
    verts = snap_vertices_to_planar_water_z(
        [[0.0, 0.0, 9.0], [1.0, 5.0, 9.0], [10.0, 10.0, 9.0]],
        [pond, river],
        [pond_z, river_z],
    )
    assert verts[0][2] == 3.0
    assert verts[1][2] == 9.0
    assert verts[2][2] == 8.0


def test_generate_delaunay_mesh_too_few_points_returns_empty() -> None:
    x = np.array([0.0, 1.0])
    y = np.array([0.0, 0.0])
    z = np.array([0.0, 0.0])

    vertices, faces = generate_delaunay_mesh(x, y, z)

    assert vertices == []
    assert faces == []


# ---------------------------------------------------------------------------
# TerrainBasicApp.build_ifc (empty-input guard)
# ---------------------------------------------------------------------------


def test_build_ifc_returns_none_for_empty_mesh() -> None:
    """``build_ifc`` must short-circuit on an empty mesh without raising."""
    request = RequestParams(bbox=None, containers=[])
    result = TerrainBasicApp.build_ifc(TerrainMesh(), request_params=request)
    assert result is None


@pytest.mark.parametrize(
    "vertices, faces",
    [
        ([], [[0, 1, 2]]),
        ([[0.0, 0.0, 0.0]], []),
    ],
)
def test_build_ifc_returns_none_for_partial_mesh(vertices, faces) -> None:
    request = RequestParams(bbox=None, containers=[])
    mesh = TerrainMesh(vertices=vertices, faces=faces)
    assert TerrainBasicApp.build_ifc(mesh, request_params=request) is None


def test_build_ifc_omits_nullpunkt_without_bbox_or_explicit_origin(tmp_path: Path) -> None:
    """No basepoint when neither ``basepoint_origin`` nor ``RequestParams.bbox`` is set."""
    mesh = TerrainMesh(
        vertices=[
            [3560000.0, 5930000.0, 0.0],
            [3560100.0, 5930000.0, 0.0],
            [3560000.0, 5930100.0, 0.0],
        ],
        faces=[[0, 1, 2]],
        nullpunkt=(3560000.0, 5930000.0),
    )
    request = RequestParams(bbox=None, containers=[])
    result = TerrainBasicApp.build_ifc(mesh, request_params=request, output_path=tmp_path / "no_bp.ifc")
    assert result is not None
    ifc = ifcopenshell.open(str(result))
    names = [e.Name for e in ifc.by_type("IfcBuildingElementProxy")]
    assert not any(n == "Nullpunktobjekt" for n in names)


def test_build_ifc_places_nullpunkt_from_request_bbox(tmp_path: Path) -> None:
    mesh = TerrainMesh(
        vertices=[
            [3560000.0, 5930000.0, 0.0],
            [3560100.0, 5930000.0, 0.0],
            [3560000.0, 5930100.0, 0.0],
        ],
        faces=[[0, 1, 2]],
        nullpunkt=(3560000.0, 5930000.0),
    )
    request = RequestParams(bbox=BoundingBoxParams(), containers=[])
    result = TerrainBasicApp.build_ifc(mesh, request_params=request, output_path=tmp_path / "with_bp.ifc")
    assert result is not None
    ifc = ifcopenshell.open(str(result))
    names = [e.Name for e in ifc.by_type("IfcBuildingElementProxy")]
    assert "Nullpunktobjekt" in names


def test_fill_missing_ring_z_cyclic() -> None:
    """Isolated ring elevations are repaired cyclically along the polygon."""
    xy = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]])
    z = np.array([1.0, np.nan, np.nan, 3.0])
    filled = _fill_missing_ring_z_cyclic(xy, z)

    assert np.all(np.isfinite(filled))
    assert filled[0] == 1.0
    assert filled[3] == 3.0
    assert filled[1] == pytest.approx(5.0 / 3.0)
    assert filled[2] == pytest.approx(7.0 / 3.0)
