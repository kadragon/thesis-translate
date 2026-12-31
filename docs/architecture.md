# Architecture

## Source Layout

| Path | Role | May import |
|------|------|-----------|
| `src/core/pdf_extractor.py` | PDF metadata and `pdftotext -bbox-layout` → cleaned paragraph blocks with `p.N` markers, with text-layer checks | `core`, `utils`, stdlib |
| `src/core/alignment.py` | Block I/O and `verify` checks (structure, numbers, percentage units, figure refs, terms) | `utils`, stdlib |
| `src/core/polish.py` | Remove connective commas while preserving glossary phrases | stdlib |
| `src/core/paper_pdf.py` | PDF bibliography, text headings, native table grids and references | stdlib, `pdfplumber`, `pdfminer` |
| `src/core/hwpx_export.py` | Academic HWPX styling and assembly | `core`, stdlib, `python-hwpx` |
| `src/hwpx_cli.py` | Aligned HWPX export and table JSON commands | `core`, `utils`, stdlib, `python-hwpx` |
| `src/utils/` | Output formatting, Rich logging, UTF-8 text reads | stdlib, `rich` |
| `src/main.py` | `thesis-translate` CLI for extract, verify, terms-check, format, polish, dual and HWPX commands | `core`, `utils`, `hwpx_cli`, stdlib |
| `src/bot/` | Telegram bot: `config` (env), `telegram_api` (urllib client), `handler` (allowlist, PDF/size checks), `intake` (download, stem), `jobs` (queue), `updates` (local receipts), `runner`, `workspace`, `glossary`, `main` (poll loop, wiring) | `main`, `core`, `utils`, stdlib |

Dependency direction: `bot` → `main`/`core`/`utils`. `core` never imports `bot` or `main`.

## Translation Is a Skill, Not Code

The translation step (term table, block-by-block translation, accuracy review, kr-style
polish) is a procedure in `.claude/skills/translate-paper/SKILL.md` that Claude Code executes.
Python extracts blocks, checks terms and translations, and handles mechanical edits and output.
HWPX export consumes the same aligned text and assembles native tables from the PDF
grid and optional translated table JSON. It reads the original references from the PDF.
Any new translation entry point drives the skill.

## Telegram Bot — decided constraints

Decided on 2026-11-09: headless `claude -p`, runs on a separate server/container, allowlisted
chat IDs only.

```
Telegram ──long poll──▶ src/bot (receive, allowlist, queue)
                           │ one job at a time
                           ▼
                  inbox/<stem>.pdf  (gitignored)
                           │ isolated workdir or shared CWD
                           ▼
          claude -p … --allowedTools …  (request on stdin)
                           │ runs extract → … → verify → format
                           ▼
          bot: verify → hwpx export (fallback: <stem>_ko.txt)
                           │
                           ▼
          <stem>_ko.hwpx ──sendDocument──▶ same chat
```

