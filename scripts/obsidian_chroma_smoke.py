#!/usr/bin/env python3
"""Local smoke for the optional Obsidian Chroma prototype.

This script intentionally uses synthetic fixture rows by default so it can prove
feature-gating and local Chroma wiring without reading Peter's private vault.
Set HERMES_OBSIDIAN_CHROMA_ENABLED=1 and install chromadb + sentence-transformers
before using the --real-chroma path.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from hermes_cli.obsidian_chroma_prototype import (
    ObsidianChromaPrototypeError,
    Phase1ChunkRecord,
    build_hybrid_candidate,
    default_config_from_env,
    get_chroma_collection,
    upsert_phase1_chunks,
)


FIXTURE_ROWS = [
    {
        "path": "Business/HeyDerFolks/Videos/Jeep Overview.md",
        "title": "Jeep Overview Video Outline",
        "heading_path": "Shoot card",
        "line_start": 12,
        "line_end": 24,
        "chunk_text": "Jeep overview intro, B-roll list, and shoot-card plan.",
        "chunk_hash": "fixture-jeep",
        "tags": ["jeep", "video"],
        "folder": "Business/HeyDerFolks",
        "mtime": 1782500000,
        "sensitivity": "low",
    },
    {
        "path": "Health/Zepbound Weekly Update.md",
        "title": "Zepbound weekly update",
        "heading_path": "Current status",
        "line_start": 5,
        "line_end": 11,
        "chunk_text": "Private health medication status and weekly update.",
        "chunk_hash": "fixture-health",
        "tags": ["health"],
        "folder": "Health",
        "mtime": 1782500100,
        "sensitivity": "health",
    },
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--real-chroma",
        action="store_true",
        help="Actually open Chroma and upsert fixture rows (requires feature gate + optional deps).",
    )
    args = parser.parse_args()

    chunks = [Phase1ChunkRecord.from_phase1_row(row) for row in FIXTURE_ROWS]
    candidates = [
        build_hybrid_candidate(
            chunks[0],
            vector_distance=0.15,
            fts_score=0.85,
            title_score=1.0,
            path_score=0.8,
            tag_score=1.0,
            recency_score=0.4,
        ),
        build_hybrid_candidate(
            chunks[1],
            vector_distance=0.1,
            fts_score=0.7,
            title_score=1.0,
            tag_score=0.8,
            recency_score=1.0,
        ),
    ]

    result = {
        "fixture_chunks": len(chunks),
        "top_candidate": candidates[0].__dict__,
        "sensitive_candidate": candidates[1].__dict__,
    }

    if args.real_chroma:
        try:
            collection = get_chroma_collection(default_config_from_env())
            result["upserted"] = upsert_phase1_chunks(collection, chunks)
        except ObsidianChromaPrototypeError as exc:
            result["error"] = str(exc)
            print(json.dumps(result, indent=2, sort_keys=True))
            return 2

    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
