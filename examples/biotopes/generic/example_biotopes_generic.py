"""Generic Biotopes example (offline GeoJSON fixtures).

Loads the Hamburg OGC API FeatureCollections with **EPSG:25832**
``response_OGC_flaechenhafte_biotope_nicht_geschuetzt.json``,
``response_OGC_flaechenhafte_biotope_geschuetzt.json``,
``response_OGC_linenhafte_biotope_nicht_geschuetzt.json``,
``response_OGC_linienhafte_biotope_geschuetzt.json``,
``response_OGC_punkthafte_biotope_nicht_geschuetzt.json``,
``response_OGC_punkthafte_biotope_geschuetzt.json``
(files have to be placed next to this script) and writes
``example_biotopes_generic_combined_model_<epsg>_<mode>.ifc``per mode in ``ORIGIN_MODES``
 with biotopes as 30 m ``IfcBuildingElementProxy`` volumes standing on ``z = 0``.

In the IFC results, area biotopes are represented as filled polygons,
line biotopes have a thickness of record.breite_lineares_objekt (or 2 m if None)
and point biotopes are represented as 5m x 5m boxes centred on the point, all with
geometry in metres of that CRS.
``"absolute"`` keeps map coordinates; ``"map_conversion"`` and ``"site"`` write local
coordinates with the Nullpunktobjekt (bbox lower-left) at 0 / 0 / 0 and its position in
the IfcMapConversion or the IfcSite placement, so all files of one code overlay.

API references:
https://api.hamburg.de/datasets/v1/biotopkataster/api?f=html
"""

from __future__ import annotations

import subprocess
import sys
import time
from itertools import product
from pathlib import Path

from ifcopenshell.ifcopenshell_wrapper import collection

from BIMFabrikHH_core import BoundingBoxParams, Component, Container, RequestParams
from BIMFabrikHH_core.apps.biotopes.generic import BiotopesGenericApp, load_biotope_records
from BIMFabrikHH_core.config import get_logger, setup_logging

logger = get_logger()

# Jenischpark (Hamburg Othmarschen), one of the few areas with all three biotope types, both protected and unprotected, in the same bounding box.
_EXAMPLE_BBOX = BoundingBoxParams(min_x=9.8647, min_y=53.5460, max_x=9.8789, max_y=53.5550)

# CRS of the fixture coordinates (``crs=`` of the OGC request).
SOURCE_EPSG = 25832
# ETRS89 / UTM zone 32N and ETRS89 / Gauss-Krueger zone 3 (Hamburg).
OUTPUT_EPSGS = (25832, 10285)
ORIGIN_MODES = ("absolute", "map_conversion", "site")

EXAMPLES = [
    ("response_OGC_flaechenhafte_biotope_nicht_geschuetzt.json", False),
    ("response_OGC_flaechenhafte_biotope_geschuetzt.json", True),
    ("response_OGC_linenhafte_biotope_nicht_geschuetzt.json", False),  # typo in OGC API collection name
    ("response_OGC_linienhafte_biotope_geschuetzt.json", True),
    ("response_OGC_punkthafte_biotope_nicht_geschuetzt.json", False),
    ("response_OGC_punkthafte_biotope_geschuetzt.json", True),
]


def url_for_fixture(fixture_name: str) -> str:
    """Return the OGC API Feature URL that would have been used to fetch the given fixture."""

    collection_name = fixture_name.removeprefix("response_OGC_").removesuffix(".json")
    return f"https://api.hamburg.de/datasets/v1/biotopkataster/collections/{collection_name}/items?f=html"


def main() -> None:
    examples_dir = Path(__file__).resolve().parent

    records = []
    for fixture_name, is_protected in EXAMPLES:
        input_file = examples_dir / fixture_name
        if not input_file.is_file():
            logger.error(
                "Fixture missing: %s — place the OGC FeatureCollection JSON files next to this example.",
                input_file,
                extra={"debug_category": "error"},
            )
            sys.exit(1)

        fixture_records = load_biotope_records(
            input_file, is_protected=is_protected, url_source=url_for_fixture(fixture_name)
        )

        if not fixture_records:
            logger.error(
                "No records parsed from input JSON file %s",
                input_file,
                extra={"debug_category": "error"},
            )
            sys.exit(1)

        records.extend(fixture_records)
        logger.info("Loaded %d biotope feature(s) from %s", len(fixture_records), input_file)

    logger.info("In total: found %d biotopes in the bounding box", len(records))

    container = Container(
        containerTitle="Biotope_Container",
        containerId="biotope_standard",
        components={
            "description": Component(
                title="Description",
                value="Hamburg Biotopkataster (OGC API)",
            ),
            "type": Component(
                title="Model Type",
                value="Extruded Biotopes as IfcBuildingElementProxy",
            ),
        },
    )

    for output_epsg, origin_mode in product(OUTPUT_EPSGS, ORIGIN_MODES):
        request_body = RequestParams(
            bbox=_EXAMPLE_BBOX,
            containers=[container],
            source_epsg=SOURCE_EPSG,
            output_epsg=output_epsg,
            origin_mode=origin_mode,
        )

        origin_suffix = "" if origin_mode == "absolute" else f"_{origin_mode}"
        output_file = examples_dir / f"example_biotopes_generic_combined_model_{output_epsg}{origin_suffix}.ifc"

        logger.info("Building → %s", output_file.name)

        start = time.perf_counter()

        result = BiotopesGenericApp.build_ifc(
            records,
            request_params=request_body,
            output_path=output_file,
        )

        elapsed = time.perf_counter() - start

        if not result:
            logger.error("IFC build failed", extra={"debug_category": "error"})
            sys.exit(1)

        logger.info("TIMING Biotopes EPSG:%d %s: %.3f s → %s", output_epsg, origin_mode, elapsed, result.name)
        logger.info(
            "OK → %s\n%s",
            result.name,
            result.parent,
            extra={"debug_category": "success"},
        )

        subprocess.run(
            [
                sys.executable,
                "-m",
                "ifcopenshell.validate",
                "--rules",
                str(result),
            ],
            check=True,
        )


if __name__ == "__main__":
    setup_logging()
    main()
