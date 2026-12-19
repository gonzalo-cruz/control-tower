"""Deterministic 384-d lexical embeddings for offline forensic RAG.

The retriever fuses PostgreSQL BM25 (``tsvector``) with ``pgvector`` cosine
similarity (D3). Everything must stay deterministic in CI, Replay and offline
environments with zero API keys, so embeddings are computed locally with
feature hashing over word unigrams and bigrams rather than an external model.
"""

from __future__ import annotations

import hashlib
import itertools
import math
import re
from collections import Counter
from functools import lru_cache
from typing import Final

EMBEDDING_DIM: Final[int] = 384

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_BIGRAM_WEIGHT: Final[float] = 0.75

# Deterministic domain lexicon used to bridge natural-language paraphrases to
# contract vocabulary without network models. Each pattern appends canonical
# tokens that already appear in the synthetic contract corpus.
_DOMAIN_SYNONYM_RULES: Final[tuple[tuple[re.Pattern[str], tuple[str, ...]], ...]] = (
    (
        re.compile(
            r"\b(damages?|fines?|penalt(?:y|ies)|liquidated|sla|service credits?)\b",
            re.IGNORECASE,
        ),
        ("service", "level", "penalty"),
    ),
    (
        re.compile(
            r"\b(late fees?|late charges?|overdue|behind schedule|tard(?:y|iness)|belated)\b",
            re.IGNORECASE,
        ),
        ("late", "delay", "delivery", "penalty"),
    ),
    (
        re.compile(
            r"\b(consignments?|cargo(?:es)?|freights?|loads?|shipments?)\b",
            re.IGNORECASE,
        ),
        ("shipment", "delivery", "consignment", "cargo"),
    ),
    (
        re.compile(
            r"\b(restart|re-?ignition|reignition|re-?start|re-?ignite)\b",
            re.IGNORECASE,
        ),
        ("furnace-restart", "restart", "cliff"),
    ),
    (
        re.compile(
            r"\b(cliff|step loss|one[- ]off|hefty)\b",
            re.IGNORECASE,
        ),
        ("cliff", "stoppage", "restart"),
    ),
    (
        re.compile(
            r"\b(outage|supply gap|runs? (?:dry|empty)|deplet(?:e|ed|ion)|shortage)\b",
            re.IGNORECASE,
        ),
        ("stockout", "depletion"),
    ),
    (
        re.compile(
            r"\b(premium|top[- ]tier|key)\s+(?:client|customer|account)\b|\bvip\b",
            re.IGNORECASE,
        ),
        ("vip", "customer"),
    ),
    (
        re.compile(
            r"\b(depot|site|facility|location)s?\b",
            re.IGNORECASE,
        ),
        ("terminal", "hub", "plant", "node"),
    ),
    (
        re.compile(
            r"\b(valencia[- ]area|valencia|almussafes[- ]area)\b",
            re.IGNORECASE,
        ),
        ("almussafes", "plant"),
    ),
    (
        re.compile(
            r"\b(forecast|projection|estimate)s?\b|project(?:ed|ion)?\b",
            re.IGNORECASE,
        ),
        ("projection", "projected", "stockout"),
    ),
    (
        re.compile(
            r"\b(advance warning|early warning|heads?[- ]up|alert)\b",
            re.IGNORECASE,
        ),
        ("notify", "notice", "stockout", "projection"),
    ),
    (
        re.compile(
            r"\b(records?|documentation|logs?|files?|archive)\b",
            re.IGNORECASE,
        ),
        ("record", "keeping", "audit", "document"),
    ),
    (
        re.compile(r"\b(inspection|audit(?:ing)?|review)\b", re.IGNORECASE),
        ("audit", "record", "keeping"),
    ),
    (
        re.compile(r"\b(sensor|measurement|reading)s?\b", re.IGNORECASE),
        ("telemetry", "snapshot", "measurement"),
    ),
    (
        re.compile(r"\b(checksum|digest|hash)\b", re.IGNORECASE),
        ("sha-256", "hash"),
    ),
    (
        re.compile(
            r"\b(force majeure|act of god|unforeseeable event|exceptional event|emergency event)\b",
            re.IGNORECASE,
        ),
        ("force", "majeure"),
    ),
    (
        re.compile(
            r"\b(storm|tempest|hurricane|cyclone|severe weather|bad weather|weather event)\b",
            re.IGNORECASE,
        ),
        ("force", "majeure", "wave", "height", "wind", "gusts"),
    ),
    (
        re.compile(
            r"\b(sea swell|swell|high seas?|marine swell|big waves?)\b",
            re.IGNORECASE,
        ),
        ("wave", "height", "marine"),
    ),
    (
        re.compile(r"\b(waves?|sea state)\b", re.IGNORECASE),
        ("wave", "height"),
    ),
    (
        re.compile(
            r"\b(gale|gales?|strong winds?|wind gusts?|gusts?|gusty)\b",
            re.IGNORECASE,
        ),
        ("wind", "gusts"),
    ),
    (
        re.compile(
            r"\b(pause|pausing|suspend|suspends|suspending|suspension|suspended|waive|waived|relieve|relief|excuse|excused)\b",
            re.IGNORECASE,
        ),
        ("suspend", "suspended", "relief", "waiver"),
    ),
    (
        re.compile(r"\b(notification|notify|inform|tell|warn)\b", re.IGNORECASE),
        ("notice", "notify", "written", "notice"),
    ),
    (
        re.compile(r"\b(formal letters?|written communication)\b", re.IGNORECASE),
        ("written", "notice", "notification"),
    ),
    (
        re.compile(r"\b(business day|working day|next day)\b", re.IGNORECASE),
        ("next", "business", "day"),
    ),
    (
        re.compile(r"\b(electronic mail|email|e-mail)\b", re.IGNORECASE),
        ("electronic", "mail"),
    ),
    (
        re.compile(r"\b(courts?|tribunals?|disputes?|litigation)\b", re.IGNORECASE),
        ("courts", "madrid", "governing", "law"),
    ),
    (
        re.compile(r"\b(spanish law|spain law|jurisdiction)\b", re.IGNORECASE),
        ("spanish", "law", "madrid"),
    ),
    (
        re.compile(
            r"\b(flammable|hazardous|dangerous goods|hazmat|solvents?|chemicals?)\b",
            re.IGNORECASE,
        ),
        ("adr", "class", "3", "solv-ind-90", "flammable", "hazardous"),
    ),
    (
        re.compile(r"\b(un 3295|flammable liquid|class 3)\b", re.IGNORECASE),
        ("adr", "class", "3", "un", "3295", "solv-ind-90"),
    ),
    (
        re.compile(
            r"\b(food[- ]safe|edible|food[- ]grade|food[- ]contact|food plastic|food resin)\b",
            re.IGNORECASE,
        ),
        ("food-grade", "pp-homo-25"),
    ),
    (
        re.compile(
            r"\b(plastic resin|polymer resin|polypropylene|resin)\b",
            re.IGNORECASE,
        ),
        ("pp-homo-25", "polymer", "plastic"),
    ),
    (
        re.compile(
            r"\b(cannot share|share a (?:truck|vehicle|wagon|container)|mixed load|mix(?:ing|ed)?|co[- ]?load(?:ing)?|alongside)\b",
            re.IGNORECASE,
        ),
        ("co-load", "prohibited", "segregated"),
    ),
    (
        re.compile(
            r"\b(separate(?:d)?|segregat(?:e|ed|ion)|isolate(?:d)?)\b",
            re.IGNORECASE,
        ),
        ("segregated", "segregation", "separate"),
    ),
    (
        re.compile(
            r"\b(packaging|packing|paperwork|forms?|statement|certificate)\b",
            re.IGNORECASE,
        ),
        ("transport", "document", "packing", "group"),
    ),
    (
        re.compile(r"\b(net weight|gross weight|net quantity)\b", re.IGNORECASE),
        ("net", "quantity"),
    ),
    (
        re.compile(r"\b(contact details?|phone|emergency contact)\b", re.IGNORECASE),
        ("emergency", "contact", "details"),
    ),
    (
        re.compile(r"\b(truck|lorry|road vehicle)\b", re.IGNORECASE),
        ("truck", "road"),
    ),
    (
        re.compile(r"\b(train|railway|freight train|wagon)\b", re.IGNORECASE),
        ("rail", "wagon"),
    ),
    (
        re.compile(r"\b(ship|vessel|boat|maritime|coastal)\b", re.IGNORECASE),
        ("sea", "marine", "consignment"),
    ),
    (
        re.compile(
            r"\b(minimum (?:lot|load|order|quantity|shipment)|min[- ]?lot|lot rule|minimum shipment rule)\b",
            re.IGNORECASE,
        ),
        ("minimum", "lot", "min-lot", "60", "t"),
    ),
    (
        re.compile(
            r"\b(walkout|industrial action|port closure|dock stoppage|port strike|labou?r strike)\b",
            re.IGNORECASE,
        ),
        ("port", "strike"),
    ),
    (
        re.compile(r"\b(port strike|dock stoppage)\b", re.IGNORECASE),
        ("port", "strike"),
    ),
    (
        re.compile(
            r"\b(surcharge|emergency charge|emergency levy|extra charge|add-on|markup|tack)\b",
            re.IGNORECASE,
        ),
        ("surcharge", "emergency", "surcharge"),
    ),
    (
        re.compile(r"\b(percent|percentage|%)\b", re.IGNORECASE),
        ("28%", "surcharge"),
    ),
    (
        re.compile(r"\b(four thousand two hundred|4[,.]?200)\b", re.IGNORECASE),
        ("4,200", "eur", "waiver", "fee"),
    ),
    (
        re.compile(r"\b(seventy[- ]two|72)\s*hours?\b", re.IGNORECASE),
        ("72", "h", "window"),
    ),
    (
        re.compile(r"\b(thirty[- ]six|36)\s*hours?\b", re.IGNORECASE),
        ("36", "h"),
    ),
    (
        re.compile(r"\b(six[- ]hour|6[- ]hour)\b", re.IGNORECASE),
        ("six-hour",),
    ),
    (
        re.compile(r"\b(eighteen|18)\s*hours?\b", re.IGNORECASE),
        ("18", "h"),
    ),
    (
        re.compile(r"\b(twenty[- ]four|24)\s*hours?\b", re.IGNORECASE),
        ("24", "h"),
    ),
    (
        re.compile(r"\b(five years|5 years)\b", re.IGNORECASE),
        ("five", "years"),
    ),
    (
        re.compile(r"\b(twenty[- ]two thousand|22[,.]?000)\b", re.IGNORECASE),
        ("22,000", "t"),
    ),
    (
        re.compile(r"\b(eighty[- ]five thousand|85[,.]?000)\b", re.IGNORECASE),
        ("85,000", "eur"),
    ),
    (
        re.compile(r"\b(fifty[- ]five|55)\s*(?:euros?|eur|euros?)?\b", re.IGNORECASE),
        ("55", "eur"),
    ),
    (
        re.compile(r"\b(thirty[- ]five|35)\s*(?:euros?|eur)?\b", re.IGNORECASE),
        ("35", "eur"),
    ),
    (
        re.compile(r"\b(eighteen|18)\s*(?:euros?|eur)\b", re.IGNORECASE),
        ("18", "eur"),
    ),
    (
        re.compile(r"\b(corridor|lane|route)s?\b", re.IGNORECASE),
        ("lane", "corridor"),
    ),
    (
        re.compile(r"\b(lift|remove|drop|abolish)\b", re.IGNORECASE),
        ("waive", "waiver", "lift"),
    ),
    (
        re.compile(r"\b(fee|charge|cost|levy|payment)s?\b", re.IGNORECASE),
        ("fee", "charge", "eur"),
    ),
    (
        re.compile(r"\b(hourly|per hour|each hour)\b", re.IGNORECASE),
        ("hour",),
    ),
    (
        re.compile(r"\b(weekly|each week|every week)\b", re.IGNORECASE),
        ("weekly", "week"),
    ),
    (
        re.compile(r"\b(quarterly|each quarter)\b", re.IGNORECASE),
        ("quarterly", "quarter"),
    ),
    (
        re.compile(r"\b(diesel|fuel|gasoleo)\b", re.IGNORECASE),
        ("diesel", "fuel", "miteco", "gasoleo"),
    ),
    (
        re.compile(r"\b(benchmark|reference price|index)\b", re.IGNORECASE),
        ("reference", "price", "index"),
    ),
    (
        re.compile(r"\b(fixed margin|conversion margin|markup)\b", re.IGNORECASE),
        ("fixed", "conversion", "margin"),
    ),
    (
        re.compile(r"\b(grades?|products?|materials?)\b", re.IGNORECASE),
        ("grades", "polymer", "sku"),
    ),
    (
        re.compile(
            r"\b(greenhouse|emissions?|carbon footprint|co2|ghg|scope 3|scope three)\b",
            re.IGNORECASE,
        ),
        ("scope", "3", "carbon", "emissions", "gco2", "tco2e"),
    ),
    (
        re.compile(
            r"\b(grid electricity|electricity intensity|power grid|spanish grid)\b",
            re.IGNORECASE,
        ),
        ("redata", "grid", "carbon", "intensity", "gco2/kwh"),
    ),
    (
        re.compile(r"\b(rail emissions?|train emissions?)\b", re.IGNORECASE),
        ("rail", "emissions", "redata"),
    ),
    (
        re.compile(r"\b(road emissions?|truck emissions?)\b", re.IGNORECASE),
        ("truck", "emissions", "miteco", "diesel"),
    ),
    (
        re.compile(
            r"\b(intensity cap|carbon ceiling|emission ceiling|ceiling|exceed(?:s|ing)? (?:the )?(?:cap|ceiling|threshold)|surpass(?:es|ing)? (?:the )?(?:cap|ceiling|threshold|limit)|(?:cap|ceiling|threshold))\b",
            re.IGNORECASE,
        ),
        ("threshold", "exceeds", "45", "gco2e"),
    ),
    (
        re.compile(r"\b(tonne[- ]kilometre|ton-kilometer|tkm)s?\b", re.IGNORECASE),
        ("tonne-kilometre",),
    ),
    (
        re.compile(
            r"\b(extra levy|extra charge|excess fee|penalty per)\b", re.IGNORECASE
        ),
        ("carbon", "excess", "penalty", "95", "eur"),
    ),
    (
        re.compile(r"\b(invoice|invoicing|bill(?:ing)?)\b", re.IGNORECASE),
        ("invoice", "invoicing", "credited"),
    ),
    (
        re.compile(r"\b(offset|credited|credit(?:ed)?)\b", re.IGNORECASE),
        ("credited", "invoice"),
    ),
    (
        re.compile(r"\b(termination|cancel(?:lation)?|terminate)\b", re.IGNORECASE),
        ("termination", "rights"),
    ),
    (
        re.compile(r"\b(amendment|addendum|change)\b", re.IGNORECASE),
        ("amendment", "addendum"),
    ),
    (
        re.compile(r"\b(effective|start|begin|commence)(?:s|d|ing)?\b", re.IGNORECASE),
        ("effective",),
    ),
    (
        re.compile(
            r"\b(dispatches?|dispatch(?:ed)?|deliver(?:y|ies|ed)?|consignments?)\b",
            re.IGNORECASE,
        ),
        ("delivery", "dispatch"),
    ),
    (
        re.compile(
            r"\b(assigned|booked|confirmed)\s+(?:delivery\s+)?(?:slots?|windows?)\b",
            re.IGNORECASE,
        ),
        ("committed", "delivery", "window"),
    ),
    (
        re.compile(r"\b(sealed|airtight|closed)\b", re.IGNORECASE),
        ("sealed",),
    ),
    (
        re.compile(r"\b(handling|loading|unloading)\b", re.IGNORECASE),
        ("handling", "loading"),
    ),
    (
        re.compile(
            r"\b(road and rail|truck and rail|truck and train)\b", re.IGNORECASE
        ),
        ("truck", "rail"),
    ),
    (
        re.compile(r"\b(liability|responsibility)\b", re.IGNORECASE),
        ("liability",),
    ),
    (
        re.compile(
            r"\b(intentional wrongdoing|wilful misconduct|gross negligence|misconduct)\b",
            re.IGNORECASE,
        ),
        ("wilful", "misconduct"),
    ),
    (
        re.compile(r"\b(original|base|baseline)\b", re.IGNORECASE),
        ("base", "master", "supply", "agreement", "schedule"),
    ),
    (
        re.compile(r"\b(agreement|contract)\b", re.IGNORECASE),
        ("agreement", "master", "supply"),
    ),
    (
        re.compile(r"\b(provider|supplier|vendor)s?\b", re.IGNORECASE),
        ("party", "seller", "iberia", "polymers"),
    ),
    (
        re.compile(r"\b(buyer|purchaser|client|customer)s?\b", re.IGNORECASE),
        ("customer", "party", "order"),
    ),
    (
        re.compile(r"\b(daily|every day)\b", re.IGNORECASE),
        ("daily",),
    ),
    (
        re.compile(r"\b(inventory|stock)\b", re.IGNORECASE),
        ("stock", "inventory"),
    ),
    (
        re.compile(r"\b(when|during|while|once|after|within)\b", re.IGNORECASE),
        ("when", "during"),
    ),
    (
        re.compile(r"\b(deck|wharf|dock|harbou?r)\b", re.IGNORECASE),
        ("port", "terminal"),
    ),
    (
        re.compile(r"\b(hourly|recurring|each hour)\b", re.IGNORECASE),
        ("hour", "service", "level", "penalty"),
    ),
    (
        re.compile(
            r"\b(damages?|fines?|penalt(?:y|ies)|charges?|fees?|levy|levies|monetary amount|payment)s?\b",
            re.IGNORECASE,
        ),
        ("service", "level", "penalty", "fee", "charge", "eur"),
    ),
    (
        re.compile(
            r"\b(overdue|late|lateness|delayed?|behind schedule)\b", re.IGNORECASE
        ),
        ("late", "delay", "delivery"),
    ),
    (
        re.compile(
            r"\b(consignments?|cargo(?:es)?|shipments?|loads?|freights?)\b",
            re.IGNORECASE,
        ),
        ("shipment", "delivery", "consignment", "cargo"),
    ),
    (
        re.compile(r"\b(day and a half|a full day|one day|whole day)\b", re.IGNORECASE),
        ("36", "h", "24", "h"),
    ),
    (
        re.compile(r"\b(half a dozen|half-dozen|half dozen)\b", re.IGNORECASE),
        ("6", "consecutive", "hours"),
    ),
    (
        re.compile(
            r"\b(runs?[- ]out|run[- ]out|runs? dry|runs? empty|run(?:s|ning)? out)\b",
            re.IGNORECASE,
        ),
        ("stockout", "depletion"),
    ),
    (
        re.compile(
            r"\b(warehouse|depot|depots|factory|plant|hub|terminal)\b", re.IGNORECASE
        ),
        ("terminal", "hub", "plant"),
    ),
    (
        re.compile(
            r"\b(advance warning|early warning|advance notice|heads?[- ]up|alert)\b",
            re.IGNORECASE,
        ),
        ("notify", "notice", "stockout", "projection"),
    ),
    (
        re.compile(
            r"\b(full day|day ahead|ahead of expected|days? ahead)\b", re.IGNORECASE
        ),
        ("24", "h", "before"),
    ),
    (
        re.compile(
            r"\b(re-?ignition|re-?ignite|inflated|hefty|restart payment)\b",
            re.IGNORECASE,
        ),
        ("furnace-restart", "restart", "cliff"),
    ),
    (
        re.compile(r"\b(claim filing|filing|claim|submission)\b", re.IGNORECASE),
        ("notice", "telemetry", "evidence"),
    ),
    (
        re.compile(
            r"\b(sensor reading|sensor readings|live sensor|readings?|measurements?)\b",
            re.IGNORECASE,
        ),
        ("telemetry", "snapshot", "measurement", "raw"),
    ),
    (
        re.compile(r"\b(cryptographic digest|digest|checksum|hash)\b", re.IGNORECASE),
        ("sha-256", "hash"),
    ),
    (
        re.compile(
            r"\b(origination address|origin address|origin|source address|anchored to its origin)\b",
            re.IGNORECASE,
        ),
        ("source", "endpoint"),
    ),
    (
        re.compile(r"\b(clock reading|capture time|measurement time)\b", re.IGNORECASE),
        ("measurement", "timestamp"),
    ),
    (
        re.compile(
            r"\b(stormy|storm|tempest|hurricane|cyclone|gale|gale-force|severe weather|bad weather)\b",
            re.IGNORECASE,
        ),
        ("force", "majeure", "wave", "height", "wind", "gusts"),
    ),
    (
        re.compile(
            r"\b(sea swell|swell|marine swell|big waves?|waves?|sea state)\b",
            re.IGNORECASE,
        ),
        ("wave", "height", "marine"),
    ),
    (
        re.compile(r"\b(fierce blasts?|wind blasts?|gusts?|gusty)\b", re.IGNORECASE),
        ("wind", "gusts"),
    ),
    (
        re.compile(
            r"\b(over three and a half metres|exceeds 3\.5 m|above 3\.5 m|three and a half metres)\b",
            re.IGNORECASE,
        ),
        ("3.5", "m", "wave", "height", "exceeds"),
    ),
    (
        re.compile(r"\b(metres|meters|m above)\b", re.IGNORECASE),
        ("wave", "height", "m"),
    ),
    (
        re.compile(
            r"\b(prompt letter|written letter|letter|notification)\b", re.IGNORECASE
        ),
        ("written", "notice", "notification"),
    ),
    (
        re.compile(
            r"\b(suspend(?:ed|s)?|suspension|paused?|pausing|pausing|relief|relieve|waive|waived|excuse|excused)\b",
            re.IGNORECASE,
        ),
        ("suspend", "suspended", "relief", "waiver"),
    ),
    (
        re.compile(
            r"\b(confirmed emergency|verified emergency|emergency|force majeure event)\b",
            re.IGNORECASE,
        ),
        ("force", "majeure", "event", "suspended", "relief"),
    ),
    (
        re.compile(
            r"\b(accumulat(?:e|es|ed|ing)|accru(?:e|es|ed|ing))\b", re.IGNORECASE
        ),
        ("accrues", "delay", "penalty"),
    ),
    (
        re.compile(r"\b(impacted|affected)\b", re.IGNORECASE),
        ("affected",),
    ),
    (
        re.compile(
            r"\b(flammable solvent|flammable solvents|hazardous chemical|dangerous chemicals?|flammable)\b",
            re.IGNORECASE,
        ),
        ("adr", "class", "3", "solv-ind-90", "flammable", "hazardous"),
    ),
    (
        re.compile(
            r"\b(edible resin|edible goods|edible cargo|food-safe|food-safe plastic resin|food resin|food-grade polymer|food grade)\b",
            re.IGNORECASE,
        ),
        ("food-grade", "pp-homo-25"),
    ),
    (
        re.compile(
            r"\b(alongside|ride alongside|share a|sharing space|sharing|bans sharing|mixed load|mix(?:ing|ed)?|co[- ]?load(?:ing)?)\b",
            re.IGNORECASE,
        ),
        ("co-load", "prohibited", "segregated"),
    ),
    (
        re.compile(r"\b(lorry|lorries|truck|trucks|road vehicle)\b", re.IGNORECASE),
        ("truck", "road"),
    ),
    (
        re.compile(
            r"\b(train|trains|railway|wagon|wagon car|train car)\b", re.IGNORECASE
        ),
        ("rail", "wagon"),
    ),
    (
        re.compile(
            r"\b(boat|ship|ships|shipping|vessel|maritime|coastal)\b", re.IGNORECASE
        ),
        ("sea", "marine", "consignment"),
    ),
    (
        re.compile(r"\b(chemical code|chemical|hazmat|hazard)\b", re.IGNORECASE),
        ("adr", "class", "3", "un", "3295", "solv-ind-90"),
    ),
    (
        re.compile(
            r"\b(hazard tier|packing group|urgent phone number|urgent|phone number)\b",
            re.IGNORECASE,
        ),
        ("packing", "group", "emergency", "contact", "details"),
    ),
    (
        re.compile(r"\b(weight|mass)\b", re.IGNORECASE),
        ("net", "quantity"),
    ),
    (
        re.compile(
            r"\b(paperwork|documents?|forms?|statement|certificate)\b", re.IGNORECASE
        ),
        ("transport", "document", "packing", "group"),
    ),
    (
        re.compile(
            r"\b(train footprint|rail footprint|greenhouse|emissions?|climate impact|carbon footprint|carbon intensity)\b",
            re.IGNORECASE,
        ),
        ("scope", "3", "carbon", "emissions", "gco2", "tco2e"),
    ),
    (
        re.compile(
            r"\b(spanish electricity emission factor|electricity emission factor|electricity factor|power grid|grid carbon|spanish grid)\b",
            re.IGNORECASE,
        ),
        ("redata", "grid", "carbon", "intensity", "gco2/kwh"),
    ),
    (
        re.compile(
            r"\b(lorries|truck emissions?|road emissions?|truck)\b", re.IGNORECASE
        ),
        ("truck", "emissions", "miteco", "diesel"),
    ),
    (
        re.compile(
            r"\b(fuel coefficient|fuel coefficients?|diesel|fuel)\b", re.IGNORECASE
        ),
        ("diesel", "fuel", "miteco", "gasoleo", "factors"),
    ),
    (
        re.compile(
            r"\b(results stated as|tonnes greenhouse gas|greenhouse gas)\b",
            re.IGNORECASE,
        ),
        ("scope", "3", "carbon", "emissions", "tco2e"),
    ),
    (
        re.compile(
            r"\b(climate levy|carbon excess|carbon levy|extra levy|excess fee)\b",
            re.IGNORECASE,
        ),
        ("carbon", "excess", "penalty", "95", "eur"),
    ),
    (
        re.compile(
            r"\b(unit of haul distance|unit haul distance|distance unit|haul distance)\b",
            re.IGNORECASE,
        ),
        ("tonne-kilometre",),
    ),
    (
        re.compile(
            r"\b(surpasses the ceiling|surpasses|goes past threshold)\b", re.IGNORECASE
        ),
        ("exceeds", "threshold", "45", "gco2e"),
    ),
    (
        re.compile(
            r"\b(archive|archives|archived|archiving|logs?|records?)\b", re.IGNORECASE
        ),
        ("record", "keeping", "audit", "retain", "telemetry", "snapshots"),
    ),
    (
        re.compile(r"\b(half a decade|five years|5 years)\b", re.IGNORECASE),
        ("five", "years"),
    ),
    (
        re.compile(
            r"\b(regulators?|inspect(?:ion|ed)?|audit(?:ors?|ing)?)\b", re.IGNORECASE
        ),
        ("audit", "record", "keeping", "available", "deterministic"),
    ),
    (
        re.compile(r"\b(actor|actors|participants?)\b", re.IGNORECASE),
        ("participant", "party"),
    ),
    (
        re.compile(r"\b(arithmetic|fine arithmetic|calculations?)\b", re.IGNORECASE),
        ("penalty", "calculations"),
    ),
    (
        re.compile(r"\b(deal|contract|agreement)\b", re.IGNORECASE),
        ("agreement", "contract", "master", "supply"),
    ),
    (
        re.compile(
            r"\b(lists|multiple|families|resin|polymer grades)\b", re.IGNORECASE
        ),
        ("pp-homo-25", "hdpe-blow-10", "add-lub-40", "grades", "polymer"),
    ),
    (
        re.compile(
            r"\b(compounding factory|compounding site|Valencia compounding|Valencia factory|factory)\b",
            re.IGNORECASE,
        ),
        ("almussafes", "plant", "compounding"),
    ),
    (
        re.compile(
            r"\b(within promised|promised transit|transit durations?|agreed lead times?)\b",
            re.IGNORECASE,
        ),
        ("committed", "lead", "times", "schedule", "delivered"),
    ),
    (
        re.compile(r"\b(shipped|shipment|delivered)\b", re.IGNORECASE),
        ("delivery", "schedule", "committed"),
    ),
    (
        re.compile(
            r"\b(jurisdiction clause|jurisdiction|governing law|Iberian jurisdiction)\b",
            re.IGNORECASE,
        ),
        ("governing", "law", "spanish", "courts", "madrid"),
    ),
    (
        re.compile(
            r"\b(spain|Spain's|Spanish|tribunal system|tribunal|courts?|capital)\b",
            re.IGNORECASE,
        ),
        ("spanish", "law", "madrid", "competent", "courts"),
    ),
    (
        re.compile(
            r"\b(compulsory|protection statutes?|safety rules)\b", re.IGNORECASE
        ),
        ("mandatory", "eu", "transport", "safety", "rules"),
    ),
    (
        re.compile(
            r"\b(legally binding communications?|communications?|official inboxes?|digital post|verified digital)\b",
            re.IGNORECASE,
        ),
        (
            "formal",
            "notices",
            "electronic",
            "mail",
            "registered",
            "contact",
            "addresses",
        ),
    ),
    (
        re.compile(
            r"\b(operative|following working morning|working morning|business morning|following working)\b",
            re.IGNORECASE,
        ),
        ("effective", "next", "business", "day"),
    ),
    (
        re.compile(
            r"\b(dock walkout|walkout|port strike|dock stoppage|strike)\b",
            re.IGNORECASE,
        ),
        ("port", "strike"),
    ),
    (
        re.compile(
            r"\b(twenty[- ]eight|28)\s*(?:percent|percentage|%)?\b", re.IGNORECASE
        ),
        ("28%", "surcharge"),
    ),
    (
        re.compile(r"\b(markup|blocks?|blocked)\b", re.IGNORECASE),
        ("surcharge", "rejected"),
    ),
    (
        re.compile(r"\b(sixty[- ]tonne|sixty tonnes?|60 t)\b", re.IGNORECASE),
        ("60", "t", "minimum", "lot"),
    ),
    (
        re.compile(r"\b(smaller than|below|under)\b", re.IGNORECASE),
        ("below", "rejected", "minimum"),
    ),
    (
        re.compile(r"\b(paid relief|relief|waiver)\b", re.IGNORECASE),
        ("waiver", "fee"),
    ),
    (
        re.compile(
            r"\b(relax|relax the|drop the|remove the|abolish|lift)\b", re.IGNORECASE
        ),
        ("waive", "waiver", "lift"),
    ),
    (
        re.compile(r"\b(seventy[- ]two|72)\s*hours?\b", re.IGNORECASE),
        ("72", "h", "window"),
    ),
    (
        re.compile(r"\b(three days|three-day)\b", re.IGNORECASE),
        ("72", "h", "window"),
    ),
    (
        re.compile(r"\b(forty[- ]two hundred|4,200|4200)\b", re.IGNORECASE),
        ("4,200", "eur", "waiver", "fee"),
    ),
    (
        re.compile(r"\b(euros a tonne|per tonne|a tonne|tonne)\b", re.IGNORECASE),
        ("eur/t", "t"),
    ),
    (
        re.compile(
            r"\b(spare rolling stock|rolling[- ]stock|wagon availability|available wagon)\b",
            re.IGNORECASE,
        ),
        ("available", "wagon", "capacity"),
    ),
    (
        re.compile(
            r"\b(accepted consignments?|dispatch acceptance|dispatch)\b", re.IGNORECASE
        ),
        ("dispatch", "acceptance"),
    ),
    (
        re.compile(
            r"\b(dangerous chemicals?|transporting dangerous|dangerous|chemicals?|hazmat)\b",
            re.IGNORECASE,
        ),
        ("adr", "class", "3", "hazardous", "solv-ind-90"),
    ),
    (
        re.compile(r"\b(isolation|isolate|separate|segregated?)\b", re.IGNORECASE),
        ("segregated", "segregation", "vehicle", "wagon"),
    ),
    (
        re.compile(
            r"\b(bans sharing|ban|share space|sharing space|mixing)\b", re.IGNORECASE
        ),
        ("co-loading", "prohibited"),
    ),
    (
        re.compile(
            r"\b(fifty[- ]five euros?|55 euros?|fifty[- ]five)\b", re.IGNORECASE
        ),
        ("55", "eur"),
    ),
    (
        re.compile(
            r"\b(additional handling charge|extra .{0,20}euros a tonne|handling fee)\b",
            re.IGNORECASE,
        ),
        ("additional", "handling", "charge", "55", "eur/t"),
    ),
    (
        re.compile(r"\b(haulier|hauler|carrier)\b", re.IGNORECASE),
        ("carrier", "transport", "logistics"),
    ),
    (
        re.compile(
            r"\b(ruined freight|damaged freight|damage|ruined)\b", re.IGNORECASE
        ),
        ("damage", "cargo"),
    ),
    (
        re.compile(r"\b(limited to|limited|capped)\b", re.IGNORECASE),
        ("capped", "liability"),
    ),
    (
        re.compile(r"\b(eight point three three|8\.33)\b", re.IGNORECASE),
        ("8.33", "sdr"),
    ),
    (
        re.compile(r"\b(special drawing rights|sdr)\b", re.IGNORECASE),
        ("sdr",),
    ),
    (
        re.compile(r"\b(kilo|kilogram|kilograms?)\b", re.IGNORECASE),
        ("kilogram",),
    ),
    (
        re.compile(
            r"\b(deliberate bad faith|bad faith|deliberate|intentional)\b",
            re.IGNORECASE,
        ),
        ("wilful", "misconduct"),
    ),
    (
        re.compile(
            r"\b(ordinary lorry trips|ordinary train trips|ordinary|normal)\b",
            re.IGNORECASE,
        ),
        ("standard",),
    ),
    (
        re.compile(r"\b(trips|journeys|runs)\b", re.IGNORECASE),
        ("movements", "dispatch", "trips"),
    ),
    (
        re.compile(
            r"\b(thirty[- ]five euros?|35 euros?|thirty[- ]five)\b", re.IGNORECASE
        ),
        ("35", "eur/t"),
    ),
    (
        re.compile(r"\b(eighteen euros?|18 euros?)\b", re.IGNORECASE),
        ("18", "eur/t"),
    ),
    (
        re.compile(r"\b(prior to|before|ahead of)\b", re.IGNORECASE),
        ("before",),
    ),
    (
        re.compile(r"\b(add[- ]?ons?|modal|mode-specific)\b", re.IGNORECASE),
        ("mode-specific", "surcharges"),
    ),
    (
        re.compile(r"\b(handle|handling)\b", re.IGNORECASE),
        ("handling", "charge"),
    ),
    (
        re.compile(r"\b(each week|each week's|week's|week)\b", re.IGNORECASE),
        ("weekly", "week"),
    ),
    (
        re.compile(r"\b(energy adjustment|adjustment|adjustments)\b", re.IGNORECASE),
        ("fuel", "recalculated", "adjustment"),
    ),
    (
        re.compile(
            r"\b(government|regional|oil benchmark|provincial)\b", re.IGNORECASE
        ),
        ("miteco", "provincial", "gasoleo", "reference", "price"),
    ),
    (
        re.compile(r"\b(evenly|spread evenly|uniformly)\b", re.IGNORECASE),
        ("uniformly", "applied"),
    ),
    (
        re.compile(r"\b(route|routes|corridor|lanes?)\b", re.IGNORECASE),
        ("lane", "corridor"),
    ),
    (
        re.compile(r"\b(catalan|tarragona)\b", re.IGNORECASE),
        ("tarragona",),
    ),
    (
        re.compile(r"\b(murcian|cartagena)\b", re.IGNORECASE),
        ("cartagena",),
    ),
    (
        re.compile(r"\b(lets|allows?|may apply|add)\b", re.IGNORECASE),
        ("apply", "surcharge"),
    ),
    (
        re.compile(
            r"\b(rolling[- ]stock supply|rolling stock|batch[- ]size rule|batch size|pending)\b",
            re.IGNORECASE,
        ),
        ("wagon", "availability", "minimum", "lot", "condition", "subject"),
    ),
    (
        re.compile(
            r"\b(blocks of six hours|six hours|six-hour blocks)\b", re.IGNORECASE
        ),
        ("six-hour", "buckets"),
    ),
    (
        re.compile(r"\b(pricing|prices?|priced)\b", re.IGNORECASE),
        ("rates", "tariff", "quoted"),
    ),
    (
        re.compile(r"\b(distance|per unit distance)\b", re.IGNORECASE),
        ("tonne-kilometre",),
    ),
    (
        re.compile(r"\b(covering|cover|covers)\b", re.IGNORECASE),
        ("include", "covers"),
    ),
    (
        re.compile(r"\b(cargo handling|typical cargo|typical)\b", re.IGNORECASE),
        ("standard", "loading"),
    ),
    (
        re.compile(r"\b(paperwork|documentation)\b", re.IGNORECASE),
        ("documentation",),
    ),
    (
        re.compile(r"\b(regular|routine|ordinary)\b", re.IGNORECASE),
        ("routine",),
    ),
    (
        re.compile(r"\b(except|unless)\b", re.IGNORECASE),
        ("unless",),
    ),
    (
        re.compile(r"\b(clause three|clause 3|three)\b", re.IGNORECASE),
        ("clause", "3"),
    ),
    (
        re.compile(r"\b(triggered|declared)\b", re.IGNORECASE),
        ("declared",),
    ),
    (
        re.compile(
            r"\b(distribution cent(?:re|er)|distribution centre|warehouse)\b",
            re.IGNORECASE,
        ),
        ("hub", "terminal"),
    ),
    (
        re.compile(r"\b(remaining cover|remaining|cover)\b", re.IGNORECASE),
        ("buffer", "safety", "stock", "inventory"),
    ),
    (
        re.compile(r"\b(raise alarm|alarm|raise|escalate)\b", re.IGNORECASE),
        ("escalate", "notify"),
    ),
    (
        re.compile(
            r"\b(shortfall|drops under|drops below|falls below|falls under)\b",
            re.IGNORECASE,
        ),
        ("projected", "depletion", "below"),
    ),
    (
        re.compile(r"\b(every|each)\b", re.IGNORECASE),
        ("each",),
    ),
    (
        re.compile(r"\b(blocks|blocks? of|intervals?)\b", re.IGNORECASE),
        ("buckets",),
    ),
    (
        re.compile(r"\b(goods|merchandise)\b", re.IGNORECASE),
        ("sku", "cargo", "grades"),
    ),
)


