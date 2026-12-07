"""Generic Wasserschutzgebiete example (offline GeoJSON fixture).

Loads ``response_OGC_wasserschutzgebiete_generic.json`` next to this script (saved
Hamburg OGC API FeatureCollection in **EPSG:25832** polygon coordinates; no live HTTP)
and writes ``example_wasserschutzgebiete_generic_<epsg>[_<mode>].ifc`` per code in
``OUTPUT_EPSGS`` and mode in ``ORIGIN_MODES`` with geometry in metres of that CRS.
``"absolute"`` keeps map coordinates; ``"map_conversion"`` and ``"site"`` write local
coordinates with the Nullpunktobjekt (bbox lower-left) at 0 / 0 / 0 and its position in
the IfcMapConversion or the IfcSite placement, so all files of one code overlay.

API reference: `Wasserschutzgebiete Hamburg <https://api.hamburg.de/datasets/v1/wasserschutzgebiete/api?f=html>`_.
"""

from __future__ import annotations

import subprocess
import sys
from itertools import product
from pathlib import Path

from BIMFabrikHH_core import BoundingBoxParams, Component, Container, RequestParams
from BIMFabrikHH_core.apps.wasserschutzgebiete.generic import (
    WasserschutzgebieteGenericApp,
    load_wasserschutzgebiete_records,
)
from BIMFabrikHH_core.config import get_logger, setup_logging

logger = get_logger()

_FIXTURE_NAME = "response_OGC_wasserschutzgebiete_generic.json"
# WGS84 extent of the first feature; its lower-left is the Nullpunkt.
_EXAMPLE_BBOX = BoundingBoxParams(min_x=10.0976, min_y=53.5386, max_x=10.1349, max_y=53.5605)
# CRS of the fixture coordinates.
SOURCE_EPSG = 25832
# ETRS89 / UTM zone 32N and ETRS89 / Gauss-Krueger zone 3 (Hamburg).
OUTPUT_EPSGS = (25832, 10285)
ORIGIN_MODES = ("absolute", "map_conversion", "site")


def main() -> None:
    here = Path(__file__).resolve()
    fixture = here.parent / _FIXTURE_NAME
    if not fixture.is_file():
        logger.error(
            "Fixture missing: %s — place the OGC FeatureCollection JSON next to this example.",
            fixture,
            extra={"debug_category": "error"},
        )
        sys.exit(1)

    records = load_wasserschutzgebiete_records(fixture)
    logger.info("Loaded %d Wasserschutzgebiet feature(s) from fixture", len(records))
    records = records[:1]
    if not records:
        logger.error("No records after slice", extra={"debug_category": "error"})
        sys.exit(1)
    logger.info("Using first feature only → %d record(s) for IFC", len(records))

    container = Container(
        containerTitle="Wasserschutzgebiete_Container",
        containerId="wasserschutzgebiete_standard",
        components={
            "description": Component(title="Description", value="Hamburg Wasserschutzgebiete (OGC API)"),
            "type": Component(title="Model Type", value="Extruded Schutzzonen"),
        },
    )
    for epsg, mode in product(OUTPUT_EPSGS, ORIGIN_MODES):
        request_body = RequestParams(
            bbox=_EXAMPLE_BBOX, containers=[container], source_epsg=SOURCE_EPSG, output_epsg=epsg, origin_mode=mode
        )
        suffix = "" if mode == "absolute" else f"_{mode}"
        output_file = here.parent / f"example_wasserschutzgebiete_generic_{epsg}{suffix}.ifc"

        logger.info("Building → %s", output_file.name)
        result = WasserschutzgebieteGenericApp.build_ifc(
            records,
            request_params=request_body,
            output_path=output_file,
        )
        if not result:
            logger.error("IFC build failed", extra={"debug_category": "error"})
            sys.exit(1)
        logger.info(
            "OK → %s\n%s",
            result.name,
            result.parent,
            extra={"debug_category": "success"},
        )
        subprocess.run(
            [sys.executable, "-m", "ifcopenshell.validate", "--rules", str(result)],
            check=True,
        )


if __name__ == "__main__":
    setup_logging()
    main()
