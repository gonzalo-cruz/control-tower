"""Static Iberian node and road-corridor registry for external telemetry.

Coordinates and provinces mirror the synthetic two-echelon network in
``docs/01-project-spec.md``. Keeping this small registry in the external
package lets the connectors query real public feeds without depending on the
synthetic generator module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

NodeType = Literal["terminal", "hub"]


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


@dataclass(frozen=True, slots=True)
class OsrmRouteSpec:
    """A directed truck corridor to query against the public OSRM router."""

    route_id: str
    source_node_id: str
    target_node_id: str
    corridor: str


IBERIAN_NODES: tuple[IberianNode, ...] = (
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
        name="Terminal de Puertollano",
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
)

NODE_BY_ID: dict[str, IberianNode] = {node.node_id: node for node in IBERIAN_NODES}

# Truck corridors from the synthetic network topology. The list covers every
# named motorway referenced by D14 (AP-7, A-3, A-4, A-2, AP-68) and both
# directions of the bidirectional hub-to-hub balancing lanes.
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
)