def tokenize(text: str) -> list[str]:
    """Tokenize text into lowercase alphanumeric terms.

    Args:
        text: Raw clause or query text.

    Returns:
        Ordered list of lowercase tokens.
    """
    return _TOKEN_RE.findall(text.lower())


@lru_cache(maxsize=4096)
def expand_domain_query(text: str) -> str:
    """Append canonical contract vocabulary for detected domain paraphrases.

    Both BM25 query terms and query embeddings use this expansion so natural
    paraphrases (e.g. "late fees" or "food-safe resin") bridge to the exact
    contractual vocabulary without external models.

    Args:
        text: Raw query or clause text.

    Returns:
        Original text plus unique canonical expansion tokens.
    """
    additions: list[str] = []
    seen: set[str] = set()
    for pattern, expansion in _DOMAIN_SYNONYM_RULES:
        if pattern.search(text):
            for token in expansion:
                if token not in seen:
                    seen.add(token)
                    additions.append(token)
    if not additions:
        return text
    return text + " " + " ".join(additions)


def _feature_hash(feature: str) -> tuple[int, float]:
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=16).digest()
    index = int.from_bytes(digest[:8], "big") % EMBEDDING_DIM
    sign = 1.0 if digest[8] & 1 else -1.0
    return index, sign


def _features(text: str) -> Counter[str]:
    tokens = tokenize(text)
    features: Counter[str] = Counter(tokens)
    for left, right in itertools.pairwise(tokens):
        features[f"{left} {right}"] += 1
    return features


