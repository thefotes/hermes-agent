# Obsidian Index Plugin

Read-only deterministic SQLite + FTS5 indexer for Peter's Obsidian vault.

Default vault: `/home/pfoti/Documents/obsidian-vault`

Default database: `/home/pfoti/.hermes/state/obsidian-index/obsidian.sqlite` on Peter's machine (the default Hermes root, not a worker profile directory).

Commands:

- `hermes obsidian-index update` — incremental scan of changed/deleted Markdown files.
- `hermes obsidian-index rebuild` — rebuild from scratch.
- `hermes obsidian-index counts` — print row counts.
- `hermes obsidian-index search "query"` — FTS5 search over title, aliases, tags, headings, chunks, and selected frontmatter.
- `hermes obsidian-index retrieve "query" --top-k 5` — strict JSON retrieval preflight containing ranked candidates with path, line anchors, score components, snippets, sensitivity, and evidence for exact local reads before write/reasoning side effects.
- `hermes obsidian-index eval --cases tests/fixtures/obsidian_eval/cases.json --vault tests/fixtures/obsidian_eval/vault --db /tmp/obsidian-eval.sqlite --rebuild --output docs/obsidian-index-eval-baseline.md` — local-only quality gate for Recall@3/5, Precision@1, citation path+line presence, duplicate-prevention recommendation, sensitive-cloud-exposure guard, no-match behavior, and latency. Markdown reports omit raw snippets so fixture baselines can be committed and real-vault reports can be reviewed safely.

Sensitive notes are searched and ranked locally. The retrieval command defaults to `--include-sensitive redact`, which returns candidate paths/line anchors but redacts broad snippets for sensitive notes; use `include` only when local prompt exposure is intended, or `exclude` to omit sensitive candidates from output.

The scanner reads Markdown files and git metadata only; it never writes to the vault.

## Workflow wiring contract

The shipped `obsidian` skill is the rollout surface for broad Phase 1 usage. Any Hermes session or cron that loads the skill and intends to create/update Obsidian notes or Obsidian-derived Todoist tasks should:

1. run `hermes obsidian-index update --vault "<absolute vault path>"` when a refresh is safe,
2. run `hermes obsidian-index retrieve "<topic>" --vault "<absolute vault path>" --top-k 5 --include-sensitive redact --workflow obsidian --caller "<session/cron/task>"`,
3. pass only the compact JSON candidates (paths, line anchors, scores, sensitivity, redacted snippets) to cloud-facing prompts,
4. read exact candidate files/line ranges locally before deciding to patch, create, no-op, or create/update a related Todoist task.

This deliberately stays as a plugin CLI plus skill contract instead of a broad core model tool, preserving prompt-cache/tool-schema footprint. Existing cron schedules are not auto-mutated by this plugin; update individual cron prompts only after their retrieval/update path is tested.
