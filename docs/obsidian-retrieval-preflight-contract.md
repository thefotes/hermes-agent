# Obsidian retrieval preflight contract (Phase 1)

**Status:** Phase 1 implementation contract for Hermes Obsidian retrieval.
**Audience:** Hermes plugin/CLI implementers, cron authors, and reviewers of
Obsidian-facing side effects.
**Architecture source:** `/home/pfoti/Documents/obsidian-vault/Server Projects/Obsidian RAG and Local LLM Retrieval Plan.md`.

This contract captures the Phase 1 boundary Peter clarified on 2026-06-26:
Obsidian retrieval preflight is a broad Hermes capability for Obsidian reads,
writes, and reasoning, not a one-cron pilot. It must live in Hermes local,
state, and plugin infrastructure, keep private vault data local, and give the
cloud/main model only narrow cited snippets before any side effects.

## Existing patterns inspected

- `~/.hermes/plugins/local-context-review/README.md` and
  `~/.hermes/plugins/local-context-review/__init__.py` show the local-first
  shape to preserve: plugin code reads large local sources, optionally asks the
  GX10 local model for bounded structured output, then returns compact JSON for
  the main Hermes model to verify. The local model has no side-effect tools.
- `plugins/disk-cleanup/__init__.py` shows plugin-owned slash command placement
  through `ctx.register_command(...)` and hook registration without adding core
  model tools.
- `plugins/disk-cleanup/disk_cleanup.py` shows profile-aware state helpers using
  `get_hermes_home()` and atomic state writes outside `$HERMES_HOME/logs/`.
- `hermes_cli/plugins.py::PluginContext.register_tool`,
  `register_cli_command`, and `register_command` are the intended surfaces for
  plugin tools, terminal CLI subcommands, and in-session slash commands.

## Non-goals

Phase 1 does not implement a full vector RAG system and does not grant any local
model write authority. Chroma is the Phase 2 vector store choice, but Phase 1 is
SQLite + FTS5 so duplicate-prevention and citation contracts can stabilize
first.

## State layout

Peter's default-profile deployment state directory is:

```text
/home/pfoti/.hermes/state/obsidian-index/
```

Implementation code must derive this through profile-aware Hermes paths:

```python
get_hermes_home() / "state" / "obsidian-index"
```

For Peter's default profile, that resolves to the absolute path above. Profile
runs resolve under their profile-specific `HERMES_HOME` while preserving the same
relative state layout.

Required files in that directory:

| File | Purpose |
| --- | --- |
| `obsidian.sqlite` | Durable SQLite database containing note metadata, FTS5 text indexes, chunks, links, and retrieval-decision rows. |
| `retrieval-decisions.jsonl` | Append-only audit log for every preflight request, selected recommendation, warnings, and later outcome/feedback fields when available. |

Recommended additional files, if needed by implementation:

| File | Purpose |
| --- | --- |
| `obsidian.sqlite-wal` / `obsidian.sqlite-shm` | SQLite WAL mode sidecars. |
| `indexer-state.json` | Last successful scan metadata such as vault root, git head, note count, and completed timestamp. |
| `schema-version` | Plain integer schema marker if migrations outgrow SQLite `PRAGMA user_version`. |

## SQLite contract

The implementation should start with these tables or equivalents:

- `notes`: path, title, frontmatter JSON, aliases, tags, folder, status/type,
  size, mtime, sha256, `git_head`, sensitivity, deleted flag.
- `chunks`: note path, heading path, `line_start`, `line_end`, chunk text,
  chunk hash.
- `links`: source path, wikilink target text, resolved target path when known.
- `retrieval_decisions`: timestamp, caller, query, request JSON, response JSON,
  recommended action, confidence, outcome fields, and feedback fields.
- FTS5 virtual tables over title, aliases, tags, headings, chunk text, and
  selected frontmatter.

The indexer is read-only with respect to the vault: it may read Obsidian files,
Git metadata, and mtimes, but it must not edit notes, create Todoist tasks, run
commits, or push changes.

## Implementation surfaces and file/module placement

Prefer plugin surfaces over core tool additions so prompt-cache and core-tool
footprint discipline are preserved.

Suggested repo layout for a generic opt-in implementation:

```text
plugins/obsidian-retrieval/
  plugin.yaml
  README.md
  __init__.py              # ctx.register_tool / register_command / register_cli_command
  index.py                 # read-only vault scan, incremental update, SQLite schema
  retrieval.py             # FTS/BM25 scoring, sensitivity labeling, recommendation logic
  decision_log.py          # SQLite + retrieval-decisions.jsonl audit append helpers
  cli.py                   # argparse setup for `hermes obsidian-index ...`
```

If the first implementation remains Peter-local instead of repo-bundled, use the
same module boundaries under:

```text
/home/pfoti/.hermes/plugins/obsidian-retrieval/
```

The model-facing tool name should be narrow and explicit:

```text
obsidian_retrieve_existing_candidates
```

The plugin should register it in a non-core toolset such as
`obsidian_retrieval`. Enablement must be opt-in through the plugin/tool config;
no broad core tool should be added for Phase 1.

The terminal CLI command should be for deterministic maintenance and debugging,
not the primary model interface:

```text
hermes obsidian-index build --vault /home/pfoti/Documents/obsidian-vault
hermes obsidian-index update --vault /home/pfoti/Documents/obsidian-vault
hermes obsidian-index preflight --query "Jeep overview shoot card" --caller cron:daily-digest --json
hermes obsidian-index stats
```

A slash command is optional and should be human/debug oriented, for example:

```text
/obsidian-index preflight Jeep overview shoot card
```

