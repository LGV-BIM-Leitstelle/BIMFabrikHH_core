import logging
from typing import Any, Dict, List, Optional, Tuple, get_args

from BIMFabrikHH_core.data_models.pydantic_georeferencing import OriginMode

from .config import ogc_extractor_settings

logger = logging.getLogger(__name__)


def extract_project_info(containers: List[Any]) -> Tuple[str, str, str]:
    """
    Extract project name, site name, and building name from containers.

    Args:
        containers: List of container objects with project info.

    Returns:
        tuple[str, str, str]: (project_name, site_name, building_name)
    """
    project_name = ogc_extractor_settings.DEFAULT_PROJECT_NAME
    site_name = ogc_extractor_settings.DEFAULT_SITE_NAME
    building_name = ogc_extractor_settings.DEFAULT_BUILDING_NAME

    for container in containers or []:
        if container.containerId == ogc_extractor_settings.PROJECT_INFO_CONTAINER_ID and container.components:
            for component in container.components.values():
                if component.title == ogc_extractor_settings.PROJECT_NAME_TITLE and component.value:
                    project_name = component.value
                elif component.title == ogc_extractor_settings.SITE_NAME_TITLE and component.value:
                    site_name = component.value
                elif component.title == ogc_extractor_settings.BUILDING_NAME_TITLE and component.value:
                    building_name = component.value

    return project_name, site_name, building_name


def extract_level_of_geometry(containers: List[Any], default: Optional[int] = None) -> int:
    """
    Extract the level of geometry from containers.

    Args:
        containers: List of container objects with geometry info.
        default: Value to return when no container carries a level. Lets a
            caller tell "absent" apart from an explicit LoD 1, which the
            configured fallback cannot express.

    Returns:
        int: level_of_geom (default_data 1 if not found)
    """
    level_of_geom = ogc_extractor_settings.DEFAULT_LEVEL_OF_GEOMETRY if default is None else default

    for container in containers or []:
        if container.containerId == ogc_extractor_settings.LEVEL_OF_GEOMETRY_CONTAINER_ID:
            component = container.components.get(ogc_extractor_settings.LEVEL_OF_GEOMETRY_COMPONENT_KEY)
            if component and component.value is not None:
                level_of_geom = component.value

    return level_of_geom


def extract_origin_mode(containers: List[Any], default: OriginMode = "absolute") -> OriginMode:
    """
    Extract the origin_mode from the slider of the "origin_mode" container.

    The slider value 1 / 2 / 3 is the position in ``OriginMode``: absolute,
    map_conversion, site.

    Args:
        containers: List of container objects.
        default: Value to return when no container carries a slider value.

    Returns:
        OriginMode: absolute, map_conversion or site

    Raises:
        ValueError: The slider value is not 1, 2 or 3.
    """
    modes = get_args(OriginMode)
    origin_mode = default

    for container in containers or []:
        if container.containerId == ogc_extractor_settings.ORIGIN_MODE_CONTAINER_ID and container.components:
            component = container.components.get(ogc_extractor_settings.ORIGIN_MODE_COMPONENT_KEY)
            if component and component.value is not None:
                if str(component.value) not in {str(index) for index in range(1, len(modes) + 1)}:
                    raise ValueError(f"origin_mode slider value must be 1 to {len(modes)}, got {component.value!r}")
                origin_mode = modes[int(component.value) - 1]

    return origin_mode


def extract_psets_basepoint(containers: List[Any]) -> Dict[str, Dict[str, Any]]:
    """
    Extract property sets for the base point from containers.

    Args:
        containers: List of container objects with property set info.

    Returns:
        dict: Dictionary of property set groups for the base point.
    """
    pset_groups = {}
    for container in containers:
        if container.containerId.startswith(ogc_extractor_settings.PSET_CONTAINER_PREFIX):
            pset_data = {}
            for comp_key, comp_val in container.components.items():
                pset_data[comp_val.title] = comp_val.value
            pset_groups[container.containerId] = pset_data
            # Debug logging for Pset_Hyperlink
            if container.containerId == "Pset_Hyperlink":
                logger.info(f"DEBUG: Pset_Hyperlink extracted data: {pset_data}")
                logger.info(f"DEBUG: Number of fields: {len(pset_data)}")
                logger.info(f"DEBUG: Keys: {list(pset_data.keys())}")
    return pset_groups
