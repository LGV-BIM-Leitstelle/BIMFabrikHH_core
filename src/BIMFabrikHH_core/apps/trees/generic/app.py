"""
Generic Trees App
=================

Build an IFC tree model from a list of :class:`TreeRecord` using the
``ifcfactory`` + ``BIMFactoryElement`` batched-build pipeline. Optional
Pydantic property-set templates are attached per tree.

This module replaces the former ``app_pydantic.py`` / ``BaumPydanticApp``.
It follows the record-builder contract declared in
:class:`BIMFabrikHH_core.apps.interface.RecordBuilderApp` (structural).
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple, Union

from ifcfactory import BIMFactoryElement

from BIMFabrikHH_core.apps.trees.processing import (
    MIN_TRUNK_RADIUS_M,
    check_positions_in_dgm_crs,
    collect_pydantic_psets,
    drape_records_on_dgm,
    resolve_tree_dimensions,
    transform_record_positions,
)
from BIMFabrikHH_core.core.geometry import local_transformer, place_basepoint
from BIMFabrikHH_core.core.geometry.tree_objects_generic import RgbTuple, create_tree_element
from BIMFabrikHH_core.core.georeferencing import CoordinateTransformer, warn_if_degree_coordinates
from BIMFabrikHH_core.core.model_creator import (
    georeference_options,
    georeference_site,
    init_ifc_project,
    validate_ifc,
)
from BIMFabrikHH_core.data_models import TreeRecord
from BIMFabrikHH_core.data_models.pydantic_georeferencing import OriginMode

DEFAULT_OUTPUT_NAME = "output_trees_generic.ifc"
DEFAULT_TRUNK_COLOR: RgbTuple = (112, 69, 46)
DEFAULT_CROWN_COLOR: RgbTuple = (33, 128, 46)
DEFAULT_TRUNK_LAYER = "_BIM_SBK_Stamm"
DEFAULT_CROWN_LAYER = "_BIM_SBK_Krone"


class TreesGenericApp:
    """Record-builder app: ``list[TreeRecord] -> IFC path``."""

    @staticmethod
    def build_ifc(
        records: List[TreeRecord],
        *,
        output_path: Optional[Union[str, Path]] = None,
        include_property_sets: bool = True,
        trunk_color: RgbTuple = DEFAULT_TRUNK_COLOR,
        crown_color: RgbTuple = DEFAULT_CROWN_COLOR,
        trunk_layer: str = DEFAULT_TRUNK_LAYER,
        crown_layer: str = DEFAULT_CROWN_LAYER,
        name_prefix: str = "",
        source_epsg: Optional[int] = None,
        output_epsg: Optional[int] = None,
        vertical_epsg: Optional[int] = None,
        basepoint: Optional[Tuple[float, float, float]] = None,
        basepoint_origin: Optional[Tuple[float, float]] = None,
        basepoint_size: float = 1.0,
        basepoint_psets: Optional[Dict[str, Any]] = None,
        bbox_wgs84: Optional[Tuple[float, float, float, float]] = None,
        origin_mode: OriginMode = "absolute",
        tif_files: Optional[Iterable[Union[str, Path]]] = None,
        dgm_folder: Optional[Union[str, Path]] = None,
        default_elevation: float = 0.0,
        validate: bool = False,
        on_progress: Optional[Callable[[], None]] = None,
        phase_timings: Optional[Dict[str, float]] = None,
    ) -> Path:
        """Build an IFC model from a list of :class:`TreeRecord`.

        Args:
            records: Pre-prepared tree records.
            output_path: Target IFC path. If ``None`` the file is written to the
                package output directory using ``DEFAULT_OUTPUT_NAME``.
            include_property_sets: Attach the Pydantic psets on each record.
            trunk_color / crown_color: RGB as ``(R, G, B)`` in 0-255 **or**
                normalized 0-1 floats (``ifcfactory.Style`` accepts both).
            trunk_layer / crown_layer: CAD layer names assigned via ``Style``.
            name_prefix: Prepended to every IFC tree name (e.g. ``"SBK_"``).
            source_epsg: CRS of the record positions and ``basepoint_origin``,
                e.g. 25832 for the Hamburg services, 10285 for Gauß-Krüger
                survey data or 4326 for WGS84 longitude / latitude (then
                ``output_epsg`` is required, see :func:`check_source_epsg`).
                ``None``: positions are written as they are and the IFC gets
                no georeferencing.
            output_epsg: IFC output CRS; tree XY are transformed from
                ``source_epsg`` into it (``source_epsg`` is then required).
                ``None`` keeps ``source_epsg``.
            vertical_epsg: Height system of the tree Z, written as IFC vertical
                datum, e.g. 7837 (DHHN2016) for DGM-draped trees; needs
                ``source_epsg``. ``None``: none, unless ``source_epsg`` is compound.
            basepoint: Optional ``(x, y, z)`` of the Nullpunktobjekt in the IFC
                output CRS (``output_epsg``, else ``source_epsg``), ``z`` an
                absolute height. Wins over ``basepoint_origin`` and ``bbox_wgs84``.
            basepoint_origin: Optional ``(x, y)`` in ``source_epsg`` for the
                Nullpunktobjekt quad. When ``None``, ``bbox_wgs84`` may supply
                placement (lower-left reprojected, only with a known CRS); if
                neither applies, no basepoint is written.
            basepoint_size: Edge length of the basepoint quad (metres); mirrors
                :class:`TreesBasicApp`.
            basepoint_psets: Optional property-set payload forwarded to
                :func:`place_basepoint`.
            bbox_wgs84: Optional ``(min_lon, min_lat, max_lon, max_lat)`` used
                only when ``basepoint_origin`` is ``None``.
            origin_mode: ``"absolute"`` writes map coordinates. ``"map_conversion"``
                and ``"site"`` write local coordinates around the Nullpunktobjekt
                (``basepoint``, else ``basepoint_origin``, else the ``bbox_wgs84``
                lower-left), which lies at ``(0, 0, 0)``; its x / y / z goes into
                the IfcMapConversion or the IfcSite placement. Needs ``source_epsg``.
            tif_files: Optional DGM GeoTIFF names or paths. When set, each
                tree's Z is sampled from those tiles (no terrain IFC needed).
                The tiles are EPSG:25832, so ``source_epsg`` must be 25832 or
                ``None`` (the caller then vouches the positions match).
            dgm_folder: Optional directory or URL prefix joined with
                ``tif_files``.
            default_elevation: Z used when a tree XY misses every tile.
            validate: When ``True``, run ``ifcopenshell.validate --rules`` on
                the written file.
            on_progress: Called after each tree is built (progress reporting).
            phase_timings: Mutable dict receiving per-phase wall time (seconds)
                under the keys ``project_setup_s``, ``prepare_elements_s``,
                ``build_in_s``, ``basepoint_s`` (when applicable) and ``save_s``.

        Returns:
            Absolute path of the saved IFC file.
        """
        transformer = CoordinateTransformer.from_source_to_output(source_epsg, output_epsg, vertical_epsg)
        warn_if_degree_coordinates((r.position for r in records), transformer)
        if tif_files is not None:
            check_positions_in_dgm_crs(transformer)
            _t_drape = time.perf_counter()
            records = drape_records_on_dgm(
                records,
                tif_files,
                folder_path=dgm_folder,
                default_elevation=default_elevation,
            )
            if phase_timings is not None:
                phase_timings["drape_s"] = time.perf_counter() - _t_drape
        transformer = local_transformer(
            transformer, origin_mode, basepoint=basepoint, basepoint_origin=basepoint_origin, bbox_wgs84=bbox_wgs84
        )
        records = transform_record_positions(records, transformer)

        _t0 = time.perf_counter()
        model_builder = init_ifc_project(
            project_name="Trees_Generic_Project",
            site_name="Trees_Generic_Site",
            **georeference_options(transformer),
        )
        if phase_timings is not None:
            phase_timings["project_setup_s"] = time.perf_counter() - _t0

        model = model_builder.model
        site = model_builder.site

        # Build all tree elements in memory first, then attach them to the site
        # in a single BIMFactoryElement.build_in() — O(n) instead of O(n²).
        tree_elements = []
        _t0 = time.perf_counter()
        for idx, record in enumerate(records, 1):
            try:
                tree_elements.append(
                    _tree_element_from_record(
                        record=record,
                        idx=idx,
                        include_property_sets=include_property_sets,
                        trunk_color=trunk_color,
                        crown_color=crown_color,
                        trunk_layer=trunk_layer,
                        crown_layer=crown_layer,
                        name_prefix=name_prefix,
                    )
                )
            except Exception as e:
                logging.error("Failed to create tree %d: %s", idx, e)
                continue

        if phase_timings is not None:
            phase_timings["prepare_elements_s"] = time.perf_counter() - _t0

        _t0 = time.perf_counter()
        BIMFactoryElement.build_in(
            model,
            inst=site,
            items=tree_elements,
            on_progress=on_progress,
            placement_rel_to_container=origin_mode == "site",
        )
        if phase_timings is not None:
            phase_timings["build_in_s"] = time.perf_counter() - _t0

        if (
            basepoint is not None
            or basepoint_origin is not None
            or (bbox_wgs84 is not None and transformer is not None)
        ):
            _t_bp = time.perf_counter()
            place_basepoint(
                model=model,
                site=site,
                basepoint=basepoint,
                basepoint_origin=basepoint_origin,
                bbox_wgs84=bbox_wgs84,
                size=basepoint_size,
                psets=basepoint_psets or {},
                transformer=transformer,
            )
            if phase_timings is not None:
                phase_timings["basepoint_s"] = time.perf_counter() - _t_bp
        georeference_site(model, site, transformer)

        _t0 = time.perf_counter()
        file_path = model_builder.save_ifc_to_output(DEFAULT_OUTPUT_NAME, output_path=output_path)
        if phase_timings is not None:
            phase_timings["save_s"] = time.perf_counter() - _t0

        result = Path(str(file_path))
        logging.info("IFC model saved to %s", result)

        if validate:
            validate_ifc(result)

        return result


_DEFAULT_STUMP_HEIGHT_M: float = 0.5


def _tree_element_from_record(
    *,
    record: TreeRecord,
    idx: int,
    include_property_sets: bool,
    trunk_color: RgbTuple,
    crown_color: RgbTuple,
    trunk_layer: str,
    crown_layer: str,
    name_prefix: str,
):
    tree_name = record.name or f"Baum_{idx:03d}"
    pset_templates = collect_pydantic_psets(record, include_property_sets=include_property_sets)

    if record.is_stump:
        stump_height = (
            float(record.baumhoehe)
            if record.baumhoehe is not None and record.baumhoehe > 0
            else _DEFAULT_STUMP_HEIGHT_M
        )
        trunk_radius = max(MIN_TRUNK_RADIUS_M, record.stammdurchmesser / 2)
        return create_tree_element(
            position=record.position,
            crown_radius=0.0,
            trunk_radius=trunk_radius,
            trunk_height=stump_height,
            trunk_segments=record.segments,
            psets=pset_templates,
            trunk_color=trunk_color,
            crown_color=crown_color,
            name=tree_name,
            name_prefix=name_prefix,
            trunk_layer=trunk_layer,
            crown_layer=crown_layer,
            include_crown=False,
        )

    dims = resolve_tree_dimensions(record)
    return create_tree_element(
        position=record.position,
        crown_radius=dims.crown_radius,
        trunk_radius=dims.trunk_radius,
        trunk_height=dims.trunk_cylinder_height,
        crown_detail=record.detail,
        trunk_segments=record.segments,
        psets=pset_templates,
        trunk_color=trunk_color,
        crown_color=crown_color,
        name=tree_name,
        name_prefix=name_prefix,
        trunk_layer=trunk_layer,
        crown_layer=crown_layer,
        include_crown=True,
    )