## Tool call shape

Expected model tool request:

```json
{
  "query": "Jeep overview shoot card",
  "caller": "cron:daily-digest",
  "intent": "before_note_write",
  "vault_root": "/home/pfoti/Documents/obsidian-vault",
  "top_k": 5,
  "include_sensitive": false,
  "max_snippet_chars": 1200
}
```

Field rules:

| Field | Required | Meaning |
| --- | --- | --- |
| `query` | yes | Natural-language retrieval objective or proposed note/task title. |
| `caller` | yes | Stable caller id: cron id/name, skill name, CLI user, or agent workflow. |
| `intent` | yes | One of `before_read`, `before_reasoning`, `before_note_write`, `before_task_write`, `review`, or `debug`. |
| `vault_root` | no | Defaults to configured vault root; must resolve locally. |
| `top_k` | no | Candidate count, default 5, hard-capped by implementation. |
| `include_sensitive` | no | Allows sensitive snippets only for explicit/narrow local needs; false by default for cloud prompt output. |
| `max_snippet_chars` | no | Per-candidate snippet cap. Implementation may lower it. |

## JSON response schema

The tool and CLI `--json` output must return an object with this shape:

```json
{
  "query": "Jeep overview shoot card",
  "caller": "cron:daily-digest",
  "intent": "before_note_write",
  "state_dir": "/home/pfoti/.hermes/state/obsidian-index",
  "index": {
    "sqlite_path": "/home/pfoti/.hermes/state/obsidian-index/obsidian.sqlite",
    "decision_log_path": "/home/pfoti/.hermes/state/obsidian-index/retrieval-decisions.jsonl",
    "vault_root": "/home/pfoti/Documents/obsidian-vault",
    "indexed_at": "2026-06-26T20:00:00Z",
    "git_head": "abc1234"
  },
  "recommended_action": "extend_existing_note",
  "confidence": "high",
  "candidates": [
    {
      "path": "Business/HeyDerFolks/Videos/Jeep Overview Intro/2026-06-24 Jeep Overview Video Outline.md",
      "title": "2026-06-24 Jeep Overview Video Outline",
      "score": 0.89,
      "score_components": {
        "title": 0.25,
        "aliases": 0.0,
        "tags": 0.05,
        "fts": 0.30,
        "links": 0.10,
        "recency": 0.15,
        "semantic": 0.0,
        "sensitivity_penalty": 0.0
      },
      "line_anchors": {
        "start": 1,
        "end": 40,
        "heading": "# 2026-06-24 Jeep Overview Video Outline"
      },
      "snippet": "Narrow excerpt with only the lines needed to justify the match.",
      "mtime": "2026-06-24T18:12:00-04:00",
      "git_head": "abc1234",
      "sensitivity": {
        "level": "low",
        "labels": [],
        "cloud_snippet_allowed": true,
        "reason": "No configured sensitive folder/tag matched."
      },
      "recommended_action": "extend_existing_note",
      "confidence": "high",
      "warnings": []
    }
  ],
  "warnings": [],
  "decision_id": "2026-06-26T20:01:02.123456Z:cron:daily-digest:7b9f"
}
```

Required candidate fields:

- `path`
- `title`
- `score`
- `score_components`
- `line_anchors`
- `snippet`
- `mtime`
- `git_head`
- `sensitivity`
- `recommended_action`
- `confidence`
- `warnings`

`recommended_action` values:

- `extend_existing_note`
- `read_existing_note`
- `create_new_note`
- `update_existing_task`
- `no_confident_match`
- `needs_human_review`
- `no_action`

`confidence` values:

- `low`
- `medium`
- `high`

The `semantic` score component remains `0.0` or omitted from scoring in Phase 1
unless a Phase 2 Chroma lane is explicitly enabled. Keep the field in the schema
so Phase 2 can add vector recall without changing downstream consumers.

## Privacy and side-effect rules

Local retrieval and ranking may inspect the Obsidian vault locally, including
private folders, so that recall, duplicate prevention, and sensitivity labels are
accurate. Sensitive filtering is about reducing cloud exposure, not hiding local
data from the local indexer.

The cloud/main Hermes model should receive only narrow cited snippets from
retrieval results. Sensitive fertility, health, family, finance, or otherwise
private notes must not be included in broad cloud digests unless the user asked
for that context or the main agent has a narrow verified need.

Before any side effect that creates or updates an Obsidian note or Todoist task,
the main Hermes agent must:

1. Run retrieval preflight for the proposed read/write/reasoning task.
2. Inspect the returned candidates and warnings.
3. Read exact cited files and line ranges with normal file tools before editing
   or creating a task/note.
4. Prefer extending or updating a high-confidence existing artifact over creating
   a parallel artifact.
5. No-op, block, or ask for review when results are low-confidence,
   conflicting, stale, or unexpectedly sensitive.
6. Ensure the final action/outcome is attached to the decision log entry when
   implementation supports outcome updates.

The local model, if used for candidate summarization, must remain
side-effect-free: no file writes, no Git operations, no Todoist/calendar
mutations, no user-facing claims that side effects happened.

## Verification expectations for implementation lanes

A lane implementing this contract should add targeted tests or smoke checks for:

- state path resolution to `get_hermes_home() / "state" / "obsidian-index"`;
- SQLite schema creation and FTS5 availability;
- JSON response fields and enum values;
- JSONL decision logging;
- line-anchor extraction;
- sensitivity labeling and cloud-snippet suppression;
- no vault mutation during indexing/retrieval.

Docs-only updates to this contract can be checked by rendering this Markdown and
verifying it references the architecture note path above.
