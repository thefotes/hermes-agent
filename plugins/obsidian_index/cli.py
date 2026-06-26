"""CLI registration for the Obsidian index plugin."""

from __future__ import annotations

import argparse
import json

from plugins.obsidian_index.indexer import DEFAULT_VAULT_PATH, ObsidianIndex


def register_cli(subparser: argparse.ArgumentParser) -> None:
    subs = subparser.add_subparsers(dest="obsidian_index_action")

    update = subs.add_parser("update", help="Incrementally index changed/deleted markdown notes")
    update.add_argument("--vault", default=str(DEFAULT_VAULT_PATH))
    update.add_argument("--db", default="")

    rebuild = subs.add_parser("rebuild", help="Fully rebuild the SQLite/FTS5 index")
    rebuild.add_argument("--vault", default=str(DEFAULT_VAULT_PATH))
    rebuild.add_argument("--db", default="")

    counts = subs.add_parser("counts", help="Print indexed row counts")
    counts.add_argument("--db", default="")

    search = subs.add_parser("search", help="Search the FTS5 index")
    search.add_argument("query")
    search.add_argument("--db", default="")
    search.add_argument("--limit", type=int, default=10)

    subparser.set_defaults(func=obsidian_index_command)


def obsidian_index_command(args: argparse.Namespace) -> int:
    action = getattr(args, "obsidian_index_action", None)
    if not action:
        print("Usage: hermes obsidian-index {update|rebuild|counts|search}")
        return 2

    index = ObsidianIndex(getattr(args, "db", "") or None)
    try:
        if action == "update":
            payload = index.update(getattr(args, "vault"))
        elif action == "rebuild":
            payload = index.rebuild(getattr(args, "vault"))
        elif action == "counts":
            payload = index.counts()
        elif action == "search":
            payload = {"results": index.search(getattr(args, "query"), getattr(args, "limit"))}
        else:
            print(f"Unknown obsidian-index action: {action}")
            return 2
    finally:
        index.close()

    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0
