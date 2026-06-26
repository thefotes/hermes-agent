"""Obsidian vault indexing plugin.

This plugin intentionally registers an operator CLI instead of a broad core
model tool: agents can run the command through the terminal when they need to
refresh/read the local index, keeping prompt-cache/tool-schema footprint low.
"""

from __future__ import annotations

def register(ctx) -> None:
    from plugins.obsidian_index.cli import obsidian_index_command, register_cli

    ctx.register_cli_command(
        name="obsidian-index",
        help="Build and inspect the local read-only Obsidian SQLite/FTS5 index",
        setup_fn=register_cli,
        handler_fn=obsidian_index_command,
        description="Read-only Obsidian vault indexer with durable SQLite/FTS5 state.",
    )
