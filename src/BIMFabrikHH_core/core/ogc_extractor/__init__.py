"""
OGC Extractor functionality for BIMFabrikHH.

This module contains OGC API integration and data extraction utilities
for retrieving geospatial data from Hamburg's OGC services, plus GeoJSON
FeatureCollection parsing and projected ring helpers for feature payloads.
"""

from .config import OGCExtractorSettings, ogc_extractor_settings
from .geojson import (
    MultiPolygon,
    PolygonRings,
    Ring,
    ensure_feature_collection,
    feature_geometry_type,
    feature_identifier,
    geojson_feature_properties,
    iter_geojson_features,
    parse_feature_for_all_polygon_rings,
    parse_feature_linestring_path,
    parse_feature_multilinestring_paths,
    parse_feature_point,
    parse_feature_polygon_exterior_ring,
    parse_feature_polygon_exterior_rings,
    positions_to_xy_ring,
)
from .ogc_values_extractor import (
    extract_level_of_geometry,
    extract_origin_mode,
    extract_project_info,
    extract_psets_basepoint,
)
from .rings import strip_closing_duplicate_xy, transform_polygon_rings, transform_ring_xy, transform_line_xy

__all__ = [
    "OGCExtractorSettings",
    "ogc_extractor_settings",
    "extract_project_info",
    "extract_level_of_geometry",
    "extract_origin_mode",
    "extract_psets_basepoint",
    "ensure_feature_collection",
    "feature_identifier",
    "geojson_feature_properties",
    "iter_geojson_features",
    "parse_feature_linestring_path",
    "parse_feature_multilinestring_paths",
    "parse_feature_polygon_exterior_ring",
    "parse_feature_polygon_exterior_rings",
    "positions_to_xy_ring",
    "strip_closing_duplicate_xy",
    "transform_ring_xy",
    "transform_line_xy",
    "Ring",
    "PolygonRings",
    "MultiPolygon",
    "feature_geometry_type",
    "parse_feature_point",
    "parse_feature_for_all_polygon_rings",
    "transform_polygon_rings",
]
