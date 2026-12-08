"""
Generic Terrain App
===================

Build an IFC DGM from a :class:`TerrainMesh` using the ``ifcfactory``
``BIMFactoryElement`` pipeline. Mirrors the open-house tutorial terrain
pattern (``MeshRepresentation`` wrapped in ``Style``) and lets callers
attach Pydantic property-set templates (``Pset_Objektinformation_DGM``
+ ``Pset_Hyperlink`` by default).

Shares the pure meshing pipeline (``extract_mesh_adaptive``) and the
IFC-adjacent helpers (basepoint placement, bbox resolution, default
psets) with :class:`TerrainBasicApp`.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import ifcopenshell
from ifcfactory import BIMFactoryElement, MeshRepresentation, Style
from ifcopenshell.util.shape_builder import ShapeBuilder
from pydantic import BaseModel

from BIMFabrikHH_core.apps.terrain._ifc_common import (
    DEFAULT_TERRAIN_LAYER,
    DEFAULT_TERRAIN_RGB,
    RgbTuple,
    default_terrain_psets,
    terrain_part_psets,
    terrain_part_style,
)
from BIMFabrikHH_core.apps.terrain.landxml import export_terrain_landxml
from BIMFabrikHH_core.apps.terrain.processing import (
    DEFAULT_GUIDE_EDGE_SPACING_M,
    build_landuse_parts,
    dgm_output_transformer,
    extract_mesh_adaptive,
    resolve_guide_records,
    transform_mesh,
)
from BIMFabrikHH_core.config.logging_config import get_logger
from BIMFabrikHH_core.core.geometry import local_transformer, place_basepoint
from BIMFabrikHH_core.core.georeferencing import CoordinateTransformer, bbox_request_params_to_epsg25832
from BIMFabrikHH_core.core.model_creator import georeference_options, georeference_site, init_ifc_project
from BIMFabrikHH_core.core.ogc_extractor.ogc_values_extractor import (
    extract_psets_basepoint,
)
from BIMFabrikHH_core.data_models.params_tree import RequestParams
from BIMFabrikHH_core.data_models.pydantic_psets_terrain import (
    Pset_Objektinformation_DGM,
)
from BIMFabrikHH_core.data_models.terrain_mesh import TerrainMesh

logger = get_logger("terrain_generic_app")

_DEFAULT_TERRAIN_RGB: RgbTuple = DEFAULT_TERRAIN_RGB
_DEFAULT_TERRAIN_LAYER: str = DEFAULT_TERRAIN_LAYER
_DEFAULT_OUTPUT_NAME: str = "output_dgm_generic.ifc"
_DEFAULT_BASEPOINT_SIZE: float = 5.0


class TerrainGenericApp:
    """Record-builder terrain app built on ``ifcfactory``.

    ``build_ifc`` takes a prepared :class:`TerrainMesh` and writes the DGM
    as a single ``IfcBuildingElementProxy`` with a ``MeshRepresentation``
    styled via :class:`ifcfactory.Style`, then places the project
    basepoint quad. :meth:`from_geotiffs` combines mesh extraction and
    IFC building in one call.
    """

    @staticmethod
    def build_ifc(
        mesh: TerrainMesh,
        *,
        request_params: RequestParams,
        psets: Optional[Sequence[BaseModel]] = None,
        output_path: Optional[Union[str, Path]] = None,
        output_name: str = _DEFAULT_OUTPUT_NAME,
        basepoint_size: float = _DEFAULT_BASEPOINT_SIZE,
        basepoint_origin: Optional[Tuple[float, float]] = None,
        color: RgbTuple = _DEFAULT_TERRAIN_RGB,
        cad_layer: str = _DEFAULT_TERRAIN_LAYER,
        name: str = "DGM",
        transparency: float = 0.0,
        parts: Optional[Sequence[Tuple[str, TerrainMesh, Optional[Sequence[BaseModel]]]]] = None,
        transformer: Optional[CoordinateTransformer] = None,
    ) -> Optional[Path]:
        """Build an IFC file from a prepared :class:`TerrainMesh`.

        Args:
            mesh: Triangulated terrain mesh, already transformed by ``transformer``.
            request_params: Project metadata and pset containers.
            psets: Pydantic pset models to attach to the DGM element.
                Defaults to :class:`Pset_Objektinformation_DGM` and
                :class:`Pset_Hyperlink` with their template defaults.
            output_path: Full path to write the IFC to. When ``None``,
                the file is written to ``PathConfig.OUTPUT / output_name``.
            output_name: Default filename when ``output_path`` is ``None``.
            basepoint_size: Edge length of the basepoint quad (meters).
            basepoint_origin: Explicit ``(x, y)`` origin for the basepoint quad,
                in the source CRS of ``transformer`` (the mesh CRS without one). When ``None``, placement uses the request
                WGS84 bbox lower-left (via :attr:`RequestParams.bbox_as_wgs84_tuple`)
                if ``bbox`` is set; otherwise no Nullpunktobjekt is written.
            color: RGB as ``(R, G, B)`` in 0-255 **or** normalized 0-1 floats.
            cad_layer: CAD layer name assigned to the terrain mesh.
            name: IFC element name for the DGM.
            transparency: 0.0 = opaque, 1.0 = fully transparent.
            parts: Optional ``(label, mesh, psets)`` pieces from
                ``merge_parcels`` or ``split_by_landuse``. When ``None``, one
                mesh is written.
            transformer: Output transformer the mesh went through; its target
                CRS goes into the IFC header and, with an origin (local
                coordinates), the Nullpunkt into the IfcMapConversion or the
                IfcSite placement. ``None`` uses the :func:`init_ifc_project`
                default (EPSG:25832, DHHN2016).

        Returns:
            Path to the saved IFC file, or ``None`` on failure.
        """
        if parts:
            export_parts: List[Tuple[str, TerrainMesh, Optional[Sequence[BaseModel]]]] = list(parts)
        else:
            export_parts = [(name, mesh, psets)]
        if not export_parts or all(part.is_empty() for _, part, _ in export_parts):
            logger.warning("No valid terrain data to convert.")
            return None

        try:
            n_faces = sum(len(part.faces) for _, part, _ in export_parts if not part.is_empty())
            logger.info("Creating IFC model with %d part(s), %d faces…", len(export_parts), n_faces)

            builder = init_ifc_project(
                request_params=request_params,
                building_name="DGM",
                **(georeference_options(transformer) if transformer is not None else {}),
            )
            model = builder.model
            if model is None:
                logger.error("Failed to create IFC model")
                return None

            default_psets = list(psets) if psets is not None else default_terrain_psets()
            elements: List[BIMFactoryElement] = []
            for label, part, part_psets in export_parts:
                if part.is_empty():
                    continue
                part_name, part_color, part_layer = terrain_part_style(
                    label, color=color, cad_layer=cad_layer, name=name
                )
                elements.append(
                    _terrain_element_from_mesh(
                        mesh=part,
                        name=part_name,
                        color=part_color,
                        cad_layer=part_layer,
                        transparency=transparency,
                        psets=list(part_psets) if part_psets is not None else default_psets,
                    )
                )

            BIMFactoryElement.build_in(
                model,
                inst=builder.site,
                items=elements,
                placement_rel_to_container=transformer is not None and transformer.origin_in_site,
            )

            place_basepoint(
                model=model,
                site=builder.site,
                basepoint=request_params.basepoint_xyz,
                basepoint_origin=basepoint_origin,
                bbox_wgs84=request_params.bbox_as_wgs84_tuple,
                size=basepoint_size,
                psets=extract_psets_basepoint(request_params.containers or []),
                transformer=transformer,
            )
            georeference_site(model, builder.site, transformer)

            logger.info("Saving IFC model...")
            return builder.save_ifc_to_output(output_name, output_path=output_path)

        except Exception as e:
            logger.error(f"Error creating IFC model: {e}")
            import traceback

            traceback.print_exc()
            return None

    @classmethod
    def from_geotiffs(
        cls,
        tif_files: Iterable[Union[str, Path]],
        *,
        request_params: RequestParams,
        psets: Optional[Sequence[BaseModel]] = None,
        folder_path: Optional[Union[str, Path]] = None,
        min_points: int = 1000,
        importance_threshold: float = 0.1,
        output_path: Optional[Union[str, Path]] = None,
        output_name: str = _DEFAULT_OUTPUT_NAME,
        basepoint_size: float = _DEFAULT_BASEPOINT_SIZE,
        basepoint_origin: Optional[Tuple[float, float]] = None,
        color: RgbTuple = _DEFAULT_TERRAIN_RGB,
        cad_layer: str = _DEFAULT_TERRAIN_LAYER,
        guide_records: Optional[Sequence[Any]] = None,
        guide_edge_spacing_m: float = DEFAULT_GUIDE_EDGE_SPACING_M,
        merge_parcels: bool = True,
        split_by_landuse: bool = False,
        export_landxml: bool = False,
        landxml_path: Optional[Union[str, Path]] = None,
    ) -> Optional[Path]:
        """One-shot: extract a mesh from GeoTIFFs, then build the IFC.

        Combines :func:`extract_mesh_adaptive` and :meth:`build_ifc`.
        The bbox from ``request_params`` (WGS84) is projected to
        EPSG:25832 before extraction.

        ``guide_records`` is optional. When set (ALKIS ``Nutzung`` street
        polygons), their outlines become Bruchkanten in a constrained
        Delaunay TIN. Omit it for the original unconstrained mesh.

        ``merge_parcels`` (guided default) splits the TIN, then folds
        Siedlung and Unland into one dark-sand ``Parcels`` object.
        Leftover DGM (Gebäude / no Nutzung) stays separate so gap
        triangles do not stitch getrennte Flächen. Traffic, Grünfläche,
        and water stay split. Water rings are then cut out of every
        non-water part so the Fläche underneath is holed. Bruchkanten
        stay in the TIN.

        ``split_by_landuse`` (guided only) splits into one IFC object per
        Nutzung type plus leftover DGM and wins over ``merge_parcels``.
        ALKIS attributes go on each part as ``Pset_Objektinformation``.

        ``export_landxml`` (default ``False``) additionally writes a LandXML
        1.2 TIN with one ``<Surface>`` per part (DGM + each Nutzung type),
        the exact same triangles as the IFC. ``landxml_path`` overrides the
        destination; otherwise it is the IFC path with a ``.xml`` suffix.

        ``guide_records`` are in ``request_params.source_epsg`` (see
        :func:`resolve_guide_records`).

        The mesh is built in the DGM tile CRS (EPSG:25832, heights DHHN2016)
        and its XY are transformed into ``request_params.output_epsg`` when
        given (see :func:`dgm_output_transformer`); the IFC header, the
        basepoint and the LandXML use that CRS. ``basepoint_origin`` is in the
        DGM tile CRS.

        ``request_params.origin_mode`` writes the IFC in local coordinates
        around the Nullpunktobjekt (see :func:`local_transformer`). The
        LandXML stays in map coordinates.
        """
        transformer = dgm_output_transformer(request_params.output_epsg)
        ifc_transformer = local_transformer(
            transformer,
            request_params.origin_mode,
            basepoint=request_params.basepoint_xyz,
            basepoint_origin=basepoint_origin,
            bbox_wgs84=request_params.bbox_as_wgs84_tuple,
        )
        guide_records = resolve_guide_records(guide_records, source_epsg=request_params.source_epsg)

        bbox_utm = bbox_request_params_to_epsg25832(request_params)
        t0 = time.perf_counter()
        water_meshes: Dict[str, TerrainMesh] = {}
        mesh = extract_mesh_adaptive(
            tif_files,
            folder_path=folder_path,
            min_points=min_points,
            importance_threshold=importance_threshold,
            bbox_utm=bbox_utm,
            guide_records=guide_records,
            guide_edge_spacing_m=guide_edge_spacing_m,
            water_meshes=water_meshes,
        )
        labeled = build_landuse_parts(
            mesh,
            guide_records,
            bbox_utm=bbox_utm,
            water_meshes=water_meshes,
            spacing=guide_edge_spacing_m,
            split_by_landuse=split_by_landuse,
            merge_parcels=merge_parcels,
        )
        parts: Optional[List[Tuple[str, TerrainMesh, Optional[Sequence[BaseModel]]]]] = (
            [
                (key, transform_mesh(part, ifc_transformer), terrain_part_psets(key, guide_records, dgm_psets=psets))
                for key, part in labeled
            ]
            if labeled
            else None
        )
        mesh_s = time.perf_counter() - t0
        t1 = time.perf_counter()
        result = cls.build_ifc(
            transform_mesh(mesh, ifc_transformer),
            request_params=request_params,
            psets=psets,
            output_path=output_path,
            output_name=output_name,
            basepoint_size=basepoint_size,
            basepoint_origin=basepoint_origin,
            color=color,
            cad_layer=cad_layer,
            parts=parts,
            transformer=ifc_transformer,
        )
        ifc_s = time.perf_counter() - t1
        logger.info(
            "Timing: mesh %.3f s | IFC %.3f s | total %.3f s",
            mesh_s,
            ifc_s,
            mesh_s + ifc_s,
        )

        if export_landxml:
            surfaces = [(label, transform_mesh(part, transformer)) for label, part in labeled or [("DGM", mesh)]]
            export_terrain_landxml(
                result,
                surfaces,
                landxml_path=landxml_path,
                epsg=transformer.target_epsg,
            )

        return result


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


class _TerrainMeshRepresentation(MeshRepresentation):
    """Terrain (incl. water) as a single ``IfcTriangulatedFaceSet``.

    Every part is triangle-only, so the IFC and the LandXML export describe
    the exact same geometry.
    """

    def build(self, model: ifcopenshell.file):
        builder = ShapeBuilder(model)
        return builder.triangulated_face_set(self.vertices, self.faces)


def _terrain_element_from_mesh(
    *,
    mesh: TerrainMesh,
    name: str,
    color: RgbTuple,
    cad_layer: str,
    transparency: float,
    psets: List[BaseModel],
) -> BIMFactoryElement:
    """Wrap the terrain mesh in a styled ``BIMFactoryElement`` ready for ``build_in``."""
    vertices: List[Tuple[float, float, float]] = [(float(v[0]), float(v[1]), float(v[2])) for v in mesh.vertices]

    mesh_item = _TerrainMeshRepresentation(vertices=vertices, faces=mesh.faces)
    styled_mesh = Style(
        item=mesh_item,
        rgb=color,
        transparency=transparency,
        cad_layer=cad_layer,
    )

    return BIMFactoryElement(
        type="IfcBuildingElementProxy",
        name=name,
        qsets=False,
        children=[styled_mesh],
        psets=psets,
    )


__all__ = ["TerrainGenericApp", "Pset_Objektinformation_DGM"]
