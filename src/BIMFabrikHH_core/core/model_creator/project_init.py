"""
Project Init
============

Shared one-call constructor for a fresh ``IfcModelBuilder`` with the
project / site / building skeleton set up. Every app (trees, terrain,
city) kicks off with the same boilerplate — extract names from
``RequestParams.containers``, pick a CRS, then call
``builder.build_project(...)``. :func:`init_ifc_project` collapses that
into one call.

Typical use:

>>> builder = init_ifc_project(request_params=rp, building_name="DGM")
>>> model = builder.model
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

import ifcopenshell

from BIMFabrikHH_core.core.georeferencing.coordinate_transformer import CoordinateTransformer
from BIMFabrikHH_core.core.ogc_extractor.ogc_values_extractor import extract_project_info
from BIMFabrikHH_core.data_models.params_tree import RequestParams
from BIMFabrikHH_core.data_models.pydantic_georeferencing import (
    CoordinateOperation,
    CoordinateSystem,
    CoordinateSystemTemplates,
    horizontal_crs,
)

from .ifc_modelbuilder import IfcModelBuilder


def output_coordinate_system(transformer: Optional[CoordinateTransformer]) -> Optional[CoordinateSystem]:
    """IFC CRS for an app's output ``transformer``: its target CRS with its height system as vertical datum.

    ``None`` (coordinates without a known CRS) means no georeferencing.
    """
    if transformer is None:
        return None
    return CoordinateSystem.from_epsg(transformer.target_epsg, vertical_epsg=transformer.vertical_epsg)


def georeference_options(
    transformer: Optional[CoordinateTransformer], coordinate_operation: Optional[CoordinateOperation] = None
) -> Dict[str, Any]:
    """:func:`init_ifc_project` CRS keywords for an app's output ``transformer`` (see :func:`output_coordinate_system`).

    ``coordinate_operation`` is the caller's own IfcMapConversion. A transformer
    with an origin (local coordinates) gives its own instead.

    Raises:
        ValueError: ``coordinate_operation`` together with a transformer with an origin.
    """
    coordinate_system = output_coordinate_system(transformer)
    options: Dict[str, Any] = (
        {"georeferenced": False} if coordinate_system is None else {"coordinate_system": coordinate_system}
    )
    if transformer is not None and transformer.origin is not None:
        if coordinate_operation is not None:
            raise ValueError("coordinate_operation cannot be combined with local coordinates (origin_mode)")
        coordinate_operation = transformer.coordinate_operation
    if coordinate_operation is not None:
        options["coordinate_operation"] = coordinate_operation
    return options


def init_ifc_project(
    *,
    request_params: Optional[RequestParams] = None,
    project_name: Optional[str] = None,
    site_name: Optional[str] = None,
    building_name: Optional[str] = None,
    coordinate_system: Optional[CoordinateSystem] = None,
    coordinate_operation: Optional[CoordinateOperation] = None,
    georeferenced: bool = True,
) -> IfcModelBuilder:
    """Create and initialise an :class:`IfcModelBuilder`.

    Resolution order for the project / site / building names:

    1. Explicit ``project_name`` / ``site_name`` / ``building_name``
       arguments (caller overrides).
    2. When ``request_params`` is given, names are extracted from
       ``request_params.containers`` via :func:`extract_project_info`.
    3. Falls back to the defaults that ``IfcModelBuilder.build_project``
       already applies (``"IfcProjectName"``, ``None``, ``None``).

    ``coordinate_system`` defaults to :meth:`CoordinateSystemTemplates.epsg_25832`
    and ``coordinate_operation`` to
    :meth:`CoordinateSystemTemplates.get_default_coordinate_operation`.

    Args:
        request_params: Optional project parameters carrying containers.
        project_name: Explicit project name override.
        site_name: Explicit site name override.
        building_name: Explicit building name override.
        coordinate_system: Override for the default EPSG:25832 CRS.
        coordinate_operation: Override for the default coordinate operation.
        georeferenced: ``False`` writes no ``IfcMapConversion`` / ``IfcProjectedCRS``
            at all, for coordinates without a known CRS; ``coordinate_system``
            and ``coordinate_operation`` are then ignored.

    Returns:
        A ready-to-use :class:`IfcModelBuilder` whose ``model``, ``site``
        and ``building`` attributes are populated.
    """
    extracted_project: Optional[str] = None
    extracted_site: Optional[str] = None
    extracted_building: Optional[str] = None
    if request_params is not None:
        extracted_project, extracted_site, extracted_building = extract_project_info(request_params.containers)

    crs = (coordinate_system or CoordinateSystemTemplates.epsg_25832()) if georeferenced else None
    coord_op = coordinate_operation or CoordinateSystemTemplates.get_default_coordinate_operation()

    builder = IfcModelBuilder()
    builder.build_project(
        project_name=project_name or extracted_project or "IfcProjectName",
        coordinate_system=crs,
        coordinate_operation=coord_op,
        site_name=site_name if site_name is not None else extracted_site,
        building_name=building_name if building_name is not None else extracted_building,
    )
    return builder


def _compound_angle(degrees: float) -> Tuple[int, int, int, int]:
    """``IfcCompoundPlaneAngleMeasure`` (degrees, minutes, seconds, microseconds) of ``degrees``.

    Rounds to whole microseconds and carries the overflow; ``dd2dms`` of
    ifcopenshell can give 1000000 microseconds, which the IFC rules reject.
    """
    sign = -1 if degrees < 0 else 1
    deg, rest = divmod(round(abs(degrees) * 3_600_000_000), 3_600_000_000)
    minutes, rest = divmod(rest, 60_000_000)
    seconds, microseconds = divmod(rest, 1_000_000)
    return sign * deg, sign * minutes, sign * seconds, sign * microseconds


def _origin_lat_lon(transformer: CoordinateTransformer) -> Tuple[float, float]:
    """WGS84 ``(latitude, longitude)`` of the origin of ``transformer``."""
    x, y, _ = transformer.origin
    lon, lat, _ = CoordinateTransformer(transformer.target_crs, horizontal_crs(4326)).transform_point(x, y)
    return lat, lon


def rust_origin_options(transformer: Optional[CoordinateTransformer]) -> Dict[str, Any]:
    """``bimfabrikhh_core_rs`` writer keywords for the origin of ``transformer`` (local coordinates).

    The Rust writer shifts every position by ``origin`` itself and writes the
    IfcMapConversion / IfcSite like :func:`georeference_options` and
    :func:`georeference_site`, so the geometry handed to it stays in map
    coordinates. Empty for map coordinates.
    """
    if transformer is None or transformer.origin is None:
        return {}
    return {
        "origin": transformer.origin,
        "origin_in_site": transformer.origin_in_site,
        "origin_ref_lat_lon": _origin_lat_lon(transformer),
    }


def georeference_site(
    model: ifcopenshell.file, site: ifcopenshell.entity_instance, transformer: Optional[CoordinateTransformer]
) -> None:
    """Write the Nullpunkt of a transformer with an origin (local coordinates) into ``site``.

    Call it once all products are built. ``RefLatitude`` / ``RefLongitude`` /
    ``RefElevation`` get the origin, the point the local coordinates start
    from. With ``origin_in_site`` the site placement also moves to the origin
    (x, y, z) in the target CRS; products must already be placed relative to
    the site or a building on it (ifcfactory ``placement_rel_to_container``). Map coordinates leave
    the model as it is: there the site origin is the origin of the CRS, not
    the Nullpunkt.
    """
    if transformer is None or transformer.origin is None:
        return
    x, y, z = transformer.origin
    lat, lon = _origin_lat_lon(transformer)
    site.RefLatitude = _compound_angle(lat)
    site.RefLongitude = _compound_angle(lon)
    site.RefElevation = z
    if not transformer.origin_in_site:
        return
    site.ObjectPlacement.RelativePlacement = model.createIfcAxis2Placement3D(model.createIfcCartesianPoint((x, y, z)))


__all__ = [
    "georeference_options",
    "georeference_site",
    "init_ifc_project",
    "output_coordinate_system",
    "rust_origin_options",
]
