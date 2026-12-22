"""Synthetic two-echelon Iberian petrochemical supply network (D11, D16).

The topology is 100% synthetic (fictional customers and contract figures) but
grounded in real Iberian geography: five refining/petrochemical terminals feed
three inland or port logistics hubs, which in turn serve eighteen B2B customers.

Design intent ("theatre" resilience):

* **Cartagena-Tarragona coastal ring:** Cartagena and Tarragona are linked by
  ``SEA`` cabotage and both feed Valencia by truck, rail and sea, so a
  Mediterranean storm leaves slow but non-zero alternatives.
* **Puertollano strategic pivot:** the inland plant is the only terminal with
  direct truck/rail lanes to Madrid and Valencia plus a truck lane to Zaragoza.
* **Ebro corridor:** Tarragona, Bilbao and Puertollano converge on Zaragoza,
  giving the north-east a rail-heavy low-carbon backbone.
* **Atlantic lifeline:** Huelva reaches Madrid by truck/rail and Valencia via a
  long Atlantic-Mediterranean sea lane; its Huelva-Bilbao sea lane closes the
  Atlantic loop.
* **Dual-homed VIP customers:** every ``VIP`` customer has primary and backup
  lanes from two different hubs, so single-hub or single-terminal outages still
  leave a non-trivial alternate route while the step-function furnace-restart
  cliff makes the timing margin the scarce resource.

All lane distances, transit times, capacities, costs and baseline emission
factors are seeded synthetic constants. Real public telemetry (MITECO diesel,
OSRM geometry, Open-Meteo marine, DGT traffic, REData grid carbon) enriches
these baselines later in the Gold layer.
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

NodeType = Literal["terminal", "hub", "customer"]
CustomerTier = Literal["VIP", "STANDARD", "SPOT"]
TransportMode = Literal["TRUCK", "RAIL", "SEA"]

IBERIA_LAT_BOUNDS: tuple[float, float] = (35.0, 44.5)
IBERIA_LON_BOUNDS: tuple[float, float] = (-10.0, 5.0)

# Railway lane minimum-lot contract threshold (S2 / CTR-TRANSIBERIA Clause 3.4).
RAIL_MIN_LOT_TONNES = 60.0

# Synthetic baseline cost and Scope 3 factors; the Gold layer replaces or
# enriches these with MITECO diesel and REData grid carbon telemetry.
MODE_COST_EUR_PER_T_KM: dict[TransportMode, float] = {
    "TRUCK": 0.095,
    "RAIL": 0.048,
    "SEA": 0.024,
}
MODE_HANDLING_EUR_PER_T: dict[TransportMode, float] = {
    "TRUCK": 35.0,
    "RAIL": 18.0,
    "SEA": 22.0,
}
MODE_CO2_KG_PER_T_KM: dict[TransportMode, float] = {
    "TRUCK": 0.105,
    "RAIL": 0.028,
    "SEA": 0.016,
}

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class Terminal(BaseModel):
    """Industrial terminal or refinery plant feeding the two-echelon network."""

    model_config = _FROZEN

    node_id: str = Field(pattern=r"^TERM-[A-Z]{3}$")
    name: str
    city: str
    province: str
    latitude: float = Field(ge=IBERIA_LAT_BOUNDS[0], le=IBERIA_LAT_BOUNDS[1])
    longitude: float = Field(ge=IBERIA_LON_BOUNDS[0], le=IBERIA_LON_BOUNDS[1])
    node_type: Literal["terminal"] = "terminal"


class Hub(BaseModel):
    """Regional logistics hub buffering terminal supply for B2B customers."""

    model_config = _FROZEN

    node_id: str = Field(pattern=r"^HUB-[A-Z]{3}$")
    name: str
    city: str
    province: str
    latitude: float = Field(ge=IBERIA_LAT_BOUNDS[0], le=IBERIA_LAT_BOUNDS[1])
    longitude: float = Field(ge=IBERIA_LON_BOUNDS[0], le=IBERIA_LON_BOUNDS[1])
    node_type: Literal["hub"] = "hub"


class Customer(BaseModel):
    """B2B industrial customer with contractual SLA and stoppage-cliff terms."""

    model_config = _FROZEN

    node_id: str = Field(pattern=r"^CUST-[A-Z0-9-]+$")
    name: str
    city: str
    province: str
    latitude: float = Field(ge=IBERIA_LAT_BOUNDS[0], le=IBERIA_LAT_BOUNDS[1])
    longitude: float = Field(ge=IBERIA_LON_BOUNDS[0], le=IBERIA_LON_BOUNDS[1])
    tier: CustomerTier
    sla_penalty_eur_per_hour: float = Field(ge=0.0)
    stoppage_cliff_eur: float = Field(ge=0.0)
    stoppage_threshold_hours: int = Field(gt=0)
    served_sku_ids: tuple[str, ...]
    nominal_daily_demand_t: float = Field(gt=0.0)
    node_type: Literal["customer"] = "customer"

    @property
    def customer_id(self) -> str:
        """Alias matching the ``erp.customers.customer_id`` column."""
        return self.node_id

    @model_validator(mode="after")
    def _validate_commercial_terms(self) -> Self:
        if len(set(self.served_sku_ids)) != len(self.served_sku_ids):
            raise ValueError(f"{self.node_id} has duplicate served SKUs")
        if not self.served_sku_ids:
            raise ValueError(f"{self.node_id} must serve at least one SKU")
        if self.tier == "VIP":
            if not 1500.0 <= self.sla_penalty_eur_per_hour <= 4500.0:
                raise ValueError(f"{self.node_id} VIP SLA outside 1,500-4,500 EUR/h")
            if not 55_000.0 <= self.stoppage_cliff_eur <= 95_000.0:
                raise ValueError(f"{self.node_id} VIP cliff outside 55k-95k EUR")
            if not 24 <= self.stoppage_threshold_hours <= 36:
                raise ValueError(f"{self.node_id} VIP cliff threshold outside 24-36 h")
        else:
            if self.stoppage_cliff_eur != 0.0:
                raise ValueError(
                    f"Non-VIP customer {self.node_id} must not carry a cliff"
                )
            if self.tier == "SPOT" and self.sla_penalty_eur_per_hour != 0.0:
                raise ValueError(
                    f"SPOT customer {self.node_id} must have zero committed SLA"
                )
        return self


class Sku(BaseModel):
    """Industrial SKU catalogue entry with ADR hazard and co-load metadata."""

    model_config = _FROZEN

    sku_id: str = Field(pattern=r"^[A-Z0-9-]+$")
    name: str
    category: str
    food_grade: bool
    hazardous: bool
    adr_class: int | None = Field(default=None, ge=1, le=9)
    adr_un_number: int | None = Field(default=None, ge=1000, le=9999)
    packing_group: Literal["I", "II", "III"] | None = None
    flash_point_c: float | None = None
    incompatible_sku_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_hazard_profile(self) -> Self:
        if self.hazardous:
            if self.adr_class is None or self.adr_un_number is None:
                raise ValueError(f"Hazardous SKU {self.sku_id} needs ADR class and UN")
            if self.packing_group is None:
                raise ValueError(f"Hazardous SKU {self.sku_id} needs a packing group")
        elif any(
            value is not None
            for value in (
                self.adr_class,
                self.adr_un_number,
                self.packing_group,
                self.flash_point_c,
            )
        ):
            raise ValueError(f"Non-hazardous SKU {self.sku_id} carries ADR fields")
        if self.food_grade and self.hazardous:
            raise ValueError(f"SKU {self.sku_id} cannot be both food-grade and ADR")
        return self


class NetworkEdge(BaseModel):
    """Directed multimodal corridor between two network nodes."""

    model_config = _FROZEN

    edge_id: str = Field(pattern=r"^EDGE-[A-Z0-9-]+$")
    source_node_id: str
    target_node_id: str
    mode: TransportMode
    corridor: str
    distance_km: float = Field(gt=0.0)
    transit_hours: float = Field(gt=0.0)
    capacity_t_per_day: float = Field(gt=0.0)
    cost_eur_per_tonne: float = Field(ge=0.0)
    co2_kg_per_tonne: float = Field(ge=0.0)
    min_lot_tonnes: float | None = Field(default=None, gt=0.0)

    @model_validator(mode="after")
    def _validate_lane_terms(self) -> Self:
        if self.source_node_id == self.target_node_id:
            raise ValueError(f"Self-loop edge {self.edge_id} is not allowed")
        if self.mode == "RAIL" and self.min_lot_tonnes is None:
            raise ValueError(f"RAIL edge {self.edge_id} requires a minimum lot")
        if self.mode != "RAIL" and self.min_lot_tonnes is not None:
            raise ValueError(f"Only RAIL edges carry a minimum lot: {self.edge_id}")
        return self


class IberianNetwork(BaseModel):
    """Validated two-echelon network model consumed by seeders and solvers."""

    model_config = _FROZEN

    terminals: tuple[Terminal, ...]
    hubs: tuple[Hub, ...]
    customers: tuple[Customer, ...]
    skus: tuple[Sku, ...]
    edges: tuple[NetworkEdge, ...]

    @property
    def nodes(self) -> tuple[Terminal | Hub | Customer, ...]:
        """All network nodes ordered terminals, hubs, then customers."""
        return (*self.terminals, *self.hubs, *self.customers)

    @property
    def node_by_id(self) -> dict[str, Terminal | Hub | Customer]:
        """Lookup map from node identifier to the node model."""
        return {node.node_id: node for node in self.nodes}

    @property
    def sku_by_id(self) -> dict[str, Sku]:
        """Lookup map from SKU identifier to the SKU model."""
        return {sku.sku_id: sku for sku in self.skus}

    @property
    def edge_by_id(self) -> dict[str, NetworkEdge]:
        """Lookup map from edge identifier to the edge model."""
        return {edge.edge_id: edge for edge in self.edges}

    @property
    def vip_customers(self) -> tuple[Customer, ...]:
        """Customers carrying VIP SLA and furnace-restart cliffs."""
        return tuple(c for c in self.customers if c.tier == "VIP")

    def outgoing_edges(self, node_id: str) -> tuple[NetworkEdge, ...]:
        """Return directed edges leaving ``node_id``."""
        return tuple(e for e in self.edges if e.source_node_id == node_id)

    def incoming_edges(self, node_id: str) -> tuple[NetworkEdge, ...]:
        """Return directed edges entering ``node_id``."""
        return tuple(e for e in self.edges if e.target_node_id == node_id)

    def undirected_neighbors(self) -> dict[str, tuple[str, ...]]:
        """Return undirected adjacency for connectivity analysis."""
        neighbours: dict[str, set[str]] = {node.node_id: set() for node in self.nodes}
        for edge in self.edges:
            neighbours[edge.source_node_id].add(edge.target_node_id)
            neighbours[edge.target_node_id].add(edge.source_node_id)
        return {node_id: tuple(sorted(peers)) for node_id, peers in neighbours.items()}

    @model_validator(mode="after")
    def _validate_topology(self) -> Self:
        hub_count = len(self.terminals) + len(self.hubs)
        if not 18 <= hub_count <= 20:
            raise ValueError(
                f"Iberian network requires 18-20 hubs (D22 cap), got {hub_count}"
            )
        if len(self.terminals) < 6 or len(self.hubs) < 6:
            raise ValueError(
                "Network requires at least 6 terminals and 6 logistics hubs"
            )
        if not 35 <= len(self.customers) <= 40:
            raise ValueError(
                f"Network requires 35-40 customers, got {len(self.customers)}"
            )
        if len(self.skus) != 4:
            raise ValueError("Network requires exactly 4 SKUs")

        node_ids = [node.node_id for node in self.nodes]
        node_id_set = set(node_ids)
        if len(node_id_set) != len(node_ids):
            raise ValueError("Duplicate node identifiers in network")

        tier_counts = {
            tier: sum(1 for c in self.customers if c.tier == tier)
            for tier in ("VIP", "STANDARD", "SPOT")
        }
        if tier_counts["VIP"] < 5 or tier_counts["STANDARD"] < 8:
            raise ValueError(f"Unexpected customer tier mix: {tier_counts}")
        if tier_counts["SPOT"] < 5:
            raise ValueError(f"Unexpected customer tier mix: {tier_counts}")

        sku_ids = [sku.sku_id for sku in self.skus]
        sku_id_set = set(sku_ids)
        if len(sku_id_set) != len(sku_ids):
            raise ValueError("Duplicate SKU identifiers in network")
        for sku in self.skus:
            for other in sku.incompatible_sku_ids:
                if other not in sku_id_set:
                    raise ValueError(f"{sku.sku_id} references unknown SKU {other}")
                reciprocal = self.sku_by_id[other]
                if sku.sku_id not in reciprocal.incompatible_sku_ids:
                    raise ValueError(f"Incompatibility {sku.sku_id}/{other} asymmetric")
            if sku.sku_id in sku.incompatible_sku_ids:
                raise ValueError(f"SKU {sku.sku_id} cannot be self-incompatible")

        for customer in self.customers:
            served = set(customer.served_sku_ids)
            unknown = served - sku_id_set
            if unknown:
                raise ValueError(f"{customer.node_id} serves unknown SKUs {unknown}")
            for sku_id in served:
                conflict = served & set(self.sku_by_id[sku_id].incompatible_sku_ids)
                if conflict:
                    raise ValueError(
                        f"{customer.node_id} serves incompatible SKUs "
                        f"{sku_id}/{sorted(conflict)}"
                    )

        edge_ids = [edge.edge_id for edge in self.edges]
        if len(set(edge_ids)) != len(edge_ids):
            raise ValueError("Duplicate edge identifiers in network")
        lane_keys = [
            (edge.source_node_id, edge.target_node_id, edge.mode) for edge in self.edges
        ]
        if len(set(lane_keys)) != len(lane_keys):
            raise ValueError("Duplicate (source, target, mode) lanes in network")

        node_types = {node.node_id: node.node_type for node in self.nodes}
        for edge in self.edges:
            if edge.source_node_id not in node_id_set:
                raise ValueError(f"{edge.edge_id} has unknown source")
            if edge.target_node_id not in node_id_set:
                raise ValueError(f"{edge.edge_id} has unknown target")
            source_type = node_types[edge.source_node_id]
            target_type = node_types[edge.target_node_id]
            if source_type == "customer":
                raise ValueError(f"Customer cannot be a source: {edge.edge_id}")
            if source_type == "terminal" and target_type == "customer":
                raise ValueError(
                    "Two-echelon network forbids a terminal->customer lane: "
                    f"{edge.edge_id}"
                )
            if target_type == "terminal" and not (
                source_type == "terminal" and edge.mode == "SEA"
            ):
                raise ValueError(
                    f"Only SEA coastal cabotage may target a terminal: {edge.edge_id}"
                )

        for hub in self.hubs:
            terminal_sources = {
                edge.source_node_id
                for edge in self.incoming_edges(hub.node_id)
                if node_types[edge.source_node_id] == "terminal"
            }
            if len(terminal_sources) < 2:
                raise ValueError(
                    f"Hub {hub.node_id} needs lanes from >=2 distinct terminals"
                )

        for customer in self.customers:
            inbound = self.incoming_edges(customer.node_id)
            if not inbound:
                raise ValueError(f"Customer {customer.node_id} has no inbound lane")
            if customer.tier == "VIP":
                source_hubs = {
                    edge.source_node_id
                    for edge in inbound
                    if node_types[edge.source_node_id] == "hub"
                }
                if len(source_hubs) < 2:
                    raise ValueError(
                        f"VIP {customer.node_id} needs lanes from >=2 distinct hubs"
                    )

        self._assert_directed_reachability()
        return self

    def _assert_directed_reachability(self) -> None:
        for terminal in self.terminals:
            if not self.outgoing_edges(terminal.node_id):
                raise ValueError(f"Terminal {terminal.node_id} has no outbound lanes")

        adjacency = self.undirected_neighbors()
        start = self.nodes[0].node_id
        connected = {start}
        stack = [start]
        while stack:
            current = stack.pop()
            for peer in adjacency[current]:
                if peer not in connected:
                    connected.add(peer)
                    stack.append(peer)
        disconnected = set(self.node_by_id) - connected
        if disconnected:
            raise ValueError(f"Network graph is disconnected: {sorted(disconnected)}")

        terminal_ids = {terminal.node_id for terminal in self.terminals}
        visited = set(terminal_ids)
        frontier = list(terminal_ids)
        while frontier:
            current = frontier.pop()
            for edge in self.outgoing_edges(current):
                if edge.target_node_id not in visited:
                    visited.add(edge.target_node_id)
                    frontier.append(edge.target_node_id)
        missing = {node.node_id for node in self.nodes} - visited
        if missing:
            raise ValueError(f"Nodes unreachable from terminals: {sorted(missing)}")


def _edge_id(source_node_id: str, target_node_id: str, mode: TransportMode) -> str:
    return f"EDGE-{source_node_id}-{target_node_id}-{mode}"


def _lane(
    source_node_id: str,
    target_node_id: str,
    mode: TransportMode,
    distance_km: float,
    transit_hours: float,
    capacity_t_per_day: float,
    corridor: str,
) -> NetworkEdge:
    """Create one edge with deterministic synthetic cost and Scope 3 baselines."""
    cost = round(
        MODE_HANDLING_EUR_PER_T[mode] + distance_km * MODE_COST_EUR_PER_T_KM[mode], 2
    )
    co2 = round(distance_km * MODE_CO2_KG_PER_T_KM[mode], 2)
    return NetworkEdge(
        edge_id=_edge_id(source_node_id, target_node_id, mode),
        source_node_id=source_node_id,
        target_node_id=target_node_id,
        mode=mode,
        corridor=corridor,
        distance_km=distance_km,
        transit_hours=transit_hours,
        capacity_t_per_day=capacity_t_per_day,
        cost_eur_per_tonne=cost,
        co2_kg_per_tonne=co2,
        min_lot_tonnes=RAIL_MIN_LOT_TONNES if mode == "RAIL" else None,
    )


def _build_terminals() -> tuple[Terminal, ...]:
    return (
        Terminal(
            node_id="TERM-CAR",
            name="Terminal de Cartagena",
            city="Cartagena",
            province="Murcia",
            latitude=37.605,
            longitude=-0.986,
        ),
        Terminal(
            node_id="TERM-TAR",
            name="Terminal de Tarragona",
            city="Tarragona",
            province="Tarragona",
            latitude=41.118,
            longitude=1.245,
        ),
        Terminal(
            node_id="TERM-HUE",
            name="Terminal de Huelva",
            city="Huelva",
            province="Huelva",
            latitude=37.261,
            longitude=-6.944,
        ),
        Terminal(
            node_id="TERM-PUE",
            name="Complejo de Puertollano",
            city="Puertollano",
            province="Ciudad Real",
            latitude=38.687,
            longitude=-4.107,
        ),
        Terminal(
            node_id="TERM-BIL",
            name="Terminal de Bilbao",
            city="Bilbao",
            province="Bizkaia",
            latitude=43.263,
            longitude=-2.935,
        ),
        Terminal(
            node_id="TERM-SIN",
            name="Refinería de Sines",
            city="Sines",
            province="Setúbal",
            latitude=37.956,
            longitude=-8.868,
        ),
        Terminal(
            node_id="TERM-POR",
            name="Terminal de Leixões-Porto",
            city="Matosinhos",
            province="Porto",
            latitude=41.185,
            longitude=-8.690,
        ),
        Terminal(
            node_id="TERM-ALG",
            name="Refinería de Algeciras",
            city="Algeciras",
            province="Cádiz",
            latitude=36.140,
            longitude=-5.453,
        ),
        Terminal(
            node_id="TERM-GIJ",
            name="Terminal de Gijón",
            city="Gijón",
            province="Asturias",
            latitude=43.535,
            longitude=-5.661,
        ),
    )


def _build_hubs() -> tuple[Hub, ...]:
    return (
        Hub(
            node_id="HUB-MAD",
            name="Hub Madrid-Coslada",
            city="Coslada",
            province="Madrid",
            latitude=40.423,
            longitude=-3.561,
        ),
        Hub(
            node_id="HUB-VAL",
            name="Hub Valencia-Sagunto",
            city="Sagunto",
            province="Valencia",
            latitude=39.654,
            longitude=-0.228,
        ),
        Hub(
            node_id="HUB-ZAR",
            name="Hub Zaragoza-Plaza",
            city="Zaragoza",
            province="Zaragoza",
            latitude=41.648,
            longitude=-0.889,
        ),
        Hub(
            node_id="HUB-BAR",
            name="Hub Barcelona-Port",
            city="Barcelona",
            province="Barcelona",
            latitude=41.387,
            longitude=2.170,
        ),
        Hub(
            node_id="HUB-SEV",
            name="Hub Sevilla-Guadalquivir",
            city="Sevilla",
            province="Sevilla",
            latitude=37.389,
            longitude=-5.984,
        ),
        Hub(
            node_id="HUB-LIS",
            name="Hub Lisboa-Odivelas",
            city="Lisboa",
            province="Lisboa",
            latitude=38.722,
            longitude=-9.139,
        ),
        Hub(
            node_id="HUB-POR",
            name="Hub Porto-Maia",
            city="Porto",
            province="Porto",
            latitude=41.157,
            longitude=-8.629,
        ),
        Hub(
            node_id="HUB-VLL",
            name="Hub Valladolid-Inland",
            city="Valladolid",
            province="Valladolid",
            latitude=41.652,
            longitude=-4.724,
        ),
        Hub(
            node_id="HUB-BAD",
            name="Hub Badajoz-Extremadura",
            city="Badajoz",
            province="Badajoz",
            latitude=38.879,
            longitude=-6.970,
        ),
    )


def _build_customers() -> tuple[Customer, ...]:
    return (
        # Five VIP accounts: dual-homed across two hubs, with furnace-restart
        # cliffs that turn late delivery into an irreversible step loss.
        Customer(
            node_id="CUST-IBERPLAST",
            name="IberPlast Compounding S.L.",
            city="Almussafes",
            province="Valencia",
            latitude=39.286,
            longitude=-0.426,
            tier="VIP",
            sla_penalty_eur_per_hour=3400.0,
            stoppage_cliff_eur=85_000.0,
            stoppage_threshold_hours=36,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=68.0,
        ),
        Customer(
            node_id="CUST-POLI-EBRO",
            name="Polímeros Ebro S.A.",
            city="Utebo",
            province="Zaragoza",
            latitude=41.708,
            longitude=-0.997,
            tier="VIP",
            sla_penalty_eur_per_hour=2600.0,
            stoppage_cliff_eur=72_000.0,
            stoppage_threshold_hours=30,
            served_sku_ids=("PP-HOMO-25", "ADD-LUB-40"),
            nominal_daily_demand_t=54.0,
        ),
        Customer(
            node_id="CUST-TECNOPACK",
            name="TecnoPack Madrid S.L.",
            city="Getafe",
            province="Madrid",
            latitude=40.308,
            longitude=-3.732,
            tier="VIP",
            sla_penalty_eur_per_hour=4500.0,
            stoppage_cliff_eur=95_000.0,
            stoppage_threshold_hours=24,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=82.0,
        ),
        Customer(
            node_id="CUST-ENVASENORTE",
            name="Envases Norte S.A.",
            city="Vitoria-Gasteiz",
            province="Álava",
            latitude=42.846,
            longitude=-2.671,
            tier="VIP",
            sla_penalty_eur_per_hour=2100.0,
            stoppage_cliff_eur=68_000.0,
            stoppage_threshold_hours=32,
            served_sku_ids=("HDPE-BLOW-10", "PP-HOMO-25"),
            nominal_daily_demand_t=48.0,
        ),
        Customer(
            node_id="CUST-POLISUR",
            name="Polímeros del Sureste S.L.",
            city="Murcia",
            province="Murcia",
            latitude=37.992,
            longitude=-1.130,
            tier="VIP",
            sla_penalty_eur_per_hour=1500.0,
            stoppage_cliff_eur=55_000.0,
            stoppage_threshold_hours=26,
            served_sku_ids=("SOLV-IND-90", "ADD-LUB-40"),
            nominal_daily_demand_t=40.0,
        ),
        # Eight STANDARD accounts: steady contract volumes, no cliff.
        Customer(
            node_id="CUST-CARTONAJES",
            name="Cartonajes Turia S.L.",
            city="Paterna",
            province="Valencia",
            latitude=39.503,
            longitude=-0.441,
            tier="STANDARD",
            sla_penalty_eur_per_hour=350.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=35.0,
        ),
        Customer(
            node_id="CUST-ARRABAL",
            name="Manufacturas Arrabal S.L.",
            city="Huesca",
            province="Huesca",
            latitude=42.140,
            longitude=-0.410,
            tier="STANDARD",
            sla_penalty_eur_per_hour=420.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("PP-HOMO-25", "ADD-LUB-40"),
            nominal_daily_demand_t=28.0,
        ),
        Customer(
            node_id="CUST-LAMANCHA",
            name="Componentes La Mancha S.L.",
            city="Toledo",
            province="Toledo",
            latitude=39.862,
            longitude=-4.027,
            tier="STANDARD",
            sla_penalty_eur_per_hour=380.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("HDPE-BLOW-10", "ADD-LUB-40"),
            nominal_daily_demand_t=32.0,
        ),
        Customer(
            node_id="CUST-DUERO",
            name="Extrusiones Duero S.A.",
            city="Valladolid",
            province="Valladolid",
            latitude=41.652,
            longitude=-4.724,
            tier="STANDARD",
            sla_penalty_eur_per_hour=500.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=44.0,
        ),
        Customer(
            node_id="CUST-ALICANTE",
            name="Plásticos Alicante S.L.",
            city="Alicante",
            province="Alicante",
            latitude=38.345,
            longitude=-0.481,
            tier="STANDARD",
            sla_penalty_eur_per_hour=400.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("PP-HOMO-25", "ADD-LUB-40"),
            nominal_daily_demand_t=30.0,
        ),
        Customer(
            node_id="CUST-NAVARRA",
            name="Cierres Navarra S.A.",
            city="Pamplona",
            province="Navarra",
            latitude=42.812,
            longitude=-1.645,
            tier="STANDARD",
            sla_penalty_eur_per_hour=450.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("HDPE-BLOW-10", "ADD-LUB-40"),
            nominal_daily_demand_t=25.0,
        ),
        Customer(
            node_id="CUST-TAJO",
            name="Envases del Tajo S.L.",
            city="Guadalajara",
            province="Guadalajara",
            latitude=40.633,
            longitude=-3.167,
            tier="STANDARD",
            sla_penalty_eur_per_hour=460.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=38.0,
        ),
        Customer(
            node_id="CUST-RIOJA",
            name="Polímeros Rioja S.L.",
            city="Logroño",
            province="La Rioja",
            latitude=42.463,
            longitude=-2.445,
            tier="STANDARD",
            sla_penalty_eur_per_hour=360.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("PP-HOMO-25", "ADD-LUB-40"),
            nominal_daily_demand_t=29.0,
        ),
        # Five SPOT accounts: opportunistic volumes, zero committed SLA.
        Customer(
            node_id="CUST-TALLERES",
            name="Talleres Levante S.L.",
            city="Gandía",
            province="Valencia",
            latitude=38.967,
            longitude=-0.181,
            tier="SPOT",
            sla_penalty_eur_per_hour=0.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=72,
            served_sku_ids=("SOLV-IND-90", "ADD-LUB-40"),
            nominal_daily_demand_t=12.0,
        ),
        Customer(
            node_id="CUST-COMERCIAL-IB",
            name="Comercial Ibérica S.L.",
            city="Ciudad Real",
            province="Ciudad Real",
            latitude=38.984,
            longitude=-3.929,
            tier="SPOT",
            sla_penalty_eur_per_hour=0.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=72,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=16.0,
        ),
        Customer(
            node_id="CUST-BIDASOA",
            name="Distribuciones Bidasoa S.L.",
            city="Irun",
            province="Gipuzkoa",
            latitude=43.339,
            longitude=-1.789,
            tier="SPOT",
            sla_penalty_eur_per_hour=0.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=72,
            served_sku_ids=("HDPE-BLOW-10", "ADD-LUB-40"),
            nominal_daily_demand_t=14.0,
        ),
        Customer(
            node_id="CUST-RECICLADOS",
            name="Reciclados Segura S.L.",
            city="Albacete",
            province="Albacete",
            latitude=38.994,
            longitude=-1.858,
            tier="SPOT",
            sla_penalty_eur_per_hour=0.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=72,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=18.0,
        ),
        Customer(
            node_id="CUST-EXTREMENA",
            name="Formulaciones Extremeñas S.L.",
            city="Cáceres",
            province="Cáceres",
            latitude=39.473,
            longitude=-6.372,
            tier="SPOT",
            sla_penalty_eur_per_hour=0.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=72,
            served_sku_ids=("ADD-LUB-40", "SOLV-IND-90"),
            nominal_daily_demand_t=10.0,
        ),
        # --- v2.1 Iberian expansion: 4 VIP, 9 STANDARD, 6 SPOT (37 customers) ---
        Customer(
            node_id="CUST-LUSOPLAST",
            name="Lusoplast Compounding Lda.",
            city="Lisboa",
            province="Lisboa",
            latitude=38.736,
            longitude=-9.142,
            tier="VIP",
            sla_penalty_eur_per_hour=2800.0,
            stoppage_cliff_eur=78_000.0,
            stoppage_threshold_hours=30,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=52.0,
        ),
        Customer(
            node_id="CUST-ATLANTIPOL",
            name="AtlantiPolímeros S.A.",
            city="Porto",
            province="Porto",
            latitude=41.158,
            longitude=-8.629,
            tier="VIP",
            sla_penalty_eur_per_hour=2200.0,
            stoppage_cliff_eur=66_000.0,
            stoppage_threshold_hours=32,
            served_sku_ids=("HDPE-BLOW-10", "ADD-LUB-40"),
            nominal_daily_demand_t=46.0,
        ),
        Customer(
            node_id="CUST-BETIPLAST",
            name="BetiPlast Sur S.L.",
            city="Sevilla",
            province="Sevilla",
            latitude=37.389,
            longitude=-5.984,
            tier="VIP",
            sla_penalty_eur_per_hour=2000.0,
            stoppage_cliff_eur=60_000.0,
            stoppage_threshold_hours=28,
            served_sku_ids=("PP-HOMO-25", "ADD-LUB-40"),
            nominal_daily_demand_t=44.0,
        ),
        Customer(
            node_id="CUST-MEDIPOL",
            name="MediPol Ebro S.A.",
            city="Barcelona",
            province="Barcelona",
            latitude=41.403,
            longitude=2.174,
            tier="VIP",
            sla_penalty_eur_per_hour=3000.0,
            stoppage_cliff_eur=80_000.0,
            stoppage_threshold_hours=34,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=60.0,
        ),
        Customer(
            node_id="CUST-GALICIA",
            name="Galicia Polímeros S.L.",
            city="Vigo",
            province="Pontevedra",
            latitude=42.240,
            longitude=-8.720,
            tier="STANDARD",
            sla_penalty_eur_per_hour=480.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("PP-HOMO-25", "ADD-LUB-40"),
            nominal_daily_demand_t=24.0,
        ),
        Customer(
            node_id="CUST-ALENTEJO",
            name="Alentejo Plastics Lda.",
            city="Évora",
            province="Évora",
            latitude=38.571,
            longitude=-7.913,
            tier="STANDARD",
            sla_penalty_eur_per_hour=390.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("HDPE-BLOW-10", "ADD-LUB-40"),
            nominal_daily_demand_t=22.0,
        ),
        Customer(
            node_id="CUST-VALE",
            name="Vale do Ave Polímeros Lda.",
            city="Guimarães",
            province="Braga",
            latitude=41.445,
            longitude=-8.291,
            tier="STANDARD",
            sla_penalty_eur_per_hour=410.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=26.0,
        ),
        Customer(
            node_id="CUST-ARAGON",
            name="Aragón Extrusiones S.L.",
            city="Calatayud",
            province="Zaragoza",
            latitude=41.353,
            longitude=-1.643,
            tier="STANDARD",
            sla_penalty_eur_per_hour=370.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("PP-HOMO-25", "ADD-LUB-40"),
            nominal_daily_demand_t=20.0,
        ),
        Customer(
            node_id="CUST-LEVANTE-SUR",
            name="Levante Sur Envases S.L.",
            city="Elche",
            province="Alicante",
            latitude=38.266,
            longitude=-0.698,
            tier="STANDARD",
            sla_penalty_eur_per_hour=430.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=28.0,
        ),
        Customer(
            node_id="CUST-CANTABRIA",
            name="Cantabria Química S.L.",
            city="Torrelavega",
            province="Cantabria",
            latitude=43.349,
            longitude=-4.048,
            tier="STANDARD",
            sla_penalty_eur_per_hour=440.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("ADD-LUB-40", "SOLV-IND-90"),
            nominal_daily_demand_t=21.0,
        ),
        Customer(
            node_id="CUST-ALGECIRAS",
            name="Campo de Gibraltar Plásticos S.L.",
            city="Los Barrios",
            province="Cádiz",
            latitude=36.183,
            longitude=-5.492,
            tier="STANDARD",
            sla_penalty_eur_per_hour=360.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=25.0,
        ),
        Customer(
            node_id="CUST-DOURENSE",
            name="Polímeros Miño S.L.",
            city="Ourense",
            province="Ourense",
            latitude=42.335,
            longitude=-7.864,
            tier="STANDARD",
            sla_penalty_eur_per_hour=350.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("HDPE-BLOW-10", "ADD-LUB-40"),
            nominal_daily_demand_t=18.0,
        ),
        Customer(
            node_id="CUST-CASTILLA",
            name="Castilla Compounding S.L.",
            city="Burgos",
            province="Burgos",
            latitude=42.343,
            longitude=-3.696,
            tier="STANDARD",
            sla_penalty_eur_per_hour=400.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=48,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=27.0,
        ),
        Customer(
            node_id="CUST-ALGARVE",
            name="Algarve Indústria Lda.",
            city="Faro",
            province="Faro",
            latitude=37.019,
            longitude=-7.930,
            tier="SPOT",
            sla_penalty_eur_per_hour=0.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=72,
            served_sku_ids=("PP-HOMO-25", "ADD-LUB-40"),
            nominal_daily_demand_t=11.0,
        ),
        Customer(
            node_id="CUST-MINHO",
            name="Minho Distribuição Lda.",
            city="Braga",
            province="Braga",
            latitude=41.551,
            longitude=-8.422,
            tier="SPOT",
            sla_penalty_eur_per_hour=0.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=72,
            served_sku_ids=("ADD-LUB-40", "SOLV-IND-90"),
            nominal_daily_demand_t=13.0,
        ),
        Customer(
            node_id="CUST-NAVARRA-SUR",
            name="Tudela Embalajes S.L.",
            city="Tudela",
            province="Navarra",
            latitude=42.064,
            longitude=-1.606,
            tier="SPOT",
            sla_penalty_eur_per_hour=0.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=72,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=15.0,
        ),
        Customer(
            node_id="CUST-SORIA",
            name="Soria Polímeros S.L.",
            city="Soria",
            province="Soria",
            latitude=41.766,
            longitude=-2.468,
            tier="SPOT",
            sla_penalty_eur_per_hour=0.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=72,
            served_sku_ids=("ADD-LUB-40", "SOLV-IND-90"),
            nominal_daily_demand_t=9.0,
        ),
        Customer(
            node_id="CUST-ALMERIA",
            name="Almería Plásticos S.L.",
            city="Almería",
            province="Almería",
            latitude=36.838,
            longitude=-2.468,
            tier="SPOT",
            sla_penalty_eur_per_hour=0.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=72,
            served_sku_ids=("SOLV-IND-90", "ADD-LUB-40"),
            nominal_daily_demand_t=12.0,
        ),
        Customer(
            node_id="CUST-SALAMANCA",
            name="Salamanca Reciclajes S.L.",
            city="Salamanca",
            province="Salamanca",
            latitude=40.970,
            longitude=-5.664,
            tier="SPOT",
            sla_penalty_eur_per_hour=0.0,
            stoppage_cliff_eur=0.0,
            stoppage_threshold_hours=72,
            served_sku_ids=("PP-HOMO-25", "HDPE-BLOW-10"),
            nominal_daily_demand_t=14.0,
        ),
    )


def _build_skus() -> tuple[Sku, ...]:
    return (
        Sku(
            sku_id="PP-HOMO-25",
            name="Polypropylene Homopolymer 25 MFI (food grade)",
            category="polymer",
            food_grade=True,
            hazardous=False,
            incompatible_sku_ids=("SOLV-IND-90",),
        ),
        Sku(
            sku_id="HDPE-BLOW-10",
            name="High-Density Polyethylene Blow-Moulding 10",
            category="polymer",
            food_grade=False,
            hazardous=False,
        ),
        Sku(
            sku_id="SOLV-IND-90",
            name="Industrial Solvent Blend 90",
            category="solvent",
            food_grade=False,
            hazardous=True,
            adr_class=3,
            adr_un_number=3295,
            packing_group="II",
            flash_point_c=18.0,
            incompatible_sku_ids=("PP-HOMO-25",),
        ),
        Sku(
            sku_id="ADD-LUB-40",
            name="Lubricant Additive Package 40",
            category="additive",
            food_grade=False,
            hazardous=False,
        ),
    )


def _build_edges() -> tuple[NetworkEdge, ...]:
    edges: list[NetworkEdge] = []

    def add(
        source: str,
        target: str,
        mode: TransportMode,
        distance_km: float,
        transit_hours: float,
        capacity_t_per_day: float,
        corridor: str,
    ) -> None:
        edges.append(
            _lane(
                source,
                target,
                mode,
                distance_km,
                transit_hours,
                capacity_t_per_day,
                corridor,
            )
        )

    def add_both(
        first: str,
        second: str,
        mode: TransportMode,
        distance_km: float,
        transit_hours: float,
        capacity_t_per_day: float,
        corridor: str,
    ) -> None:
        add(
            first,
            second,
            mode,
            distance_km,
            transit_hours,
            capacity_t_per_day,
            corridor,
        )
        add(
            second,
            first,
            mode,
            distance_km,
            transit_hours,
            capacity_t_per_day,
            corridor,
        )

    # --- Terminal -> hub lanes -------------------------------------------
    # Cartagena (Mediterranean petrochemical cluster) feeds Valencia directly
    # and Madrid via the A-4/La Mancha rail corridor.
    add("TERM-CAR", "HUB-VAL", "TRUCK", 270.0, 3.2, 850.0, "A-30/AP-7")
    add("TERM-CAR", "HUB-VAL", "RAIL", 278.0, 5.7, 1100.0, "FF.CC. Mediterráneo")
    add("TERM-CAR", "HUB-VAL", "SEA", 265.0, 12.0, 1600.0, "Cabotaje Mediterráneo")
    add("TERM-CAR", "HUB-MAD", "TRUCK", 445.0, 4.8, 720.0, "A-30/A-4")
    add("TERM-CAR", "HUB-MAD", "RAIL", 460.0, 8.4, 960.0, "FF.CC. La Mancha")

    # Tarragona (Mediterranean petrochemical hub) anchors the Ebro rail spine
    # while keeping Valencia and Madrid connected by all three modes.
    add("TERM-TAR", "HUB-ZAR", "TRUCK", 245.0, 2.7, 900.0, "AP-2/AP-68")
    add("TERM-TAR", "HUB-ZAR", "RAIL", 255.0, 5.1, 1150.0, "FF.CC. Ebro")
    add("TERM-TAR", "HUB-VAL", "TRUCK", 315.0, 3.4, 820.0, "AP-7")
    add("TERM-TAR", "HUB-VAL", "RAIL", 325.0, 6.2, 1050.0, "FF.CC. Mediterráneo")
    add("TERM-TAR", "HUB-VAL", "SEA", 240.0, 11.0, 1500.0, "Cabotaje Mediterráneo")
    add("TERM-TAR", "HUB-MAD", "TRUCK", 535.0, 5.8, 640.0, "A-2/AP-2")
    add("TERM-TAR", "HUB-MAD", "RAIL", 540.0, 9.6, 880.0, "FF.CC. Ebro-La Mancha")

    # Huelva (Atlantic refinery) is the long-haul lifeline to Madrid plus a
    # slow all-water lane to Valencia via Gibraltar.
    add("TERM-HUE", "HUB-MAD", "TRUCK", 640.0, 7.2, 620.0, "A-66/A-5")
    add("TERM-HUE", "HUB-MAD", "RAIL", 655.0, 12.4, 860.0, "FF.CC. Sur-Madrid")
    add(
        "TERM-HUE",
        "HUB-VAL",
        "SEA",
        980.0,
        42.0,
        1200.0,
        "Cabotaje Atlántico-Mediterráneo",
    )

    # Puertollano (inland pivot) reaches all three hubs by road, with rail
    # links into Madrid and Valencia.
    add("TERM-PUE", "HUB-MAD", "TRUCK", 225.0, 2.5, 780.0, "A-41/A-4")
    add("TERM-PUE", "HUB-MAD", "RAIL", 235.0, 4.9, 1000.0, "FF.CC. La Mancha")
    add("TERM-PUE", "HUB-VAL", "TRUCK", 420.0, 4.6, 660.0, "A-43/AP-7")
    add("TERM-PUE", "HUB-VAL", "RAIL", 435.0, 8.0, 900.0, "FF.CC. La Mancha-Levante")
    add("TERM-PUE", "HUB-ZAR", "TRUCK", 490.0, 5.3, 560.0, "A-43/AP-68")

    # Bilbao (Cantabrian port) consolidates on Zaragoza and Madrid, with a
    # long sea option around to Valencia.
    add("TERM-BIL", "HUB-ZAR", "TRUCK", 325.0, 3.5, 800.0, "AP-68")
    add("TERM-BIL", "HUB-ZAR", "RAIL", 340.0, 6.6, 1020.0, "FF.CC. Ebro")
    add("TERM-BIL", "HUB-MAD", "TRUCK", 400.0, 4.3, 680.0, "AP-68/A-1")
    add("TERM-BIL", "HUB-MAD", "RAIL", 420.0, 8.0, 920.0, "FF.CC. Ebro-La Mancha")

    # --- Hub <-> hub balancing lanes (bidirectional) ----------------------
    add_both("HUB-MAD", "HUB-VAL", "TRUCK", 355.0, 3.9, 950.0, "A-3")
    add_both("HUB-MAD", "HUB-VAL", "RAIL", 360.0, 6.4, 1200.0, "FF.CC. Madrid-Levante")
    add_both("HUB-MAD", "HUB-ZAR", "TRUCK", 325.0, 3.5, 920.0, "A-2")
    add_both(
        "HUB-MAD",
        "HUB-ZAR",
        "RAIL",
        330.0,
        5.9,
        1150.0,
        "FF.CC. Madrid-Zaragoza",
    )
    add_both("HUB-VAL", "HUB-ZAR", "TRUCK", 310.0, 3.4, 720.0, "A-23")
    add_both(
        "HUB-VAL",
        "HUB-ZAR",
        "RAIL",
        315.0,
        5.8,
        950.0,
        "FF.CC. Sagunto-Teruel-Zaragoza",
    )

    # --- Coastal cabotage shortcuts --------------------------------------
    add_both(
        "TERM-CAR",
        "TERM-TAR",
        "SEA",
        490.0,
        22.0,
        1300.0,
        "Cabotaje Mediterráneo",
    )
    add_both(
        "TERM-HUE",
        "TERM-BIL",
        "SEA",
        1650.0,
        58.0,
        1200.0,
        "Cabotaje Atlántico",
    )

    # --- Hub -> VIP customers (dual-homed from two distinct hubs) --------
    add("HUB-VAL", "CUST-IBERPLAST", "TRUCK", 52.0, 0.7, 180.0, "AP-7/V-31")
    add("HUB-MAD", "CUST-IBERPLAST", "TRUCK", 355.0, 4.0, 110.0, "A-3")

    add("HUB-ZAR", "CUST-POLI-EBRO", "TRUCK", 16.0, 0.22, 170.0, "A-68")
    add("HUB-MAD", "CUST-POLI-EBRO", "TRUCK", 330.0, 3.7, 110.0, "A-2")

    add("HUB-MAD", "CUST-TECNOPACK", "TRUCK", 28.0, 0.5, 200.0, "A-4/AP-41")
    add(
        "HUB-ZAR",
        "CUST-TECNOPACK",
        "RAIL",
        340.0,
        6.2,
        110.0,
        "FF.CC. Madrid-Zaragoza",
    )
    add("HUB-VAL", "CUST-TECNOPACK", "TRUCK", 365.0, 4.1, 95.0, "A-3")

    add("HUB-ZAR", "CUST-ENVASENORTE", "TRUCK", 300.0, 3.2, 140.0, "AP-68/AP-1")
    add("HUB-MAD", "CUST-ENVASENORTE", "TRUCK", 360.0, 3.9, 100.0, "A-1")

    add("HUB-VAL", "CUST-POLISUR", "TRUCK", 245.0, 2.8, 120.0, "AP-7/A-30")
    add("HUB-MAD", "CUST-POLISUR", "TRUCK", 395.0, 4.3, 85.0, "A-3/A-30")

    # --- Hub -> STANDARD customers ---------------------------------------
    add("HUB-VAL", "CUST-CARTONAJES", "TRUCK", 30.0, 0.45, 90.0, "V-30")
    add("HUB-ZAR", "CUST-ARRABAL", "TRUCK", 75.0, 1.0, 80.0, "A-23")
    add("HUB-MAD", "CUST-LAMANCHA", "TRUCK", 95.0, 1.2, 90.0, "A-42")
    add("HUB-MAD", "CUST-DUERO", "TRUCK", 190.0, 2.2, 100.0, "A-6")
    add("HUB-ZAR", "CUST-DUERO", "TRUCK", 360.0, 4.0, 80.0, "A-11")
    add("HUB-VAL", "CUST-ALICANTE", "TRUCK", 170.0, 1.9, 90.0, "AP-7/A-31")
    add("HUB-ZAR", "CUST-NAVARRA", "TRUCK", 185.0, 2.1, 75.0, "AP-68/AP-15")
    add("HUB-MAD", "CUST-TAJO", "TRUCK", 65.0, 0.9, 100.0, "A-2")
    add("HUB-ZAR", "CUST-RIOJA", "TRUCK", 200.0, 2.2, 85.0, "AP-68")
    add("HUB-MAD", "CUST-RIOJA", "TRUCK", 320.0, 3.5, 70.0, "A-1/AP-68")

    # --- Hub -> SPOT customers -------------------------------------------
    add("HUB-VAL", "CUST-TALLERES", "TRUCK", 95.0, 1.2, 55.0, "AP-7")
    add("HUB-MAD", "CUST-COMERCIAL-IB", "TRUCK", 200.0, 2.3, 60.0, "A-4")
    add("HUB-ZAR", "CUST-BIDASOA", "TRUCK", 240.0, 2.7, 55.0, "AP-68/AP-8")
    add("HUB-VAL", "CUST-RECICLADOS", "TRUCK", 185.0, 2.1, 60.0, "A-7/A-31")
    add("HUB-MAD", "CUST-RECICLADOS", "TRUCK", 255.0, 2.8, 50.0, "A-3/A-31")
    add("HUB-MAD", "CUST-EXTREMENA", "TRUCK", 300.0, 3.3, 50.0, "A-5")

    # --- v2.1 Iberian expansion: PT + key Spanish ports/refineries ---------
    # Sines / Porto Atlantic terminals feed Portuguese and Spanish hubs.
    add("TERM-SIN", "HUB-LIS", "TRUCK", 160.0, 2.0, 780.0, "A-2/IC1")
    add("TERM-SIN", "HUB-LIS", "RAIL", 175.0, 3.8, 1000.0, "FF.CC. Sines-Lisboa")
    add("TERM-SIN", "HUB-LIS", "SEA", 180.0, 10.0, 1400.0, "Cabotaje Atlántico Sur")
    add("TERM-SIN", "HUB-SEV", "TRUCK", 300.0, 3.4, 650.0, "A-2/A-49")
    add("TERM-SIN", "HUB-SEV", "SEA", 340.0, 20.0, 1200.0, "Cabotaje Golfo de Cádiz")
    add("TERM-SIN", "HUB-BAD", "TRUCK", 230.0, 2.6, 620.0, "A-6")
    add("TERM-SIN", "HUB-BAD", "RAIL", 245.0, 4.8, 800.0, "FF.CC. Sines-Badajoz")
    add("TERM-POR", "HUB-LIS", "TRUCK", 315.0, 3.4, 700.0, "A-1")
    add("TERM-POR", "HUB-POR", "TRUCK", 12.0, 0.3, 750.0, "A-28/IC1")
    add("TERM-POR", "HUB-POR", "SEA", 30.0, 2.0, 1200.0, "Puerto de Leixões")
    add("TERM-ALG", "HUB-SEV", "TRUCK", 190.0, 2.1, 760.0, "A-381/AP-4")
    add("TERM-ALG", "HUB-SEV", "SEA", 230.0, 12.0, 1300.0, "Estrecho de Gibraltar")
    add("TERM-ALG", "HUB-BAD", "TRUCK", 330.0, 3.7, 600.0, "A-381/A-66")
    add("TERM-ALG", "HUB-MAD", "TRUCK", 560.0, 6.2, 580.0, "A-4")
    add("TERM-ALG", "HUB-VAL", "SEA", 640.0, 30.0, 1200.0, "Cabotaje Mediterráneo Sur")
    add("TERM-GIJ", "HUB-VLL", "TRUCK", 280.0, 3.1, 700.0, "A-66/AP-66")
    add(
        "TERM-GIJ",
        "HUB-POR",
        "SEA",
        430.0,
        24.0,
        1100.0,
        "Cabotaje Cantábrico-Atlántico",
    )
    add("TERM-TAR", "HUB-BAR", "TRUCK", 110.0, 1.2, 820.0, "AP-7")
    add("TERM-TAR", "HUB-BAR", "RAIL", 120.0, 2.6, 1050.0, "FF.CC. Mediterráneo")
    add("TERM-TAR", "HUB-BAR", "SEA", 200.0, 10.0, 1500.0, "Cabotaje Mediterráneo")
    add("TERM-CAR", "HUB-BAR", "SEA", 520.0, 26.0, 1300.0, "Cabotaje Mediterráneo")
    add("TERM-HUE", "HUB-SEV", "TRUCK", 95.0, 1.1, 780.0, "A-49")
    add("TERM-HUE", "HUB-SEV", "RAIL", 100.0, 2.4, 1000.0, "FF.CC. Huelva-Sevilla")
    add("TERM-PUE", "HUB-VLL", "TRUCK", 380.0, 4.1, 680.0, "A-41/A-62")
    add("TERM-PUE", "HUB-VLL", "RAIL", 400.0, 6.8, 900.0, "FF.CC. La Mancha-Castilla")
    add("TERM-PUE", "HUB-BAD", "TRUCK", 260.0, 2.9, 620.0, "A-43/A-5")
    add("TERM-BIL", "HUB-VLL", "TRUCK", 280.0, 3.0, 740.0, "AP-68/A-62")

    # New hub <-> hub balancing lanes (bidirectional, compact spanning backbone).
    add_both("HUB-ZAR", "HUB-BAR", "TRUCK", 300.0, 3.2, 840.0, "AP-2/AP-7")
    add_both(
        "HUB-ZAR", "HUB-BAR", "RAIL", 310.0, 5.6, 1080.0, "FF.CC. Zaragoza-Barcelona"
    )
    add_both("HUB-MAD", "HUB-VLL", "TRUCK", 210.0, 2.3, 900.0, "A-6/A-62")
    add_both(
        "HUB-MAD", "HUB-VLL", "RAIL", 220.0, 4.2, 1150.0, "FF.CC. Madrid-Valladolid"
    )
    add_both("HUB-VLL", "HUB-POR", "TRUCK", 420.0, 4.5, 620.0, "A-62/A-1")
    add_both("HUB-MAD", "HUB-BAD", "TRUCK", 400.0, 4.3, 760.0, "A-5/A-6")
    add_both("HUB-BAD", "HUB-SEV", "TRUCK", 220.0, 2.4, 800.0, "A-66/SE-30")
    add_both("HUB-SEV", "HUB-LIS", "TRUCK", 460.0, 4.9, 680.0, "A-49/A-2")
    add_both("HUB-LIS", "HUB-POR", "TRUCK", 315.0, 3.4, 780.0, "A-1")

    # Coastal SEA cabotage lanes (cached offshore GeoJSON).
    add("TERM-SIN", "TERM-HUE", "SEA", 270.0, 14.0, 1400.0, "Cabotaje Golfo de Cádiz")
    add("TERM-POR", "TERM-BIL", "SEA", 550.0, 28.0, 1200.0, "Cabotaje Cantábrico")
    add("TERM-SIN", "TERM-ALG", "SEA", 220.0, 12.0, 1300.0, "Cabotaje Golfo de Cádiz")
    add("TERM-GIJ", "TERM-BIL", "SEA", 240.0, 14.0, 1400.0, "Cabotaje Cantábrico")

    # --- Hub -> new v2.1 customers ----------------------------------------
    add("HUB-LIS", "CUST-LUSOPLAST", "TRUCK", 28.0, 0.4, 160.0, "A-2/IC19")
    add("HUB-POR", "CUST-LUSOPLAST", "TRUCK", 315.0, 3.4, 110.0, "A-1")
    add("HUB-POR", "CUST-ATLANTIPOL", "TRUCK", 22.0, 0.35, 150.0, "A-28/IC1")
    add("HUB-VLL", "CUST-ATLANTIPOL", "TRUCK", 420.0, 4.5, 100.0, "A-62/A-1")
    add("HUB-SEV", "CUST-BETIPLAST", "TRUCK", 18.0, 0.3, 170.0, "A-4/SE-30")
    add("HUB-BAD", "CUST-BETIPLAST", "TRUCK", 220.0, 2.4, 110.0, "A-66/SE-30")
    add("HUB-BAR", "CUST-MEDIPOL", "TRUCK", 12.0, 0.25, 180.0, "C-31/B-10")
    add(
        "HUB-ZAR",
        "CUST-MEDIPOL",
        "RAIL",
        310.0,
        5.6,
        110.0,
        "FF.CC. Zaragoza-Barcelona",
    )

    add("HUB-POR", "CUST-GALICIA", "TRUCK", 170.0, 1.9, 90.0, "AP-9/A-55")
    add("HUB-LIS", "CUST-ALENTEJO", "TRUCK", 140.0, 1.6, 85.0, "A-2/IP2")
    add("HUB-POR", "CUST-VALE", "TRUCK", 55.0, 0.7, 95.0, "A-3/A-11")
    add("HUB-ZAR", "CUST-ARAGON", "TRUCK", 85.0, 1.0, 90.0, "A-2")
    add("HUB-VAL", "CUST-LEVANTE-SUR", "TRUCK", 175.0, 1.9, 100.0, "AP-7/A-7")
    add("HUB-VLL", "CUST-CANTABRIA", "TRUCK", 230.0, 2.5, 90.0, "A-67/A-8")
    add("HUB-SEV", "CUST-ALGECIRAS", "TRUCK", 160.0, 1.8, 90.0, "AP-4/A-381")
    add("HUB-POR", "CUST-DOURENSE", "TRUCK", 185.0, 2.0, 85.0, "A-3/A-52")
    add("HUB-VLL", "CUST-CASTILLA", "TRUCK", 130.0, 1.5, 95.0, "A-62/A-1")

    add("HUB-LIS", "CUST-ALGARVE", "TRUCK", 280.0, 3.0, 70.0, "A-2/A-22")
    add("HUB-POR", "CUST-MINHO", "TRUCK", 55.0, 0.7, 70.0, "A-3")
    add("HUB-ZAR", "CUST-NAVARRA-SUR", "TRUCK", 85.0, 1.0, 75.0, "AP-68/AP-15")
    add("HUB-ZAR", "CUST-SORIA", "TRUCK", 160.0, 1.8, 70.0, "A-2/N-122")
    add("HUB-VAL", "CUST-ALMERIA", "TRUCK", 430.0, 4.7, 70.0, "AP-7/A-7")
    add("HUB-VLL", "CUST-SALAMANCA", "TRUCK", 115.0, 1.3, 75.0, "A-62/A-50")

    return tuple(edges)


def build_network() -> IberianNetwork:
    """Construct the validated synthetic two-echelon Iberian network."""
    return IberianNetwork(
        terminals=_build_terminals(),
        hubs=_build_hubs(),
        customers=_build_customers(),
        skus=_build_skus(),
        edges=_build_edges(),
    )


NETWORK: IberianNetwork = build_network()
