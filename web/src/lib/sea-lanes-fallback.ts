import type { SeaLaneView } from "@/types/control-tower";

/**
 * Cached versioned V21-01 Iberian Sea-Lanes GeoJSON polylines (19 offshore routes).
 * Used seamlessly when /network/telemetry does not yet carry sea_lanes.
 */
export const FALLBACK_SEA_LANES: readonly SeaLaneView[] = [
  {
    "edge_id": "EDGE-TERM-CAR-HUB-VAL-SEA",
    "source_node_id": "TERM-CAR",
    "target_node_id": "HUB-VAL",
    "corridor": "Cabotaje Mediterráneo",
    "basin": "MEDITERRANEAN",
    "version": "2026.1",
    "coordinates": [
      [
        -0.986,
        37.605
      ],
      [
        0.15,
        37.95
      ],
      [
        0.58,
        38.82
      ],
      [
        -0.228,
        39.654
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-TAR-HUB-VAL-SEA",
    "source_node_id": "TERM-TAR",
    "target_node_id": "HUB-VAL",
    "corridor": "Cabotaje Mediterráneo",
    "basin": "MEDITERRANEAN",
    "version": "2026.1",
    "coordinates": [
      [
        1.245,
        41.118
      ],
      [
        1.18,
        40.55
      ],
      [
        0.62,
        39.98
      ],
      [
        -0.228,
        39.654
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-HUE-HUB-VAL-SEA",
    "source_node_id": "TERM-HUE",
    "target_node_id": "HUB-VAL",
    "corridor": "Cabotaje Atlántico-Mediterráneo",
    "basin": "MEDITERRANEAN",
    "version": "2026.1",
    "coordinates": [
      [
        -6.944,
        37.261
      ],
      [
        -7.85,
        36.45
      ],
      [
        -6.2,
        35.95
      ],
      [
        -5.0,
        36.05
      ],
      [
        -4.2,
        36.55
      ],
      [
        -2.6,
        37.25
      ],
      [
        -0.9,
        38.25
      ],
      [
        0.45,
        38.95
      ],
      [
        -0.228,
        39.654
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-CAR-TERM-TAR-SEA",
    "source_node_id": "TERM-CAR",
    "target_node_id": "TERM-TAR",
    "corridor": "Cabotaje Mediterráneo",
    "basin": "MEDITERRANEAN",
    "version": "2026.1",
    "coordinates": [
      [
        -0.986,
        37.605
      ],
      [
        0.25,
        38.15
      ],
      [
        0.95,
        39.25
      ],
      [
        1.38,
        40.55
      ],
      [
        1.245,
        41.118
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-TAR-TERM-CAR-SEA",
    "source_node_id": "TERM-TAR",
    "target_node_id": "TERM-CAR",
    "corridor": "Cabotaje Mediterráneo",
    "basin": "MEDITERRANEAN",
    "version": "2026.1",
    "coordinates": [
      [
        1.245,
        41.118
      ],
      [
        1.38,
        40.55
      ],
      [
        0.95,
        39.25
      ],
      [
        0.25,
        38.15
      ],
      [
        -0.986,
        37.605
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-HUE-TERM-BIL-SEA",
    "source_node_id": "TERM-HUE",
    "target_node_id": "TERM-BIL",
    "corridor": "Cabotaje Atlántico",
    "basin": "ATLANTIC",
    "version": "2026.1",
    "coordinates": [
      [
        -6.944,
        37.261
      ],
      [
        -8.55,
        36.95
      ],
      [
        -9.55,
        38.25
      ],
      [
        -9.85,
        40.15
      ],
      [
        -9.65,
        42.25
      ],
      [
        -8.6,
        43.55
      ],
      [
        -6.4,
        44.05
      ],
      [
        -4.2,
        43.75
      ],
      [
        -3.15,
        43.45
      ],
      [
        -2.935,
        43.263
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-BIL-TERM-HUE-SEA",
    "source_node_id": "TERM-BIL",
    "target_node_id": "TERM-HUE",
    "corridor": "Cabotaje Atlántico",
    "basin": "ATLANTIC",
    "version": "2026.1",
    "coordinates": [
      [
        -2.935,
        43.263
      ],
      [
        -3.15,
        43.45
      ],
      [
        -4.2,
        43.75
      ],
      [
        -6.4,
        44.05
      ],
      [
        -8.6,
        43.55
      ],
      [
        -9.65,
        42.25
      ],
      [
        -9.85,
        40.15
      ],
      [
        -9.55,
        38.25
      ],
      [
        -8.55,
        36.95
      ],
      [
        -6.944,
        37.261
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-SIN-HUB-LIS-SEA",
    "source_node_id": "TERM-SIN",
    "target_node_id": "HUB-LIS",
    "corridor": "Cabotaje Atlántico Sur",
    "basin": "ATLANTIC",
    "version": "2026.1",
    "coordinates": [
      [
        -8.868,
        37.956
      ],
      [
        -9.05,
        38.25
      ],
      [
        -9.35,
        38.55
      ],
      [
        -9.32,
        38.7
      ],
      [
        -9.139,
        38.722
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-SIN-HUB-SEV-SEA",
    "source_node_id": "TERM-SIN",
    "target_node_id": "HUB-SEV",
    "corridor": "Cabotaje Golfo de Cádiz",
    "basin": "ATLANTIC",
    "version": "2026.1",
    "coordinates": [
      [
        -8.868,
        37.956
      ],
      [
        -9.05,
        37.55
      ],
      [
        -8.45,
        37.05
      ],
      [
        -7.15,
        36.85
      ],
      [
        -6.35,
        36.72
      ],
      [
        -5.98,
        36.85
      ],
      [
        -5.984,
        37.389
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-POR-HUB-POR-SEA",
    "source_node_id": "TERM-POR",
    "target_node_id": "HUB-POR",
    "corridor": "Puerto de Leixões",
    "basin": "ATLANTIC",
    "version": "2026.1",
    "coordinates": [
      [
        -8.69,
        41.185
      ],
      [
        -8.72,
        41.17
      ],
      [
        -8.66,
        41.16
      ],
      [
        -8.629,
        41.157
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-ALG-HUB-SEV-SEA",
    "source_node_id": "TERM-ALG",
    "target_node_id": "HUB-SEV",
    "corridor": "Estrecho de Gibraltar",
    "basin": "ATLANTIC",
    "version": "2026.1",
    "coordinates": [
      [
        -5.453,
        36.14
      ],
      [
        -5.65,
        36.15
      ],
      [
        -5.95,
        36.32
      ],
      [
        -5.98,
        36.85
      ],
      [
        -5.984,
        37.389
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-ALG-HUB-VAL-SEA",
    "source_node_id": "TERM-ALG",
    "target_node_id": "HUB-VAL",
    "corridor": "Cabotaje Mediterráneo Sur",
    "basin": "MEDITERRANEAN",
    "version": "2026.1",
    "coordinates": [
      [
        -5.453,
        36.14
      ],
      [
        -4.65,
        36.05
      ],
      [
        -3.15,
        36.55
      ],
      [
        -1.85,
        37.25
      ],
      [
        -0.85,
        38.25
      ],
      [
        0.15,
        38.95
      ],
      [
        -0.228,
        39.654
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-GIJ-HUB-POR-SEA",
    "source_node_id": "TERM-GIJ",
    "target_node_id": "HUB-POR",
    "corridor": "Cabotaje Cantábrico-Atlántico",
    "basin": "CANTABRIC",
    "version": "2026.1",
    "coordinates": [
      [
        -5.661,
        43.535
      ],
      [
        -5.9,
        43.72
      ],
      [
        -6.95,
        43.82
      ],
      [
        -8.05,
        43.55
      ],
      [
        -8.85,
        42.85
      ],
      [
        -9.12,
        42.05
      ],
      [
        -9.05,
        41.35
      ],
      [
        -8.8,
        41.15
      ],
      [
        -8.629,
        41.157
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-TAR-HUB-BAR-SEA",
    "source_node_id": "TERM-TAR",
    "target_node_id": "HUB-BAR",
    "corridor": "Cabotaje Mediterráneo",
    "basin": "MEDITERRANEAN",
    "version": "2026.1",
    "coordinates": [
      [
        1.245,
        41.118
      ],
      [
        1.55,
        40.85
      ],
      [
        2.05,
        41.05
      ],
      [
        2.17,
        41.387
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-CAR-HUB-BAR-SEA",
    "source_node_id": "TERM-CAR",
    "target_node_id": "HUB-BAR",
    "corridor": "Cabotaje Mediterráneo",
    "basin": "MEDITERRANEAN",
    "version": "2026.1",
    "coordinates": [
      [
        -0.986,
        37.605
      ],
      [
        0.15,
        38.25
      ],
      [
        1.05,
        39.35
      ],
      [
        1.95,
        40.45
      ],
      [
        2.28,
        41.05
      ],
      [
        2.17,
        41.387
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-SIN-TERM-HUE-SEA",
    "source_node_id": "TERM-SIN",
    "target_node_id": "TERM-HUE",
    "corridor": "Cabotaje Golfo de Cádiz",
    "basin": "ATLANTIC",
    "version": "2026.1",
    "coordinates": [
      [
        -8.868,
        37.956
      ],
      [
        -8.95,
        37.55
      ],
      [
        -8.35,
        37.05
      ],
      [
        -7.35,
        36.85
      ],
      [
        -6.944,
        37.261
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-POR-TERM-BIL-SEA",
    "source_node_id": "TERM-POR",
    "target_node_id": "TERM-BIL",
    "corridor": "Cabotaje Cantábrico",
    "basin": "CANTABRIC",
    "version": "2026.1",
    "coordinates": [
      [
        -8.69,
        41.185
      ],
      [
        -9.15,
        41.6
      ],
      [
        -9.45,
        42.65
      ],
      [
        -8.85,
        43.55
      ],
      [
        -7.25,
        44.05
      ],
      [
        -5.15,
        43.95
      ],
      [
        -3.55,
        43.65
      ],
      [
        -2.935,
        43.263
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-SIN-TERM-ALG-SEA",
    "source_node_id": "TERM-SIN",
    "target_node_id": "TERM-ALG",
    "corridor": "Cabotaje Golfo de Cádiz",
    "basin": "ATLANTIC",
    "version": "2026.1",
    "coordinates": [
      [
        -8.868,
        37.956
      ],
      [
        -8.95,
        37.55
      ],
      [
        -8.1,
        36.85
      ],
      [
        -6.85,
        36.25
      ],
      [
        -5.85,
        36.05
      ],
      [
        -5.453,
        36.14
      ]
    ]
  },
  {
    "edge_id": "EDGE-TERM-GIJ-TERM-BIL-SEA",
    "source_node_id": "TERM-GIJ",
    "target_node_id": "TERM-BIL",
    "corridor": "Cabotaje Cantábrico",
    "basin": "CANTABRIC",
    "version": "2026.1",
    "coordinates": [
      [
        -5.661,
        43.535
      ],
      [
        -5.35,
        43.78
      ],
      [
        -4.45,
        43.85
      ],
      [
        -3.55,
        43.62
      ],
      [
        -2.935,
        43.263
      ]
    ]
  }
] as const;