- **Transport**: long polling (`getUpdates`); no public endpoint or webhook needed.
  `poll_once` processes each batch in ID order, skipping IDs below the offset.
  After two idle days the next poll omits the offset so that a new ID sequence
  after a week of inactivity can start lower. After the allowlist gate, the bot
  checks SQLite for the bot username and update ID before downloading. It commits
  a receipt after preparation and before any enqueue, glossary edit or reply.
  An interrupted download can be redelivered. A claimed ID is skipped even on
  restart with the same inbox. A receipt write failure
  aborts the poll without advancing its caller's offset. A handler exception
  leaves the message locator for manual review and later updates can proceed.
  Only the file transfer retries once on transient errors, independently of
  the existing `getFile` timeout retry. Never retry a whole handler on a lost reply.
  Receipts expire on the next claim after two days, beyond Telegram's
  [24-hour delivery window](https://core.telegram.org/bots/api#getting-updates).
- **Access**: drop any update whose chat ID is not in `TELEGRAM_ALLOWED_CHAT_IDS` before
  downloading anything (golden principle 2).
- **Input**: accept `application/pdf` or a case-insensitive `.pdf` filename. Reject a
  reported size over 20 MiB before download.
- **Queue**: one translation at a time; a paper takes minutes to hours on one subscription.
  The skill's file contract (`<stem>_*.txt`, `glossary.json`) resolves against the CWD: the
  job's own workdir in root mode, the startup directory otherwise. The intake reply is the only
  message before work starts: receipt, page count and estimate when available (`pdfinfo`,
  `MINUTES_PER_PAGE`), and either "starting now" or the queue position. Only a job that
  waited (`Job.waited`) gets a separate start notice from the runner.
- **Claude invocation** (`src/bot/runner.py`): `build_claude_argv()` is the single argv
  source — `claude -p --output-format json --permission-mode dontAsk
  --no-session-persistence --allowedTools … --disallowedTools WebFetch WebSearch`; the prompt
  goes in on stdin (the variadic tool flags would swallow a positional prompt). `dontAsk`
  denies anything off the list. `ALLOWED_TOOLS` includes `Bash(uv run python:*)` and
  `Bash(python3:*)` for the skill's UTF-8 edits and the kr-style audit — arbitrary code,
  acceptable only inside the container. `DISALLOWED_TOOLS` also denies Edit/Write on
  `PROTECTED_PATHS` (code, tests, harness, `glossary.json`, `.env`) and `Read(./.env)`;
  deny beats allow. The child env is the `CHILD_ENV_KEYS` allowlist (no `TELEGRAM_*`).
  Also `--strict-mcp-config`; `verify` runs as `python -P`. The bot process is
  non-dumpable (`disable_dumpable`, `prctl`) so no child can read its environ. Python can
  bypass path denies; per-job isolation (below) is what contains it.
  Claude runs via `run_in_group` (new session); its whole process group is killed and
  reaped after it exits or times out. Hostile code can `setsid` out of the group, so as
  PID 1 in shared mode the runner also sweeps its UID (`kill_same_uid_strays`).
  Root mode sweeps the job UID instead. Runner notices sent through `_send`
  pass through `ClaudeRunner._redact` (`SECRET_ENV_KEYS` values and
  `sk-ant-…` tokens). Notifier failures are logged; a failed upload falls back to a text
  message naming the server-side file.
  Claude timeout 4 h, verification and export 5 min each. The log line counts
  `permission_denials` and logs each one (`Tool: command`,
  redacted, clipped): a non-zero count means the allowlist blocked a step. The prompt lists the
  allowed Bash prefixes and tells the model to rephrase a denied command rather than stop —
  without it, one denied `P=…; pdfinfo …` made a run abandon the job before `extract`.
- **Isolation (root mode, `src/bot/workspace.py`)**: when the bot runs as root,
  `build_isolation` gives each job a distinct UID (from 20000 per bot process) and
  `/jobs/<id>/{work,home,tmp}`: `work` holds symlinks to the read-only checkout entries the
  skill needs plus a copy of the PDF; `home` is seeded from `/opt/claude-home/.claude`. Claude
  and `verify` run as that UID (`extra_groups=[]`). After Claude succeeds and the UID
  sweep runs, the bot copies files in `OUTPUT_SUFFIXES` (including translated table JSON,
  regular files only, `O_NOFOLLOW` via a dir fd) into root-owned `outputs/<stem>/`.
  After verification and delivery or on failure, the bot removes `/jobs/<id>` and the UID's
  files in `/tmp`, `/var/tmp` and `/dev/shm`. Non-root runs keep the shared-CWD mode below and
  warn at startup. The `Dockerfile` runs the bot as root, so the container always uses root
  mode. Design: `docs/design/per-job-isolation.md`; image guarantees and the manual check:
  `docs/runbook.md`.
- **Stem**: `sanitize_stem` keeps the base name only, maps unsafe characters to `_`, strips
  leading `-`/`.` (no CLI flags), caps the stem at 150 UTF-8 bytes. Intake reserves stems
  for queued and running jobs, inbox PDFs, source and translated text files, and isolated
  output directories. In shared mode it also checks for an HWPX export, original and
  translated table JSON, paper terms and review notes. On collision it appends
  `_<job_id>`, then a counter if needed, checking each candidate before download.
- **Content check**: after download the file must carry `%PDF-` in its first 1024 bytes;
  otherwise it is deleted and the user told.
- **Result gate** (`ClaudeRunner._deliver`): require exit 0, a nonempty Claude JSON object
  without an error and `<stem>_ko.txt`. Run `python -P -m src.main verify` in the output
  directory (shared CWD for non-root), and only on exit 0 run
  `python -P -m src.main hwpx` on the verified text (with `<stem>_tables_ko.json` when Claude
  wrote one; root mode: as the job UID, output built in the job workdir and copied out
  alone) and upload `<stem>_ko.hwpx` with `sendDocument`. If the export fails, upload the
  verified `<stem>_ko.txt` and send the reason; a `_ko.hwpx` left by Claude or an earlier
  run must be removed before export. Removal failure also triggers TXT fallback.
  Uploads are multipart with a 50 MiB cap; then the
  `term → 번역어` lines of Claude's final message follow as glossary suggestions (the
  prompt skips the step-8 report), nothing when there are none. A failed `verify` sends a
  Korean reason and no document (golden principle 5).
- **Scans**: `extract` refuses image-only PDFs; relay that message — OCR is out of scope.
- **Glossary over Telegram** (`src/bot/glossary.py`): text from an allowlisted chat made of
  `English → 한국어` lines (the suggestion reply's shape) adds new terms to `glossary.json`
  and skips existing ones (case-insensitive); `/glossary` lists entries (up to
  4096 chars per message), `/update term → 번역어` changes and `/delete term` removes entries, one per
  line. An unreadable file is reported and never overwritten. Jobs still cannot edit it
  (`PROTECTED_PATHS`); only the bot process writes it, in place. A `/cmd@name` naming
  another bot (checked against `getMe` at startup) is dropped without a reply. Edits hold
  `Glossary.lock`; each job gets a copy taken under that lock — in root mode a root-owned
  0644 file in its workdir instead of a link, in non-isolated mode a temp file removed after
  the job — and `THESIS_TRANSLATE_GLOSSARY` in the job env points the CLI (in-job calls and
  the bot's `verify`) at it; the repo-root default would read the live file. A mid-job
  Telegram edit never hands `verify` a half-written file; the job keeps the glossary it
  started with. Not covered: in non-isolated mode Claude's own `Read` of `glossary.json`
  still sees the live file, and host-side edits take no lock (a host editor cannot honor an
  in-process lock), so edit on the host only while no job is starting.

Client library: none — `src/bot/telegram_api.py` calls the Bot API with stdlib `urllib`
(no new dependency; the bot needs only `getMe`, `getUpdates`, `sendMessage`, file download/upload).
The allowlist must not be empty: `load_config` refuses to start otherwise.

The queue is in memory: a restart drops queued jobs (the PDFs stay in `inbox/`).

The bot prompt skips the optional `_dual.txt` file.
