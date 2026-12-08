"""
Generic Biotopes App
=======================
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple, Union

from ifcfactory import BIMFactoryElement, Box, Extrusion, Polygon, PolylineOffset, Style, Transform
from pydantic import BaseModel

from BIMFabrikHH_core.config.logging_config import get_logger
from BIMFabrikHH_core.core.geometry import local_transformer, place_basepoint
from BIMFabrikHH_core.core.georeferencing import CoordinateTransformer, local_height, warn_if_degree_coordinates
from BIMFabrikHH_core.core.model_creator import georeference_options, georeference_site, init_ifc_project
from BIMFabrikHH_core.core.ogc_extractor import MultiPolygon, transform_line_xy, transform_polygon_rings
from BIMFabrikHH_core.core.ogc_extractor.ogc_values_extractor import extract_psets_basepoint
from BIMFabrikHH_core.data_models.biotopes import BiotopeRecord, BiotopeShape, collect_biotope_psets
from BIMFabrikHH_core.data_models.params_tree import RequestParams
from BIMFabrikHH_core.data_models.pydantic_georeferencing import CoordinateOperation
from BIMFabrikHH_core.data_models.pydantic_psets_BIMHH import Pset_Hyperlink

logger = get_logger("biotopes_generic_app")

RgbTuple = Union[Tuple[float, float, float], Tuple[int, int, int]]
PhaseTimings = dict

_DEFAULT_LAYER: str = "_BIM_Biotop"
_DEFAULT_OUTPUT_NAME: str = "output_biotopes_generic.ifc"
_DEFAULT_BASEPOINT_SIZE: float = 5.0
_DEFAULT_EXTRUSION_DEPTH_M: float = 30.0
_DEFAULT_LINE_THICKNESS_M: float = 2.0
_POINT_BOX_SIZE_M: float = 5.0


class BiotopesGenericApp:
    """Record-builder: ``list[BiotopeRecord]`` → extruded ``IfcBuildingElementProxy`` elements (polygons, lines or points)."""

    @staticmethod
    def build_ifc(
        records: List[BiotopeRecord],
        *,
        request_params: RequestParams,
        output_path: Optional[Union[str, Path]] = None,
        output_name: str = _DEFAULT_OUTPUT_NAME,
        coordinate_operation: Optional[CoordinateOperation] = None,
        color: Optional[RgbTuple] = None,
        cad_layer: str = _DEFAULT_LAYER,
        transparency: float = 0.5,
        extrusion_depth_m: float = _DEFAULT_EXTRUSION_DEPTH_M,
        include_property_sets: bool = True,
        pset_hyperlink: Optional[Pset_Hyperlink] = None,
        basepoint_origin: Optional[Tuple[float, float]] = None,
        basepoint_size: float = _DEFAULT_BASEPOINT_SIZE,
        on_progress: Optional[Callable[[], None]] = None,
        phase_timings: Optional[PhaseTimings] = None,
    ) -> Optional[Path]:
        """Write one ``IfcBuildingElementProxy`` per record, extruded from ``z = 0``.

        Colour is ``record.element_color`` unless ``color`` is set (one colour for all).

        Psets come from ``record.psets``.

        Coordinates and ``basepoint_origin`` are in ``request_params.source_epsg``
        (25832 for the Hamburg OGC API) and are transformed into
        ``request_params.output_epsg`` when given. Without ``source_epsg`` the
        IFC gets no georeferencing and no bbox basepoint.
        ``request_params.origin_mode`` writes local coordinates around the
        Nullpunktobjekt (see :func:`local_transformer`); the extrusions then
        start from the local height of map ``z = 0``.

        Raises:
            ValueError: ``request_params.output_epsg`` without ``source_epsg``.
        """
        if not records:
            logger.error("No biotope records to export.")
            return None

        transformer = local_transformer(
            CoordinateTransformer.from_source_to_output(
                request_params.source_epsg, request_params.output_epsg, request_params.vertical_epsg
            ),
            request_params.origin_mode,
            basepoint=request_params.basepoint_xyz,
            basepoint_origin=basepoint_origin,
            bbox_wgs84=request_params.bbox_as_wgs84_tuple,
        )
        for rec in records:
            if rec.polygons is not None:
                warn_if_degree_coordinates((p for polygon in rec.polygons for p in polygon.exterior), transformer)
            elif rec.lines is not None:
                warn_if_degree_coordinates((p for line in rec.lines for p in line), transformer)
            elif rec.point is not None:
                warn_if_degree_coordinates([rec.point], transformer)

        try:
            _t0 = time.perf_counter()
            model_builder = init_ifc_project(
                request_params=request_params,
                **georeference_options(transformer, coordinate_operation),
            )
            model = model_builder.model
            if model is None:
                logger.error("Failed to create IFC model")
                return None

            if phase_timings is not None:
                phase_timings["project_setup_s"] = time.perf_counter() - _t0

            _t0 = time.perf_counter()
            elements: List[BIMFactoryElement] = []
            element_options = {
                "extrusion_depth": extrusion_depth_m,
                "cad_layer": cad_layer,
                "transparency": transparency,
                "overwrite_hyperlink": pset_hyperlink,
                "include_property_sets": include_property_sets,
                "base_z": local_height(transformer),
            }
            for rec in records:
                element_color = color if color is not None else rec.element_color
                if rec.shape_type == BiotopeShape.AREA:
                    polygons: MultiPolygon = [
                        transformed
                        for polygon in rec.polygons
                        if (transformed := transform_polygon_rings(polygon, transformer)) is not None
                    ]
                    if not polygons:
                        logger.warning("Skipping feature %s: no ring with 3+ vertices", rec.feature_id)
                        continue
                    element = _polygon_biotope_element_from_record(
                        record=rec, multipolygon=polygons, color=element_color, **element_options
                    )
                elif rec.shape_type == BiotopeShape.LINES:
                    xy_lines: List[List[Tuple[float, float]]] = [
                        transformed for line in rec.lines if (transformed := transform_line_xy(line, transformer))
                    ]
                    if not xy_lines:
                        logger.warning("Skipping feature %s: no coordinates line with 2+ vertices", rec.feature_id)
                        continue
                    element = _line_biotope_element_from_record(
                        record=rec, lines=xy_lines, color=element_color, **element_options
                    )
                else:
                    xy_point = transformer.transform_point(*rec.point) if transformer else rec.point
                    element = _point_biotope_element_from_record(
                        record=rec, point=xy_point, color=element_color, **element_options
                    )
                elements.append(element)
                if on_progress:
                    on_progress()

            if phase_timings is not None:
                phase_timings["prepare_elements_s"] = time.perf_counter() - _t0

            if not elements:
                logger.error("No valid BIMFactory elements could be prepared form biotope records.")
                return None

            _t0 = time.perf_counter()
            BIMFactoryElement.build_in(
                model,
                inst=model_builder.building,
                items=elements,
                on_progress=None,
                placement_rel_to_container=request_params.origin_mode == "site",
            )
            if phase_timings is not None:
                phase_timings["build_in_s"] = time.perf_counter() - _t0

            place_basepoint(
                model=model,
                site=model_builder.site,
                basepoint=request_params.basepoint_xyz,
                basepoint_origin=basepoint_origin,
                bbox_wgs84=request_params.bbox_as_wgs84_tuple if transformer is not None else None,
                size=basepoint_size,
                psets=extract_psets_basepoint(request_params.containers or []),
                transformer=transformer,
            )
            georeference_site(model, model_builder.site, transformer)

            _t0 = time.perf_counter()
            saved_path = model_builder.save_ifc_to_output(output_name, output_path=output_path)
            if phase_timings is not None:
                phase_timings["save_s"] = time.perf_counter() - _t0
            if not saved_path:
                raise RuntimeError("Failed to save IFC file")
            return Path(str(saved_path))
        except Exception as exc:
            logger.error("Error creating IFC model: %s", exc)
            import traceback

            traceback.print_exc()
            return None


def _polygon_biotope_element_from_record(
    *,
    record: BiotopeRecord,
    multipolygon: MultiPolygon,
    extrusion_depth: float,
    color: RgbTuple,
    cad_layer: str,
    transparency: float,
    overwrite_hyperlink: Optional[Pset_Hyperlink],
    include_property_sets: bool,
    base_z: float = 0.0,
) -> BIMFactoryElement:
    """One ``IfcBuildingElementProxy`` per biotope, one extrusion per MultiPolygon part, from ``base_z``."""
    styled_parts: List[Style] = []

    for polygon in multipolygon:
        profile = Polygon(points=polygon.exterior, voids=polygon.holes)
        extruded = Transform(item=Extrusion(basis=profile, depth=extrusion_depth), translation=(0.0, 0.0, base_z))
        styled_parts.append(Style(item=extruded, rgb=color, transparency=transparency, cad_layer=cad_layer))

    return _biotope_element(
        record=record,
        children=styled_parts,
        overwrite_hyperlink=overwrite_hyperlink,
        include_property_sets=include_property_sets,
    )


def _line_biotope_element_from_record(
    *,
    record: BiotopeRecord,
    lines: List[List[Tuple[float, float]]],
    extrusion_depth: float,
    color: RgbTuple,
    cad_layer: str,
    transparency: float,
    overwrite_hyperlink: Optional[Pset_Hyperlink],
    include_property_sets: bool,
    base_z: float = 0.0,
) -> BIMFactoryElement:
    """One ``IfcBuildingElementProxy`` per biotope, one extrusion per line part, from ``base_z``.
    Each line part is represented as an extruded polyline with thickness.
    The thickness is taken from ``record.breite_lineares_objekt`` or defaults to 2.0."""
    # PolylineOffset.offset is the distance to each side of the line, i.e. half the thickness.
    half_thickness = _get_line_thickness(record=record) / 2
    styled_parts: List[Style] = []
    for line in lines:
        line_with_thickness = PolylineOffset(points=line, offset=half_thickness)
        extrusion = Transform(
            item=Extrusion(basis=line_with_thickness, depth=extrusion_depth), translation=(0.0, 0.0, base_z)
        )

        styled_parts.append(Style(item=extrusion, rgb=color, transparency=transparency, cad_layer=cad_layer))

    return _biotope_element(
        record=record,
        children=styled_parts,
        overwrite_hyperlink=overwrite_hyperlink,
        include_property_sets=include_property_sets,
    )


def _get_line_thickness(record: BiotopeRecord) -> float:
    if record.breite_lineares_objekt is None:
        return _DEFAULT_LINE_THICKNESS_M
    if record.breite_lineares_objekt <= 0:
        logger.warning(
            "Biotope %s has breite_lineares_objekt %s; using %s m instead.",
            record.feature_id,
            record.breite_lineares_objekt,
            _DEFAULT_LINE_THICKNESS_M,
        )
        return _DEFAULT_LINE_THICKNESS_M

    return record.breite_lineares_objekt


def _point_biotope_element_from_record(
    *,
    record: BiotopeRecord,
    point: Tuple[float, float],
    extrusion_depth: float,
    color: RgbTuple,
    cad_layer: str,
    transparency: float,
    overwrite_hyperlink: Optional[Pset_Hyperlink],
    include_property_sets: bool,
    base_z: float = 0.0,
) -> BIMFactoryElement:
    """One ``IfcBuildingElementProxy`` per biotope. The point biotope is represented as an extruded square box
    centred on the point, from ``base_z``."""
    box = Box(width=_POINT_BOX_SIZE_M, depth=_POINT_BOX_SIZE_M, height=extrusion_depth)

    # Box spans (0, 0) to (size, size), so it is shifted by half its size to centre it.
    half_size = _POINT_BOX_SIZE_M / 2
    styled = Style(item=box, rgb=color, transparency=transparency, cad_layer=cad_layer)
    placed = Transform(item=styled, translation=(point[0] - half_size, point[1] - half_size, base_z))

    return _biotope_element(
        record=record,
        children=[placed],
        overwrite_hyperlink=overwrite_hyperlink,
        include_property_sets=include_property_sets,
    )


def _biotope_element(
    *,
    record: BiotopeRecord,
    children: List[Union[Style, Transform]],
    overwrite_hyperlink: Optional[Pset_Hyperlink],
    include_property_sets: bool,
) -> BIMFactoryElement:
    """``IfcBuildingElementProxy`` with the record's name and psets; ``overwrite_hyperlink`` replaces its hyperlink."""
    pset_models: List[BaseModel] = collect_biotope_psets(record, include_property_sets=include_property_sets)
    element_psets: List[BaseModel] = [*pset_models, overwrite_hyperlink] if overwrite_hyperlink else pset_models

    return BIMFactoryElement(
        type="IfcBuildingElementProxy",
        name=record.element_name,
        qsets=False,
        children=children,
        psets=element_psets,
    )
