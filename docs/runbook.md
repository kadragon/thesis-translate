# Runbook

## Setup (local)

- Python 3.12+, [uv](https://docs.astral.sh/uv/), poppler (`brew install poppler` → `pdftotext`, `pdfinfo`)

```bash
uv sync --all-extras
uv run pre-commit install
cp glossary.json.example glossary.json   # optional
```

## Check

| Command | Purpose |
|---------|---------|
| `uv run pytest` | Full suite with coverage (CI runs this) |
| `uv run pytest tests/test_alignment.py -k <name>` | One test |
| `uv run ruff check . && uv run ruff format --check .` | Lint + format check (CI) |
| `uv run mypy .` | Type check (CI) |

CI (`.github/workflows/ci.yml`) runs Ruff lint and format checks, mypy and the full suite
on every PR and push to `main`.

## CLI

```bash
uv run thesis-translate extract paper.pdf --start-page 174 [--first-pdf-page 2] [--force]
uv run thesis-translate verify paper_en.txt paper_ko.txt [--glossary g.json]
uv run thesis-translate terms-check glossary.json paper_terms.json  # exit 1 on conflict, 0 for identical duplicates
uv run thesis-translate terms-check --source paper_en.txt  # verify's term files; no args: glossary only
uv run thesis-translate format paper_ko.txt
uv run thesis-translate polish --commas paper_ko.txt   # drop the comma after 하며, / 하고, …
uv run thesis-translate dual paper_en.txt paper_ko.txt
uv run thesis-translate hwpx-tables paper.pdf -o paper_tables.json
uv run thesis-translate hwpx paper.pdf paper_en.txt paper_ko.txt [--tables t.json] [--force]
```

No HWPX renderer ships with the repo, and none is assumed on the host. Tests check the
OWPML structure; for a visual check, open the file in Hangul (`open paper_ko.hwpx` on
macOS) and look at tables, heading levels, and the bibliography box.

Full translation procedure: `.claude/skills/translate-paper/SKILL.md`.

## Telegram Bot

```bash
set -a; source .env; set +a      # TELEGRAM_BOT_TOKEN, TELEGRAM_ALLOWED_CHAT_IDS
uv run thesis-translate-bot      # long polling; Ctrl+C to stop
```

It exits 1 with a Korean message if the token or allowlist is missing. Accepted PDFs land in
`inbox/<stem>.pdf`, wait in an in-memory queue, and run one at a time through `claude -p`
in `/jobs/<id>/work` when the bot runs as root or in the startup directory otherwise
(start the bot from the repo root).

### Container (deployment)

```bash
cp .env.example .env        # fill in the three values; stays on the host
claude setup-token          # on a logged-in machine → CLAUDE_CODE_OAUTH_TOKEN
test -f glossary.json || echo '[]' > glossary.json; chmod 0644 glossary.json   # bind-mounted
docker compose up -d --build
docker compose logs -f thesis-bot   # job lines: exit code, cost, 거부된 도구 호출 N건
```

`docker-compose.yml` mirrors a plain `docker run --env-file .env --restart unless-stopped`
with a glossary bind mount and no `init` (see below). Recreating the container drops
the inbox and outputs. Copy needed results first, replacing `<stem>` with the stored PDF stem.
`docker compose cp "thesis-bot:/app/outputs/<stem>/" .`.

Install util-linux `flock` on the deployment host. Both manual and timer runs lock the
checkout directory through the revision write. If another run holds the lock, the
timer exits 0 and a manual run exits 75. Other lock errors stop either run before
the checkout changes.

Deployment is pull-based: a user systemd timer on the bot's server
(`deploy/thesis-deploy.timer`) runs `scripts/deploy.sh --auto` 5 min after boot and
5 min after each run finishes. No
self-hosted runner: this repo is public, and a fork PR could point a workflow at one. An
auto run deploys only when `origin/main` is not the running deployed revision (below), CI's push run for that
commit (`gh run list`, needs `gh auth` on the server) concluded `success`, and no
translation job is running; otherwise it exits 0 and the next run tries again.
Whether a commit is deployed is judged from `.git/thesis-deployed-revision`, written only
after the new container runs: an auto run skips `origin/main` only when that file names
it and the bot is running, so a failed build, wait timeout, or start retries the same
commit on the next run. A stopped bot is eligible for redeployment even at the recorded
revision. To keep it down, stop the timer first
(`systemctl --user stop thesis-deploy.timer`). Run
`scripts/deploy.sh` by hand to deploy `origin/main` at once (no CI check). Either way it
refuses to run off `main`, with local changes, or without `.env`. It fast-forwards `main`
and checks that `HEAD` matches the fetched target before building.
Auto mode checks for jobs using the updated Compose file before building. Both modes
check again after building, before replacing either bot. A failed probe stops the
swap unless a fresh query confirms the container stopped. The script checks both
the Compose service and a legacy `docker run` container named `thesis-bot`. A nonempty
`/jobs` means a job is running. For legacy images without `/jobs`, a live child of PID 1
also counts as busy. This check cannot see a queued job or work between subprocesses.

The old bot keeps serving during the build. While busy, the script polls every minute
or for the remaining wait time, whichever is shorter. It exits with an error after
`DEPLOY_WAIT_SECONDS` of sleeps (default 5 h). Once idle, it removes the legacy
container if present before starting Compose. A failed removal stops the deploy
so two bots cannot poll the same token. A job that arrives in the seconds between the last check and the
swap is still lost. Check `journalctl --user -u thesis-deploy -n 50` and
`docker compose logs --tail=100 thesis-bot` after a deploy.

Timer setup (once, as the checkout owner; needs lingering, `loginctl enable-linger`):

```bash
cp deploy/thesis-deploy.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now thesis-deploy.timer
```

The unit assumes the checkout at `~/Dev/thesis-translate`; edit `ExecStart` otherwise.

What the image guarantees:

- The bot runs as root (PID 1) and gives each job its own UID (20000 + n, unique within one
  bot process; a restart starts at 20000 again after deleting leftover `/jobs/*` and job-UID
  files in shared tmp dirs) and `/jobs/<id>/{work,home,tmp}` (`src/bot/workspace.py`). The
  workdir links read-only into `/app`; HOME is a copy of the root-owned template `/opt/claude-home/.claude` (settings and
  the `prod@kadragon` plugin for kr-style; the bot exits 1 at startup when it is missing);
  `claude` lives in root-owned `/opt/claude/bin`.
- `/app`, `.venv`, `inbox/`, and `outputs/` are root-owned 0755. After Claude succeeds,
  the bot sweeps the job UID and copies regular files in `OUTPUT_SUFFIXES` (no symlinks,
  at most 100 MiB each) to `/app/outputs/<stem>/` for verification. It copies the finished
  HWPX separately. Final cleanup removes the UID's files in `/tmp`, `/var/tmp`, `/dev/shm`
  and removes `/jobs/<id>`.
- `.env` is never in the image (`.dockerignore`); secrets arrive via `--env-file`, and the
  runner passes only `CHILD_ENV_KEYS` plus job-specific overrides to Claude.
- The bot is PID 1 (`CMD` runs the venv entry point, no `uv run` parent) and calls
  `prctl(PR_SET_DUMPABLE, 0)` at startup, so no child can read `/proc/1/environ` (the
  token). `docker exec` shells inherit the container env, so do not judge this from an exec
  shell's own `/proc/self/environ`.
- `docker stop` exits cleanly: the bot handles SIGTERM itself (no tini — an init process
  would hold the token in a readable environ) and reaps each job's process group.
- `glossary.json` is bind-mounted from the server checkout (`docker-compose.yml`) so terms
  added over Telegram survive a rebuild; `deploy.sh` creates it as `[]` when missing (a
  missing mount source would become a directory) and sets 0644, so jobs can read but not
  write it (Compose refuses to start rather than create a missing source). The bot rewrites
  it in place (same inode). Edit it on the host in place too (`$EDITOR` without atomic
  save, or `cat new > glossary.json`); a rename-based save leaves the container on the old
  inode until `docker compose restart thesis-bot`.
- Workdir steering files are neutralized: root-owned `CLAUDE.local.md`, `.python-version`, `UV_NO_CONFIG=1` (ignores `uv.toml`),
  `--strict-mcp-config` (ignores `.mcp.json`), and `verify` runs with `python -P` (a dropped
  `json.py` cannot shadow stdlib).
- Claude Code version is pinned (`CLAUDE_CODE_VERSION` build arg).

Manual check (2026-11-09, Docker 29.8.2, Claude Code 2.1.319): a script run as PID 1 in the
image prepared two jobs through `build_isolation`. As job A's UID, writing to `/app`,
`/app/src`, `/app/outputs`, `/app/inbox`, `/jobs`, `/jobs/<A>`, `/opt/claude-home/.claude`,
`/opt/claude/bin/claude`, `glossary.json`, and job B's `work`/`home`/`tmp` all failed;
`claude --version`, `claude plugin list` (shows `prod`), and `uv run thesis-translate`
worked. A `setsid`'d `sleep`, a `/tmp` file, and an `_en.txt` symlink to `/etc/shadow` left
by job A were gone after sweep/collect/discard: no UID-A process, no `/jobs/<A>`, and
`outputs/a/` held only a root-owned 0644 `a_ko.txt`. Rerun after changing the Dockerfile or
`src/bot/workspace.py`.

Not configured: network egress limits. If the host allows it, restrict outbound traffic to
`api.anthropic.com`, `api.telegram.org`, and the Claude auth endpoints.

Local run without Docker: start from the repo root so the skill finds `glossary.json` and
`<stem>_*.txt` (the model then has your full user rights — prefer the container). Without
root there is no per-job isolation, and unless the bot is PID 1 no stray cleanup between
jobs either: a `setsid`'d leftover of a timed-out job can keep writing in the shared workdir
while the next job runs.

## Environment Variables

| Variable | Required | Purpose |
|----------|----------|---------|
| `TELEGRAM_BOT_TOKEN` | bot | Bot API token from @BotFather |
| `TELEGRAM_ALLOWED_CHAT_IDS` | bot | Comma-separated chat IDs the bot serves; everyone else is ignored |
| `CLAUDE_CODE_OAUTH_TOKEN` | bot (server) | Headless Claude auth from `claude setup-token` |
| `THESIS_TRANSLATE_GLOSSARY` | optional | Shared CLI glossary (default `glossary.json` at repo root). The bot sets the job snapshot path. |
| `THESIS_TRANSLATE_PLAIN_LOG` | optional | `1` selects plain CLI logs. The bot sets it for verification and export. |
| `DEPLOY_WAIT_SECONDS` | optional | Post-build wait budget for `deploy.sh` (default 18000 seconds) |

Bot template: `.env.example`. Keep real values in `.env` (gitignored, excluded from the image)
or the host's secret store. Find a chat ID by sending
the bot a message and reading `message.chat.id` from `getUpdates`.

## Common Failures

**`텍스트가 없는 쪽이 …` from `extract`** — no pages or more than half the extracted
pages lack text before cleanup. Check `--first-pdf-page`; scans need external OCR.

**`… 파일이 이미 있습니다` from `extract`** — `<stem>_en.txt` exists and may hold hand cleanup.
Use `--force` only for a deliberate re-extract.

**`PDF 추출 실패`** — check the PDF path and Poppler installation. For a failed
`pdftotext` run, check its stderr in the message when available.

**Garbled Korean after a shell edit** — `sed`/`perl` with non-ASCII literals on macOS. Redo the
edit in Python with explicit UTF-8.

**Bot: a translation step silently skipped** — the job log line shows `거부된 도구 호출 N건`
with N > 0: the tool allowlist (`ALLOWED_TOOLS` in `src/bot/runner.py`) blocked it. Add the
narrowest matching entry plus a test.

**Bot: file too large** — the bot rejects reported sizes over 20 MiB before download.
Above 50 MiB or on upload failure, retrieve the selected file from the server path in
the reply. TXT fallback applies to export failures only.

**Bot: `업데이트 수신 실패(연속 N회)`** — `getUpdates` failed; the loop retries in 5 s and the
offset is kept. Connection resets, dropped connections, timeouts, and
Telegram 5xx log at INFO; WARNING appears from the 3rd consecutive failure (outage) or at once
for a 4xx (401 bad token, 409 another poller on the same token).

**Bot reports an update that needs review** — check the job logs, inbox,
outputs and glossary before asking for a fresh message. An interrupted handler
may have completed its work, even when its reply failed. The bot never
automatically repeats that handler. For an allowlisted message the bot records
its chat and message IDs in `inbox/.telegram/updates.sqlite3` before dispatch.
The same process clears both IDs after successful handling and a successful
poll with a higher offset. A restart before that poll leaves a warning even
if the job succeeded. An interruption during download leaves the update
eligible for redelivery. To locate unresolved messages, run this read-only
query on that database in the bot's private environment.

```sql
SELECT bot, update_id, chat_id, message_id FROM updates WHERE chat_id IS NOT NULL;
```

The journal stores no message body, document, or token. A new claim prunes
receipts older than 48 hours, including unresolved ones. Recreating the container
removes the journal along with the inbox. The in-memory queue is lost even
on process restart. Receipts prevent duplicate dispatch while retained and
cannot establish whether a job finished or a reply arrived.

**Compose: `bind source path does not exist: …/glossary.json`** — deploy with
`scripts/deploy.sh`, or create the file first (see *Container (deployment)*).
