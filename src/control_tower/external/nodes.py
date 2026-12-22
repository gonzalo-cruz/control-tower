"""Static Iberian node and road-corridor registry for external telemetry.

Coordinates and provinces mirror the synthetic two-echelon network in
``docs/01-project-spec.md`` (the v2.1 18-20 hub Iberian digital twin). The
registry stays in the external package so connectors can query real public
feeds without importing the synthetic generator, and a guardrail test keeps it
1:1 with ``NETWORK.terminals + NETWORK.hubs``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

NodeType = Literal["terminal", "hub"]
CountryCode = Literal["ES", "PT"]


@dataclass(frozen=True, slots=True)
class IberianNode:
    """A terminal or hub coordinate targeted by weather and marine queries."""

    node_id: str
    name: str
    city: str
    province: str
    province_id: str
    latitude: float
    longitude: float
    node_type: NodeType
    coastal: bool
    country: CountryCode = "ES"


@dataclass(frozen=True, slots=True)
class OsrmRouteSpec:
    """A directed truck corridor to query against the public OSRM router."""

    route_id: str
    source_node_id: str
    target_node_id: str
    corridor: str


IBERIAN_NODES: tuple[IberianNode, ...] = (
    # --- Spain: refineries/terminals and key ports -------------------------
    IberianNode(
        node_id="TERM-CAR",
        name="Terminal de Cartagena",
        city="Cartagena",
        province="Murcia",
        province_id="30",
        latitude=37.605,
        longitude=-0.986,
        node_type="terminal",
        coastal=True,
    ),
    IberianNode(
        node_id="TERM-TAR",
        name="Terminal de Tarragona",
        city="Tarragona",
        province="Tarragona",
        province_id="43",
        latitude=41.118,
        longitude=1.245,
        node_type="terminal",
        coastal=True,
    ),
    IberianNode(
        node_id="TERM-HUE",
        name="Terminal de Huelva",
        city="Huelva",
        province="Huelva",
        province_id="21",
        latitude=37.261,
        longitude=-6.944,
        node_type="terminal",
        coastal=True,
    ),
    IberianNode(
        node_id="TERM-PUE",
        name="Complejo de Puertollano",
        city="Puertollano",
        province="Ciudad Real",
        province_id="13",
        latitude=38.687,
        longitude=-4.107,
        node_type="terminal",
        coastal=False,
    ),
    IberianNode(
        node_id="TERM-BIL",
        name="Terminal de Bilbao",
        city="Bilbao",
        province="Bizkaia",
        province_id="48",
        latitude=43.263,
        longitude=-2.935,
        node_type="terminal",
        coastal=True,
    ),
    IberianNode(
        node_id="TERM-ALG",
        name="Refinería de Algeciras",
        city="Algeciras",
        province="Cádiz",
        province_id="11",
        latitude=36.140,
        longitude=-5.453,
        node_type="terminal",
        coastal=True,
    ),
    IberianNode(
        node_id="TERM-GIJ",
        name="Terminal de Gijón",
        city="Gijón",
        province="Asturias",
        province_id="33",
        latitude=43.535,
        longitude=-5.661,
        node_type="terminal",
        coastal=True,
    ),
    # --- Portugal: Sines, Lisboa, Porto ------------------------------------
    IberianNode(
        node_id="TERM-SIN",
        name="Refinería de Sines",
        city="Sines",
        province="Setúbal",
        province_id="PT-SET",
        latitude=37.956,
        longitude=-8.868,
        node_type="terminal",
        coastal=True,
        country="PT",
    ),
    IberianNode(
        node_id="TERM-POR",
        name="Terminal de Leixões-Porto",
        city="Matosinhos",
        province="Porto",
        province_id="PT-POR",
        latitude=41.185,
        longitude=-8.690,
        node_type="terminal",
        coastal=True,
        country="PT",
    ),
    # --- Spain: logistics hubs --------------------------------------------
    IberianNode(
        node_id="HUB-MAD",
        name="Hub Madrid-Coslada",
        city="Coslada",
        province="Madrid",
        province_id="28",
        latitude=40.423,
        longitude=-3.561,
        node_type="hub",
        coastal=False,
    ),
    IberianNode(
        node_id="HUB-VAL",
        name="Hub Valencia-Sagunto",
        city="Sagunto",
        province="Valencia",
        province_id="46",
        latitude=39.654,
        longitude=-0.228,
        node_type="hub",
        coastal=True,
    ),
    IberianNode(
        node_id="HUB-ZAR",
        name="Hub Zaragoza-Plaza",
        city="Zaragoza",
        province="Zaragoza",
        province_id="50",
        latitude=41.648,
        longitude=-0.889,
        node_type="hub",
        coastal=False,
    ),
    IberianNode(
        node_id="HUB-BAR",
        name="Hub Barcelona-Port",
        city="Barcelona",
        province="Barcelona",
        province_id="08",
        latitude=41.387,
        longitude=2.170,
        node_type="hub",
        coastal=True,
    ),
    IberianNode(
        node_id="HUB-SEV",
        name="Hub Sevilla-Guadalquivir",
        city="Sevilla",
        province="Sevilla",
        province_id="41",
        latitude=37.389,
        longitude=-5.984,
        node_type="hub",
        coastal=True,
    ),
    IberianNode(
        node_id="HUB-VLL",
        name="Hub Valladolid-Inland",
        city="Valladolid",
        province="Valladolid",
        province_id="47",
        latitude=41.652,
        longitude=-4.724,
        node_type="hub",
        coastal=False,
    ),
    IberianNode(
        node_id="HUB-BAD",
        name="Hub Badajoz-Extremadura",
        city="Badajoz",
        province="Badajoz",
        province_id="06",
        latitude=38.879,
        longitude=-6.970,
        node_type="hub",
        coastal=False,
    ),
    # --- Portugal: logistics hubs -----------------------------------------
    IberianNode(
        node_id="HUB-LIS",
        name="Hub Lisboa-Odivelas",
        city="Lisboa",
        province="Lisboa",
        province_id="PT-LIS",
        latitude=38.722,
        longitude=-9.139,
        node_type="hub",
        coastal=True,
        country="PT",
    ),
    IberianNode(
        node_id="HUB-POR",
        name="Hub Porto-Maia",
        city="Porto",
        province="Porto",
        province_id="PT-POR",
        latitude=41.157,
        longitude=-8.629,
        node_type="hub",
        coastal=True,
        country="PT",
    ),
)

NODE_BY_ID: dict[str, IberianNode] = {node.node_id: node for node in IBERIAN_NODES}
SPANISH_NODES: tuple[IberianNode, ...] = tuple(
    node for node in IBERIAN_NODES if node.country == "ES"
)

# Truck corridors from the synthetic network topology (every terminal->hub and
# hub<->hub TRUCK lane). Route ids follow ``ROUTE-<SRC>-<DST>`` so OSRM
# snapshot lookups stay deterministic across the 18-20 hub network.
OSRM_ROUTE_SPECS: tuple[OsrmRouteSpec, ...] = (
    OsrmRouteSpec("ROUTE-CAR-VAL", "TERM-CAR", "HUB-VAL", "A-30/AP-7"),
    OsrmRouteSpec("ROUTE-CAR-MAD", "TERM-CAR", "HUB-MAD", "A-30/A-4"),
    OsrmRouteSpec("ROUTE-TAR-ZAR", "TERM-TAR", "HUB-ZAR", "AP-2/AP-68"),
    OsrmRouteSpec("ROUTE-TAR-VAL", "TERM-TAR", "HUB-VAL", "AP-7"),
    OsrmRouteSpec("ROUTE-TAR-MAD", "TERM-TAR", "HUB-MAD", "A-2/AP-2"),
    OsrmRouteSpec("ROUTE-HUE-MAD", "TERM-HUE", "HUB-MAD", "A-66/A-5"),
    OsrmRouteSpec("ROUTE-PUE-MAD", "TERM-PUE", "HUB-MAD", "A-41/A-4"),
    OsrmRouteSpec("ROUTE-PUE-VAL", "TERM-PUE", "HUB-VAL", "A-43/AP-7"),
    OsrmRouteSpec("ROUTE-PUE-ZAR", "TERM-PUE", "HUB-ZAR", "A-43/AP-68"),
    OsrmRouteSpec("ROUTE-BIL-ZAR", "TERM-BIL", "HUB-ZAR", "AP-68"),
    OsrmRouteSpec("ROUTE-BIL-MAD", "TERM-BIL", "HUB-MAD", "AP-68/A-1"),
    OsrmRouteSpec("ROUTE-MAD-VAL", "HUB-MAD", "HUB-VAL", "A-3"),
    OsrmRouteSpec("ROUTE-VAL-MAD", "HUB-VAL", "HUB-MAD", "A-3"),
    OsrmRouteSpec("ROUTE-MAD-ZAR", "HUB-MAD", "HUB-ZAR", "A-2"),
    OsrmRouteSpec("ROUTE-ZAR-MAD", "HUB-ZAR", "HUB-MAD", "A-2"),
    OsrmRouteSpec("ROUTE-VAL-ZAR", "HUB-VAL", "HUB-ZAR", "A-23"),
    OsrmRouteSpec("ROUTE-ZAR-VAL", "HUB-ZAR", "HUB-VAL", "A-23"),
    OsrmRouteSpec("ROUTE-SIN-LIS", "TERM-SIN", "HUB-LIS", "A-2/IC1"),
    OsrmRouteSpec("ROUTE-SIN-SEV", "TERM-SIN", "HUB-SEV", "A-2/A-49"),
    OsrmRouteSpec("ROUTE-SIN-BAD", "TERM-SIN", "HUB-BAD", "A-6"),
    OsrmRouteSpec("ROUTE-POR-LIS", "TERM-POR", "HUB-LIS", "A-1"),
    OsrmRouteSpec("ROUTE-POR-POR", "TERM-POR", "HUB-POR", "A-28/IC1"),
    OsrmRouteSpec("ROUTE-ALG-SEV", "TERM-ALG", "HUB-SEV", "A-381/AP-4"),
    OsrmRouteSpec("ROUTE-ALG-BAD", "TERM-ALG", "HUB-BAD", "A-381/A-66"),
    OsrmRouteSpec("ROUTE-ALG-MAD", "TERM-ALG", "HUB-MAD", "A-4"),
    OsrmRouteSpec("ROUTE-GIJ-VLL", "TERM-GIJ", "HUB-VLL", "A-66/AP-66"),
    OsrmRouteSpec("ROUTE-TAR-BAR", "TERM-TAR", "HUB-BAR", "AP-7"),
    OsrmRouteSpec("ROUTE-HUE-SEV", "TERM-HUE", "HUB-SEV", "A-49"),
    OsrmRouteSpec("ROUTE-PUE-VLL", "TERM-PUE", "HUB-VLL", "A-41/A-62"),
    OsrmRouteSpec("ROUTE-PUE-BAD", "TERM-PUE", "HUB-BAD", "A-43/A-5"),
    OsrmRouteSpec("ROUTE-BIL-VLL", "TERM-BIL", "HUB-VLL", "AP-68/A-62"),
    OsrmRouteSpec("ROUTE-ZAR-BAR", "HUB-ZAR", "HUB-BAR", "AP-2/AP-7"),
    OsrmRouteSpec("ROUTE-BAR-ZAR", "HUB-BAR", "HUB-ZAR", "AP-2/AP-7"),
    OsrmRouteSpec("ROUTE-MAD-VLL", "HUB-MAD", "HUB-VLL", "A-6/A-62"),
    OsrmRouteSpec("ROUTE-VLL-MAD", "HUB-VLL", "HUB-MAD", "A-6/A-62"),
    OsrmRouteSpec("ROUTE-VLL-POR", "HUB-VLL", "HUB-POR", "A-62/A-1"),
    OsrmRouteSpec("ROUTE-POR-VLL", "HUB-POR", "HUB-VLL", "A-62/A-1"),
    OsrmRouteSpec("ROUTE-MAD-BAD", "HUB-MAD", "HUB-BAD", "A-5/A-6"),
    OsrmRouteSpec("ROUTE-BAD-MAD", "HUB-BAD", "HUB-MAD", "A-5/A-6"),
    OsrmRouteSpec("ROUTE-BAD-SEV", "HUB-BAD", "HUB-SEV", "A-66/SE-30"),
    OsrmRouteSpec("ROUTE-SEV-BAD", "HUB-SEV", "HUB-BAD", "A-66/SE-30"),
    OsrmRouteSpec("ROUTE-SEV-LIS", "HUB-SEV", "HUB-LIS", "A-49/A-2"),
    OsrmRouteSpec("ROUTE-LIS-SEV", "HUB-LIS", "HUB-SEV", "A-49/A-2"),
    OsrmRouteSpec("ROUTE-LIS-POR", "HUB-LIS", "HUB-POR", "A-1"),
    OsrmRouteSpec("ROUTE-HPOR-HLIS", "HUB-POR", "HUB-LIS", "A-1"),
)

__all__ = [
    "IBERIAN_NODES",
    "NODE_BY_ID",
    "OSRM_ROUTE_SPECS",
    "SPANISH_NODES",
    "CountryCode",
    "IberianNode",
    "NodeType",
    "OsrmRouteSpec",
]