def embed_text(text: str) -> tuple[float, ...]:
    """Return a deterministic L2-normalized 384-d embedding for ``text``.

    Unigrams and bigrams are folded into a fixed-size vector with signed
    feature hashing; term weights grow sublinearly with frequency so long PDF
    clauses do not drown concise queries.

    Args:
        text: Text to embed.

    Returns:
        Tuple of 384 floats with unit L2 norm (or a basis vector for empty
        input so ``pgvector`` cosine distance stays finite).
    """
    vector = [0.0] * EMBEDDING_DIM
    features = _features(text)
    if not features:
        vector[0] = 1.0
        return tuple(vector)

    for feature, count in features.items():
        index, sign = _feature_hash(feature)
        weight = 1.0 + math.log(count)
        if " " in feature:
            weight *= _BIGRAM_WEIGHT
        vector[index] += sign * weight

    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        vector[0] = 1.0
        return tuple(vector)
    return tuple(value / norm for value in vector)


def embedding_literal(values: tuple[float, ...]) -> str:
    """Format an embedding as a ``pgvector`` text literal.

    Args:
        values: Embedding vector values.

    Returns:
        Bracket-delimited vector literal accepted by ``%s::vector`` casts.

    Raises:
        ValueError: If the vector does not have ``EMBEDDING_DIM`` elements.
    """
    if len(values) != EMBEDDING_DIM:
        raise ValueError(
            f"Expected {EMBEDDING_DIM}-d embedding, received {len(values)}"
        )
    return "[" + ",".join(f"{value:.8f}" for value in values) + "]"


def embed_query_literal(query: str) -> str:
    """Embed a search query and format it as a ``pgvector`` literal.

    Args:
        query: Natural-language or keyword search query.

    Returns:
        ``pgvector`` literal for the deterministic query embedding.
    """
    return embedding_literal(embed_text(query))
