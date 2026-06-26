# Obsidian Index Plugin

Read-only deterministic SQLite + FTS5 indexer for Peter's Obsidian vault.

Default vault: `/home/pfoti/Documents/obsidian-vault`

Default database: `/home/pfoti/.hermes/state/obsidian-index/obsidian.sqlite` on Peter's machine (the default Hermes root, not a worker profile directory).

Commands:

- `hermes obsidian-index update` — incremental scan of changed/deleted Markdown files.
- `hermes obsidian-index rebuild` — rebuild from scratch.
- `hermes obsidian-index counts` — print row counts.
- `hermes obsidian-index search "query"` — FTS5 search over title, aliases, tags, headings, chunks, and selected frontmatter.

The scanner reads Markdown files and git metadata only; it never writes to the vault.
