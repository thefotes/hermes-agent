"""CLI registration for the Obsidian index plugin."""

from __future__ import annotations

import argparse
import json

from plugins.obsidian_index.eval import eval_command
from plugins.obsidian_index.indexer import DEFAULT_VAULT_PATH, ObsidianIndex
from plugins.obsidian_index.retrieval import ObsidianRetriever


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

    retrieve = subs.add_parser("retrieve", help="Return ranked retrieval preflight candidates as strict JSON")
    retrieve.add_argument("query")
    retrieve.add_argument("--db", default="")
    retrieve.add_argument("--vault", default=str(DEFAULT_VAULT_PATH))
    retrieve.add_argument("--workflow", default="")
    retrieve.add_argument("--caller", default="")
    retrieve.add_argument("--top-k", type=int, default=10)
    retrieve.add_argument(
        "--include-sensitive",
        default="redact",
        choices=("redact", "include", "exclude"),
        help="Sensitive snippet policy: redact snippets (default), include snippets, or exclude sensitive candidates",
    )

    evaluate = subs.add_parser("eval", help="Run retrieval quality eval cases and print a metrics report")
    evaluate.add_argument("--cases", required=True, help="JSON case file: list or {'cases': [...]} format")
    evaluate.add_argument("--db", default="")
    evaluate.add_argument("--vault", default=str(DEFAULT_VAULT_PATH))
    evaluate.add_argument("--top-k", type=int, default=5)
    evaluate.add_argument("--rebuild", action="store_true", help="Rebuild the SQLite index from --vault before running")
    evaluate.add_argument("--output", default="", help="Optional Markdown report path; snippets are omitted")
    evaluate.add_argument(
        "--include-sensitive",
        default="redact",
        choices=("redact", "include", "exclude"),
        help="Sensitive snippet policy for eval retrieval calls",
    )

    subparser.set_defaults(func=obsidian_index_command)


def obsidian_index_command(args: argparse.Namespace) -> int:
    action = getattr(args, "obsidian_index_action", None)
    if not action:
        print("Usage: hermes obsidian-index {update|rebuild|counts|search|retrieve|eval}")
        return 2

    if action == "eval":
        return eval_command(args)

    if action == "retrieve":
        retriever = ObsidianRetriever(getattr(args, "db", "") or None)
        try:
            payload = retriever.retrieve_existing_candidates(
                getattr(args, "query"),
                workflow=getattr(args, "workflow", "") or None,
                caller=getattr(args, "caller", "") or None,
                top_k=getattr(args, "top_k", 10),
                vault_path=getattr(args, "vault", DEFAULT_VAULT_PATH),
                include_sensitive=getattr(args, "include_sensitive", "redact"),
            )
        finally:
            retriever.close()
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0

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
