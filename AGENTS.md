# AGENTS

## Docs Index (read on demand)

| File | When to read |
|------|--------------|
| `docs/runbook.md` | Setup, test/lint commands, bot deployment, env vars, known failures |
| `docs/architecture.md` | Before touching module boundaries or building the Telegram bot (`src/bot/`) |
| `.claude/skills/translate-paper/SKILL.md` | Translating a paper — the only translation procedure (CLI and bot) |
| GitHub issues labeled `task-queue` | Queued work and open review findings |

## Golden Principles

1. **No external LLM API.** Claude translates via the translate-paper skill; the bot reaches
   Claude only through the `claude -p` CLI. Enforced: ruff `TID251` bans `openai` and
   `anthropic` imports (`pyproject.toml`).
2. **Bot answers allowlisted chats only.** Updates from a chat ID outside
   `TELEGRAM_ALLOWED_CHAT_IDS` are dropped before any download or job. Enforced:
   `tests/test_bot.py::test_non_allowlisted_chat_gets_no_reply_and_no_download`.
3. **Headless Claude runs with a tool allowlist.** Paper text is untrusted input. Never
   `--dangerously-skip-permissions` or `bypassPermissions`; no web tools in the allowlist.
   Enforced: `tests/test_bot_runner.py` (argv, allowlist, protected-path denies, child env
   allowlist).
4. **Secrets come from the environment only.** `TELEGRAM_BOT_TOKEN`,
   `CLAUDE_CODE_OAUTH_TOKEN` live in `.env` (gitignored) or the host's secret store, never in
   code, logs, or Telegram replies. Enforced: `.gitignore`, `.claude/settings.json` deny.
5. **One source block → one translated block, `p.N` lines untouched.** Enforced:
   `thesis-translate verify` (exit 1 on mismatch); the bot exports and sends `_ko.hwpx`
   (`_ko.txt` if the export fails) only after verify passes (`tests/test_bot_runner.py::test_failed_verify_sends_no_document`).

## Working with Existing Code

- `src/core/` is pure (no I/O beyond the files it is handed, no Telegram, no subprocess to
  `claude`). The bot lives in `src/bot/` and calls the CLI/skill, never the reverse.
- Keep generated text, terms, reviews, table JSON and HWPX files out of commits.
  `extract` defaults to the current directory, `hwpx-tables` to the PDF's directory,
  `dual` to the source's and `hwpx` to the translation's. Do not clean them up unasked.
- Bulk edits on Korean text: Python with explicit UTF-8, never `sed`/`perl` with non-ASCII
  literals (they corrupt bytes on macOS).
- `extract` refuses to overwrite an existing `_en.txt` (hand cleanup lives there); `--force`
  only on a deliberate re-extract.

## Governance

- TDD required: add a failing test for each behavior change, then implement the minimum code.
- Do not mix structural and behavioral changes in a single commit.
- Run the full suite before committing (`uv run pytest`). Pre-commit runs ruff, mypy and
  pytest for Python changes.

## Language Policy

- Code, comments, commits, `docs/`, `AGENTS.md`, skills: English.
- CLI log messages, bot replies, `README.md`: Korean (existing convention).

## Maintenance

Edit this file only for stable, non-inferable guidance whose absence causes mistakes; prefer
fixing stale lines over appending, and move detail into `docs/`. Durable repo facts go here or
in `docs/`; personal preferences stay in auto-memory. Log notable behavior changes under
Updates (newest first, keep ~5).

## Updates

- 2026-12-31: Bot cleanup requires explicit shared temp paths. Telegram dispatch records
  allowlisted update IDs under `inbox/.telegram/` before side effects. Check unresolved
  messages manually (see `docs/runbook.md`) rather than retrying a whole handler.
- 2026-12-30: HWPX export accepts "Table 1 Title" (no separator) as a caption when the aligned
  block is "표 1 제목"; a Korean sentence stays prose. `extract` does not use this rule.
- 2026-12-25: References come from the tag tree in tag order, also from lists (`L` > `LI`)
  and from a column that starts above the heading; "Supporting Information" ends them.
- 2026-12-10: `extract` drops edge lines repeated across pages and text inside detected
  table grids; `polish --commas` removes the comma after connective endings; one-font
  bold headings get group/leaf levels in HWPX; `deploy.sh --auto` retries a commit until
  `.git/thesis-deployed-revision` records it with the bot running.
- 2026-12-09: The Telegram bot replies with `<stem>_ko.hwpx`, exported by the bot from the
  verified text (Claude prepares `<stem>_tables_ko.json` but does not export); a failed
  export falls back to `_ko.txt` with the reason.
- 2026-12-09: HWPX export uses academic table rules (open sides, heavy top/bottom, shaded
  header with a double rule), 11pt centered captions, 160% body spacing, and no running
  header; `hwpx --force` replaces output; empty pages get no marker. `verify` skips terms
  inside parenthetical citations.
- 2026-11-16: `terms-check` with no files checks verify's term files: `--source SRC` adds
  `<stem>_terms.json` to the glossary (`THESIS_TRANSLATE_GLOSSARY` honored); missing defaults skipped.
