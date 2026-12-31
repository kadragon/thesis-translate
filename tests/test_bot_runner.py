"""Tests for the headless ``claude -p`` job runner."""

import contextlib
import dataclasses
import inspect
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.bot.glossary import Glossary
from src.bot.jobs import Job
from src.bot.runner import (
    ALLOWED_TOOLS,
    JOB_TIMEOUT_SECONDS,
    ClaudeRunner,
    build_claude_argv,
    build_prompt,
    kill_same_uid_strays,
    run_in_group,
)
from src.bot.workspace import Isolation, JobSpace

OWNER = 111
TIMEOUT_BOUND_SECONDS = 10
JOB = Job("j1", OWNER, "Lacy 2022.pdf", "Lacy 2022", Path("inbox/Lacy 2022.pdf"))
RUN_SIGNATURE = inspect.signature(run_in_group)


@pytest.fixture(autouse=True)
def _prevent_host_process_sweep(monkeypatch):
    # Even if pytest itself runs as PID 1, never scan or signal host processes.
    monkeypatch.setattr("src.bot.runner.kill_same_uid_strays", lambda: 0)


class FakeNotifier:
    def __init__(self):
        self.messages: list[tuple[int, str]] = []
        self.documents: list[tuple[int, Path, str]] = []

    def send_message(self, chat_id, text):
        self.messages.append((chat_id, text))

    def send_document(self, chat_id, path, caption):
        self.documents.append((chat_id, path, caption))


class FakeRun:
    """Records subprocess calls; answers each with the next scripted result."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, argv, **kwargs):
        # Reject any call the real default runner would reject (e.g. no ``input``).
        RUN_SIGNATURE.bind(argv, **kwargs)
        self.calls.append((argv, kwargs))
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        if callable(result):
            return result(argv, kwargs)
        return result


def _claude_ok(text="보고: 완료", **extra):
    payload = {"type": "result", "is_error": False, "result": text, **extra}
    return subprocess.CompletedProcess([], 0, stdout=json.dumps(payload), stderr="")


def _runner(tmp_path, run, env=None):
    notifier = FakeNotifier()
    runner = ClaudeRunner(notifier, workdir=tmp_path, run=run, env=env or {})
    return runner, notifier


# --- argv: golden principle 3 ---------------------------------------------


def test_argv_is_headless_with_dont_ask_and_json_output():
    argv = build_claude_argv()

    assert argv[:2] == ["claude", "-p"]
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert argv[argv.index("--output-format") + 1] == "json"


def test_argv_ignores_project_mcp_servers():
    # A job could drop a .mcp.json into the shared workdir for the next job.
    assert "--strict-mcp-config" in build_claude_argv()


def test_argv_never_bypasses_permissions():
    joined = " ".join(build_claude_argv())

    assert "--dangerously-skip-permissions" not in joined
    assert "bypassPermissions" not in joined


def test_argv_allows_exactly_the_tool_allowlist():
    argv = build_claude_argv()
    start = argv.index("--allowedTools") + 1
    end = argv.index("--disallowedTools")

    assert tuple(argv[start:end]) == ALLOWED_TOOLS


def test_allowlist_has_no_web_tools_and_denies_them_explicitly():
    argv = build_claude_argv()
    denied = argv[argv.index("--disallowedTools") + 1 :]

    assert not any(tool.startswith(("WebFetch", "WebSearch")) for tool in ALLOWED_TOOLS)
    assert {"WebFetch", "WebSearch"} <= set(denied)


@pytest.mark.parametrize(
    "rule",
    [
        "Edit(./src/**)",
        "Write(./src/**)",
        "Edit(./.claude/**)",
        "Write(./.claude/**)",
        "Edit(./glossary.json)",
        "Write(./.venv/**)",
        "Write(./.mcp.json)",
        "Write(./pyproject.toml)",
        "Read(./.env)",
    ],
)
def test_repo_code_config_and_secrets_are_denied(rule):
    argv = build_claude_argv()

    assert rule in argv[argv.index("--disallowedTools") + 1 :]


def test_allowlist_python_entries_are_the_only_arbitrary_code_paths():
    # The skill's UTF-8 bulk edits and kr-style audit need Python; the container
    # is the sandbox for that (docs/architecture.md). Nothing else runs freely.
    bash = {tool for tool in ALLOWED_TOOLS if tool.startswith("Bash")}

    assert bash == {
        "Bash(uv run thesis-translate:*)",
        "Bash(pdftotext:*)",
        "Bash(pdfinfo:*)",
        "Bash(head:*)",
        "Bash(uv run python:*)",
        "Bash(python3:*)",
    }


def test_prompt_lists_allowed_bash_and_says_denials_are_not_fatal():
    # A remote run hit denials for `pdfinfo` and `P=…; …` compound commands, then
    # concluded Bash was off entirely and gave up before `extract`.
    prompt = build_prompt(JOB)

    for prefix in ("uv run thesis-translate", "pdftotext", "pdfinfo", "head"):
        assert f"`{prefix}`" in prompt
    assert "one plain command per call" in prompt
    assert "denied" in prompt
    assert "do not stop" in prompt


def test_prompt_forbids_working_around_web_and_protected_path_denials():
    # "Rephrase a denied command" must not read as "reach the same goal via python3":
    # paper text is untrusted (golden principle 3).
    prompt = build_prompt(JOB)

    assert "never retry it through Python or another tool" in prompt


def test_prompt_limits_final_message_to_glossary_suggestions_or_failure():
    # The Telegram reply is the translation plus term suggestions, not a step report.
    prompt = build_prompt(JOB)

    assert "Run step 8's `format` as usual, but skip its report" in prompt
    assert "only the suggested glossary additions" in prompt
    assert "empty" in prompt
    assert "If the job fails" in prompt


def test_prompt_names_skill_pdf_and_stem_and_forbids_glossary_edits():
    prompt = build_prompt(JOB)

    assert "translate-paper" in prompt
    assert "inbox/Lacy 2022.pdf" in prompt
    assert "Lacy 2022_ko.txt" in prompt
    assert "glossary.json" in prompt


def test_prompt_asks_for_hwpx_tables_but_leaves_the_export_to_the_bot():
    prompt = build_prompt(JOB)

    assert "Lacy 2022_tables_ko.json" in prompt
    assert "Lacy 2022_ko.hwpx" in prompt
    assert "do not run `hwpx`" in prompt


# --- running ---------------------------------------------------------------


def test_runner_announces_start_and_runs_claude_from_workdir(tmp_path):
    run = FakeRun(_claude_ok())
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    argv, kwargs = run.calls[0]
    assert argv == build_claude_argv()
    assert kwargs["cwd"] == tmp_path
    assert kwargs["input"] == build_prompt(JOB)
    assert kwargs["timeout"] == JOB_TIMEOUT_SECONDS
    # Intake already said translation starts now; only the failure report follows.
    assert "번역을 시작합니다" not in notifier.messages[0][1]


def test_waited_job_is_told_its_turn_has_come(tmp_path):
    run = FakeRun(_claude_ok())
    runner, notifier = _runner(tmp_path, run)

    runner(dataclasses.replace(JOB, waited=True))

    assert "번역을 시작합니다" in notifier.messages[0][1]


def test_child_env_is_an_allowlist_without_bot_or_other_secrets(tmp_path):
    run = FakeRun(_claude_ok())
    env = {
        "TELEGRAM_BOT_TOKEN": "secret",
        "TELEGRAM_ALLOWED_CHAT_IDS": "111",
        "AWS_SECRET_ACCESS_KEY": "aws",
        "CLAUDE_CODE_OAUTH_TOKEN": "oauth",
        "PATH": "/usr/bin",
        "HOME": "/home/bot",
        "UV_NO_SYNC": "1",
        "UV_NO_CONFIG": "1",
    }
    runner, _ = _runner(tmp_path, run, env)

    runner(JOB)

    assert run.calls[0][1]["env"] == {
        "CLAUDE_CODE_OAUTH_TOKEN": "oauth",
        "PATH": "/usr/bin",
        "HOME": "/home/bot",
        "UV_NO_SYNC": "1",
        "UV_NO_CONFIG": "1",
    }


@pytest.mark.parametrize(("code", "is_error"), [(1, True), (0, True), (1, False)])
def test_claude_error_result_is_reported(tmp_path, code, is_error):
    _write_outputs(tmp_path)
    payload = {"type": "result", "is_error": is_error, "result": "스캔본입니다."}
    result = subprocess.CompletedProcess([], code, stdout=json.dumps(payload))
    run = FakeRun(result, _verify(0), _hwpx())
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    last = notifier.messages[-1][1]
    assert "번역하지 못했습니다" in last
    assert "스캔본입니다." in last
    assert notifier.documents == []


def test_claude_crash_without_json_reports_stderr_tail(tmp_path):
    run = FakeRun(subprocess.CompletedProcess([], 2, stdout="", stderr="auth failed\n"))
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    assert "auth failed" in notifier.messages[-1][1]


def test_timeout_is_reported(tmp_path):
    run = FakeRun(subprocess.TimeoutExpired(["claude"], JOB_TIMEOUT_SECONDS))
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    assert "시간" in notifier.messages[-1][1]


def test_missing_claude_binary_is_reported(tmp_path):
    run = FakeRun(FileNotFoundError("claude"))
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    assert "claude" in notifier.messages[-1][1]


def test_long_failure_text_is_truncated_to_telegram_limit(tmp_path):
    payload = {"type": "result", "is_error": True, "result": "가" * 10_000}
    run = FakeRun(subprocess.CompletedProcess([], 1, stdout=json.dumps(payload)))
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    assert len(notifier.messages[-1][1]) <= 4096  # noqa: PLR2004 - Telegram limit


# --- result gate: golden principle 5 ----------------------------------------


def _verify(code, output=""):
    return subprocess.CompletedProcess([], code, stdout=output, stderr="")


def _hwpx(code=0, output=""):
    """Scripted ``hwpx`` export: on success it writes the ``-o`` file."""

    def export(argv, _kwargs):
        if code == 0:
            Path(argv[argv.index("-o") + 1]).write_bytes(b"PK hwpx")
        return subprocess.CompletedProcess([], code, stdout=output, stderr="")

    return export


def _write_outputs(tmp_path, stem="Lacy 2022"):
    (tmp_path / f"{stem}_en.txt").write_text("  p.1\n\n  Body.\n", encoding="utf-8")
    ko = tmp_path / f"{stem}_ko.txt"
    ko.write_text("  p.1\n\n  본문.\n", encoding="utf-8")
    return ko


def test_verified_translation_is_exported_and_sent_as_hwpx_then_report(
    tmp_path, monkeypatch
):
    # Distinct limits make a swapped or shared timeout visible.
    monkeypatch.setattr("src.bot.runner.VERIFY_TIMEOUT_SECONDS", 11)
    monkeypatch.setattr("src.bot.runner.EXPORT_TIMEOUT_SECONDS", 22)
    _write_outputs(tmp_path)
    run = FakeRun(
        _claude_ok("보고: 10쪽\n- unlearning → 탈학습\n"), _verify(0), _hwpx()
    )
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    for (argv, options), timeout in zip(run.calls[1:], (11, 22), strict=True):
        assert argv[0] == sys.executable
        assert options["input"] == ""
        assert options["timeout"] == timeout
        assert options["env"]["THESIS_TRANSLATE_PLAIN_LOG"] == "1"
        assert options["env"]["HWPX_NO_UPDATE_CHECK"] == "1"
        assert options["capture_output"] is True
        assert options["text"] is True
        assert options["check"] is False
        assert not {"user", "group", "extra_groups"}.intersection(options)

    argv, kwargs = run.calls[1]
    assert argv[-3:] == ["verify", "Lacy 2022_en.txt", "Lacy 2022_ko.txt"]
    # -P: a model-written json.py in the workdir must not shadow the stdlib.
    assert argv[1:4] == ["-P", "-m", "src.main"]
    assert kwargs["cwd"] == tmp_path
    hwpx = tmp_path / "Lacy 2022_ko.hwpx"
    argv, kwargs = run.calls[2]
    assert argv[1:8] == [
        "-P",
        "-m",
        "src.main",
        "hwpx",
        "inbox/Lacy 2022.pdf",
        "Lacy 2022_en.txt",
        "Lacy 2022_ko.txt",
    ]
    assert argv[argv.index("-o") + 1] == str(hwpx)
    assert "--force" in argv
    assert "--tables" not in argv
    assert kwargs["cwd"] == tmp_path
    assert notifier.documents == [(OWNER, hwpx, "Lacy 2022.pdf 번역본")]
    assert notifier.messages[-1] == (OWNER, "용어집 추가 제안:\n- unlearning → 탈학습")


def test_long_suggestions_arrive_in_order_without_clipping(tmp_path):
    _write_outputs(tmp_path)
    terms = [f"source expression {i} → 번역어 {i}" for i in range(200)]
    run = FakeRun(_claude_ok("\n".join(terms)), _verify(0), _hwpx())
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    messages = [text for _, text in notifier.messages]
    assert all(len(text) <= 4096 for text in messages)  # noqa: PLR2004
    assert "\n".join(messages).splitlines() == ["용어집 추가 제안:", *terms]


def test_empty_final_message_sends_nothing_after_document(tmp_path):
    ko = _write_outputs(tmp_path)
    run = FakeRun(_claude_ok("용어집 추가 제안 없음."), _verify(0), _hwpx())
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    hwpx = ko.with_suffix(".hwpx")
    assert notifier.documents == [(OWNER, hwpx, "Lacy 2022.pdf 번역본")]
    assert notifier.messages == []


def test_failed_verify_sends_no_document(tmp_path):
    _write_outputs(tmp_path)
    run = FakeRun(_claude_ok(), _verify(1, "p.3: 문단 수 4 != 5\n"))
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    assert [argv[-3] for argv, _ in run.calls[1:]] == ["verify"]  # no export
    assert notifier.documents == []
    last = notifier.messages[-1][1]
    assert "검증" in last
    assert "p.3: 문단 수 4 != 5" in last


def test_interrupted_verify_does_not_release_the_translation(tmp_path):
    _write_outputs(tmp_path)
    run = FakeRun(_claude_ok(), _verify(-signal.SIGKILL), _hwpx())
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    assert notifier.documents == []
    assert "검증" in notifier.messages[-1][1]


def test_failed_hwpx_export_sends_the_txt_and_says_why(tmp_path):
    ko = _write_outputs(tmp_path)
    # A file from an earlier run must not pass for this job's export.
    (tmp_path / "Lacy 2022_ko.hwpx").write_bytes(b"stale")
    run = FakeRun(_claude_ok(), _verify(0), _hwpx(1, "HWPX 저장 실패. 표 3\n"))
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    assert notifier.documents == [(OWNER, ko, "Lacy 2022.pdf 번역본")]
    last = notifier.messages[-1][1]
    assert "HWPX" in last
    assert "표 3" in last


@pytest.mark.parametrize(
    ("code", "reason"),
    [(0, "HWPX 파일이 없습니다"), (-9, "종료 코드 -9")],
)
def test_unusable_export_sends_verified_text_and_reason(tmp_path, code, reason):
    ko = _write_outputs(tmp_path)

    def export(argv, _kwargs):
        if code:
            Path(argv[argv.index("-o") + 1]).write_bytes(b"partial")
        return subprocess.CompletedProcess(argv, code, stdout="", stderr="")

    runner, notifier = _runner(tmp_path, FakeRun(_claude_ok(), _verify(0), export))

    runner(JOB)

    assert notifier.documents == [(OWNER, ko, "Lacy 2022.pdf 번역본")]
    assert reason in notifier.messages[-1][1]


@pytest.mark.parametrize("stage", ["verify", "hwpx"])
def test_bot_cli_preserves_diagnostic_lines(tmp_path, stage):
    job = dataclasses.replace(JOB, stem="paper" * 30)
    ko = _write_outputs(tmp_path, job.stem)
    source = tmp_path / f"{job.stem}_en.txt"
    source.unlink()

    def run_cli(argv, kwargs):
        return run_in_group(argv, **kwargs)

    results = [run_cli] if stage == "verify" else [_verify(0), run_cli]
    runner, notifier = _runner(tmp_path, FakeRun(_claude_ok(), *results))

    runner(job)

    assert f"파일을 찾을 수 없습니다: {source.name}" in notifier.messages[-1][1]
    assert [doc[1] for doc in notifier.documents] == ([] if stage == "verify" else [ko])


@pytest.mark.parametrize("stage", ["verify", "hwpx"])
@pytest.mark.parametrize("padding", [0, 2985])
def test_delivery_redacts_diagnostics(tmp_path, caplog, stage, padding):
    ko = _write_outputs(tmp_path)
    secret = "example-secret-sensitive-tail"
    # A long diagnostic puts the clipping boundary inside the secret.
    output = secret + " " + "x" * padding + " reason"
    results = (
        [_verify(1, output)] if stage == "verify" else [_verify(0), _hwpx(1, output)]
    )
    run = FakeRun(_claude_ok(), *results)
    runner, notifier = _runner(tmp_path, run, {"CLAUDE_CODE_OAUTH_TOKEN": secret})

    runner(JOB)

    assert [doc[1] for doc in notifier.documents] == ([] if stage == "verify" else [ko])
    message = notifier.messages[-1][1]
    assert "reason" in message
    assert "tail" not in message
    assert "tail" not in caplog.text


def test_old_hwpx_that_cannot_be_removed_sends_the_txt_and_says_why(tmp_path):
    ko = _write_outputs(tmp_path)
    (tmp_path / "Lacy 2022_ko.hwpx").mkdir()  # unlink() raises OSError
    run = FakeRun(_claude_ok(), _verify(0))
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    assert notifier.documents == [(OWNER, ko, "Lacy 2022.pdf 번역본")]
    assert "이전 HWPX 파일을 지우지 못했습니다" in notifier.messages[-1][1]


def test_hwpx_export_that_cannot_run_sends_the_txt(tmp_path):
    ko = _write_outputs(tmp_path)
    timeout = subprocess.TimeoutExpired(["hwpx"], 300)
    run = FakeRun(_claude_ok(), _verify(0), timeout)
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    assert notifier.documents == [(OWNER, ko, "Lacy 2022.pdf 번역본")]
    assert "HWPX" in notifier.messages[-1][1]


def test_translated_tables_are_passed_to_the_hwpx_export(tmp_path):
    _write_outputs(tmp_path)
    (tmp_path / "Lacy 2022_tables_ko.json").write_text("{}", encoding="utf-8")
    run = FakeRun(_claude_ok(), _verify(0), _hwpx())
    runner, _ = _runner(tmp_path, run)

    runner(JOB)

    argv = run.calls[2][0]
    assert argv[argv.index("--tables") + 1] == "Lacy 2022_tables_ko.json"


def test_missing_translation_file_is_reported_with_claude_report(tmp_path):
    run = FakeRun(_claude_ok("스캔본이라 중단했습니다."))
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    assert len(run.calls) == 1
    assert notifier.documents == []
    assert "스캔본이라 중단했습니다." in notifier.messages[-1][1]


def test_permission_denials_are_logged_with_their_commands(tmp_path, caplog):
    # A bare count told the operator nothing about which step the allowlist blocked.
    secret = "oauth-value-for-denial-test"
    denials = [
        {"tool_name": "Bash", "tool_input": {"command": 'pdfinfo "x.pdf"'}},
        {"tool_name": "Bash", "tool_input": {"command": f"echo {secret}"}},
        {"tool_name": "WebFetch", "tool_input": {"url": "https://example.com"}},
    ]
    run = FakeRun(_claude_ok("중단", permission_denials=denials))
    runner, _ = _runner(tmp_path, run, env={"CLAUDE_CODE_OAUTH_TOKEN": secret})

    with caplog.at_level("INFO", logger="src.bot.runner"):
        runner(JOB)

    log = caplog.text
    assert 'Bash: pdfinfo "x.pdf"' in log
    assert "WebFetch" in log
    assert secret not in log


def test_oversized_translation_is_not_uploaded(tmp_path, monkeypatch):
    _write_outputs(tmp_path)
    monkeypatch.setattr("src.bot.runner.MAX_UPLOAD_BYTES", 1)
    run = FakeRun(_claude_ok(), _verify(0), _hwpx())
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    assert notifier.documents == []
    assert "50 MB" in notifier.messages[-1][1]


def test_verify_that_cannot_run_is_reported(tmp_path):
    _write_outputs(tmp_path)
    run = FakeRun(_claude_ok(), subprocess.TimeoutExpired(["verify"], 300))
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    assert notifier.documents == []
    assert "verify" in notifier.messages[-1][1]


# --- review fixes (PR #99) --------------------------------------------------


def test_report_and_failure_text_never_carry_secrets(tmp_path):
    # No _ko.txt: the failure notice relays Claude's final message.
    leaked = "보고 oauth-secret-123 sk-ant-oat01-AbC_d-9 끝"
    run = FakeRun(_claude_ok(leaked))
    env = {
        "CLAUDE_CODE_OAUTH_TOKEN": "oauth-secret-123",
        "TELEGRAM_BOT_TOKEN": "tg-tok",
    }
    runner, notifier = _runner(tmp_path, run, env)

    runner(JOB)

    text = notifier.messages[-1][1]
    assert "oauth-secret-123" not in text
    assert "sk-ant-oat01" not in text
    assert "보고" in text


def test_failure_stderr_is_redacted(tmp_path):
    run = FakeRun(subprocess.CompletedProcess([], 1, stdout="", stderr="tg-tok leaked"))
    runner, notifier = _runner(tmp_path, run, {"TELEGRAM_BOT_TOKEN": "tg-tok"})

    runner(JOB)

    assert "tg-tok" not in notifier.messages[-1][1]


BLIP = "network blip"
TOO_LARGE_UPLOAD = "Telegram sendDocument 실패: Request Entity Too Large"


class FlakyNotifier(FakeNotifier):
    def __init__(self, fail_first_message=False, fail_document=False):
        super().__init__()
        self.fail_first_message = fail_first_message
        self.fail_document = fail_document

    def send_message(self, chat_id, text):
        if self.fail_first_message:
            self.fail_first_message = False
            raise OSError(BLIP)
        super().send_message(chat_id, text)

    def send_document(self, chat_id, path, caption):
        if self.fail_document:
            raise RuntimeError(TOO_LARGE_UPLOAD)
        super().send_document(chat_id, path, caption)


def test_failed_start_message_does_not_drop_the_job(tmp_path):
    _write_outputs(tmp_path)
    run = FakeRun(_claude_ok(), _verify(0), _hwpx())
    notifier = FlakyNotifier(fail_first_message=True)
    runner = ClaudeRunner(notifier, workdir=tmp_path, run=run, env={})

    runner(dataclasses.replace(JOB, waited=True))

    assert [argv[0] for argv, _ in run.calls] == [
        "claude",
        sys.executable,
        sys.executable,
    ]
    assert len(notifier.documents) == 1


def test_failed_upload_tells_the_user_where_the_file_is(tmp_path):
    _write_outputs(tmp_path)
    run = FakeRun(_claude_ok(), _verify(0), _hwpx())
    notifier = FlakyNotifier(fail_document=True)
    runner = ClaudeRunner(notifier, workdir=tmp_path, run=run, env={})

    runner(JOB)

    last = notifier.messages[-1][1]
    assert "보내지 못했습니다" in last
    assert "Lacy 2022_ko.hwpx" in last


@pytest.mark.parametrize(
    "rule",
    [
        "Write(./.agents/**)",
        "Write(./CLAUDE.local.md)",
        "Edit(./README.md)",
        "Write(./Dockerfile)",
        "Write(./.python-version)",
    ],
)
def test_files_that_steer_later_runs_are_denied(rule):
    argv = build_claude_argv()

    assert rule in argv[argv.index("--disallowedTools") + 1 :]


def test_retired_backlog_is_not_a_protected_path():
    argv = build_claude_argv()
    disallowed = argv[argv.index("--disallowedTools") + 1 :]

    assert "Edit(./backlog.md)" not in disallowed
    assert "Write(./backlog.md)" not in disallowed


def test_run_in_group_kills_grandchildren_on_timeout(tmp_path):
    pid_file = tmp_path / "pid"
    script = f"sleep 30 & echo $! > '{pid_file}'; wait"

    with pytest.raises(subprocess.TimeoutExpired):
        run_in_group(["sh", "-c", script], input="", timeout=1)

    grandchild = int(pid_file.read_text())
    for _ in range(50):
        try:
            os.kill(grandchild, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("grandchild still alive")


def test_run_in_group_timeout_not_blocked_by_setsid_descendant(tmp_path):
    # The descendant leaves the process group but keeps stdout/stderr open.
    pid_file = tmp_path / "pid"
    child = (
        "import os, time; os.setsid(); "
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(30)"
    )
    script = f'{sys.executable} -c "{child}" & sleep 30'

    started = time.monotonic()
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            run_in_group(["sh", "-c", script], input="", timeout=1)
        assert time.monotonic() - started < TIMEOUT_BOUND_SECONDS
    finally:
        with contextlib.suppress(FileNotFoundError, ValueError, ProcessLookupError):
            os.kill(int(pid_file.read_text()), signal.SIGKILL)


def test_run_in_group_returns_output_and_code():
    proc = run_in_group(["sh", "-c", "cat; exit 3"], input="hi", timeout=5)

    assert (proc.returncode, proc.stdout) == (3, "hi")


def _fake_proc(tmp_path, entries):
    for pid, uid in entries:
        d = tmp_path / str(pid)
        d.mkdir()
        (d / "status").write_text(f"Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
    (tmp_path / "self").mkdir()
    return tmp_path


def test_kill_same_uid_strays_spares_self_and_other_users(tmp_path):
    proc = _fake_proc(tmp_path, [(1, 10001), (40, 10001), (41, 0), (42, 10001)])
    killed: list[int] = []

    count = kill_same_uid_strays(
        proc_root=proc, self_pid=1, uid=10001, kill=lambda pid, _sig: killed.append(pid)
    )

    assert sorted(killed) == [40, 42]
    assert count == len(killed)


def test_kill_same_uid_strays_ignores_processes_that_already_exited(tmp_path):
    proc = _fake_proc(tmp_path, [(40, 10001)])

    def gone(_pid, _sig):
        raise ProcessLookupError

    assert kill_same_uid_strays(proc_root=proc, self_pid=1, uid=10001, kill=gone) == 0


def test_runner_sweeps_strays_only_as_pid_1(tmp_path, monkeypatch):
    swept: list[bool] = []
    monkeypatch.setattr(
        "src.bot.runner.kill_same_uid_strays", lambda: swept.append(True)
    )
    run = FakeRun(_claude_ok())

    monkeypatch.setattr("src.bot.runner.os.getpid", lambda: 4321)
    _runner(tmp_path, run)[0](JOB)
    assert swept == []

    run = FakeRun(_claude_ok())
    monkeypatch.setattr("src.bot.runner.os.getpid", lambda: 1)
    _runner(tmp_path, run)[0](JOB)
    assert swept == [True]


# --- per-job isolation (root mode) -------------------------------------------


class FakeIsolation(Isolation):
    """Real directory layout under tmp_path; records workspaces and sweeps."""

    def __init__(self, tmp_path):
        app = tmp_path / "app"
        (app / "inbox").mkdir(parents=True, exist_ok=True)
        self.swept: list[int] = []
        self.spaces: list[JobSpace] = []
        super().__init__(
            app_dir=app,
            jobs_dir=tmp_path / "jobs",
            outputs_dir=app / "outputs",
            home_template=tmp_path / "no-template",
            chown=lambda *_a, **_k: None,
            kill_strays=self._record_sweep,
            shared_tmp=(),
        )

    def _record_sweep(self, uid):
        self.swept.append(uid)
        return 0

    def prepare(self, job):
        space = super().prepare(job)
        self.spaces.append(space)
        return space


def _iso_job(tmp_path):
    pdf = tmp_path / "app" / "inbox" / "Lacy 2022.pdf"
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.7\n")
    return Job("j1", OWNER, "Lacy 2022.pdf", "Lacy 2022", pdf)


class WritingRun(FakeRun):
    """Like FakeRun, but the claude call leaves outputs in its cwd."""

    def __call__(self, argv, **kwargs):
        if argv[0] == "claude":
            _write_outputs(kwargs["cwd"])
        return super().__call__(argv, **kwargs)


def _iso_runner(tmp_path, run):
    iso = FakeIsolation(tmp_path)
    notifier = FakeNotifier()
    env = {"PATH": "/usr/bin", "HOME": "/root", "CLAUDE_CONFIG_DIR": "/root/.claude"}
    runner = ClaudeRunner(notifier, workdir=tmp_path, run=run, env=env, isolation=iso)
    return runner, notifier, iso


def test_isolated_job_runs_as_job_uid_in_its_workspace(tmp_path):
    run = WritingRun(_claude_ok(), _verify(0), _hwpx())
    runner, _, iso = _iso_runner(tmp_path, run)
    job = _iso_job(tmp_path)

    runner(job)

    space = iso.spaces[0]
    argv, kwargs = run.calls[0]
    assert argv == build_claude_argv()
    assert kwargs["cwd"] == space.work
    assert (kwargs["user"], kwargs["group"], kwargs["extra_groups"]) == (
        space.uid,
        space.uid,
        [],
    )
    assert kwargs["env"]["HOME"] == str(space.home)
    assert kwargs["env"]["TMPDIR"] == str(space.tmp)
    assert kwargs["env"]["PATH"] == "/usr/bin"
    assert "CLAUDE_CONFIG_DIR" not in kwargs["env"]
    # The prompt names the PDF copy inside the job workdir, not the inbox.
    assert "`Lacy 2022.pdf`" in kwargs["input"]
    assert "inbox" not in kwargs["input"]


def test_isolated_job_and_verify_read_the_glossary_snapshot(tmp_path):
    run = WritingRun(_claude_ok(), _verify(0), _hwpx())
    runner, _, iso = _iso_runner(tmp_path, run)
    source = iso.app_dir / "glossary.json"
    source.write_text("[]\n", encoding="utf-8")
    iso.glossary = Glossary(source)

    runner(_iso_job(tmp_path))

    snapshot = str(iso.spaces[0].work / "glossary.json")
    claude_env, verify_env = (kwargs["env"] for _, kwargs in run.calls[:2])
    assert claude_env["THESIS_TRANSLATE_GLOSSARY"] == snapshot
    assert verify_env["THESIS_TRANSLATE_GLOSSARY"] == snapshot


def test_isolated_job_verifies_and_sends_the_copied_output(tmp_path):
    run = WritingRun(_claude_ok("보고\nterm → 용어"), _verify(0), _hwpx())
    runner, notifier, iso = _iso_runner(tmp_path, run)

    runner(_iso_job(tmp_path))

    space = iso.spaces[0]
    out = tmp_path / "app" / "outputs" / "Lacy 2022"
    argv, kwargs = run.calls[1]
    assert argv[-3:] == ["verify", "Lacy 2022_en.txt", "Lacy 2022_ko.txt"]
    assert kwargs["cwd"] == out
    assert (kwargs["user"], kwargs["group"], kwargs["extra_groups"]) == (
        space.uid,
        space.uid,
        [],
    )
    # The export runs as the job UID too, reads the verified copies, and
    # writes into the job workdir; only the finished file is copied out.
    argv, kwargs = run.calls[2]
    assert argv[4:8] == [
        "hwpx",
        str(space.work / "Lacy 2022.pdf"),
        "Lacy 2022_en.txt",
        "Lacy 2022_ko.txt",
    ]
    assert argv[argv.index("-o") + 1] == str(space.work / "Lacy 2022_ko.hwpx")
    assert kwargs["cwd"] == out
    assert (kwargs["user"], kwargs["group"], kwargs["extra_groups"]) == (
        space.uid,
        space.uid,
        [],
    )
    assert notifier.documents == [
        (OWNER, out / "Lacy 2022_ko.hwpx", "Lacy 2022.pdf 번역본")
    ]
    assert (out / "Lacy 2022_ko.hwpx").read_bytes() == b"PK hwpx"
    assert notifier.messages[-1] == (OWNER, "용어집 추가 제안:\nterm → 용어")


def test_isolated_failed_export_sends_the_txt_not_a_stale_hwpx(tmp_path):
    out = tmp_path / "app" / "outputs" / "Lacy 2022"
    out.mkdir(parents=True)
    (out / "Lacy 2022_ko.hwpx").write_bytes(b"stale")
    run = WritingRun(_claude_ok(), _verify(0), _hwpx(1, "HWPX 저장 실패."))
    runner, notifier, _ = _iso_runner(tmp_path, run)

    runner(_iso_job(tmp_path))

    assert notifier.documents == [
        (OWNER, out / "Lacy 2022_ko.txt", "Lacy 2022.pdf 번역본")
    ]
    assert "HWPX" in notifier.messages[-1][1]


@pytest.mark.parametrize("place", ["outputs", "work"])
def test_isolated_old_hwpx_that_cannot_be_removed_sends_the_txt(tmp_path, place):
    out = tmp_path / "app" / "outputs" / "Lacy 2022"

    def claude(_argv, kwargs):
        blocked = out if place == "outputs" else kwargs["cwd"]
        (blocked / "Lacy 2022_ko.hwpx").mkdir(parents=True)  # unlink() raises OSError
        return _claude_ok()

    run = WritingRun(claude, _verify(0))
    runner, notifier, iso = _iso_runner(tmp_path, run)

    runner(_iso_job(tmp_path))

    assert notifier.documents == [
        (OWNER, out / "Lacy 2022_ko.txt", "Lacy 2022.pdf 번역본")
    ]
    assert "이전 HWPX 파일을 지우지 못했습니다" in notifier.messages[-1][1]
    assert not iso.spaces[0].root.exists()


def test_isolated_failed_hwpx_copy_out_sends_the_txt_and_says_why(tmp_path):
    run = WritingRun(_claude_ok(), _verify(0), _hwpx())
    runner, notifier, iso = _iso_runner(tmp_path, run)
    collect = iso.collect

    def full_disk_for_hwpx(space, stem, *suffixes):
        if suffixes:
            raise OSError(28, "No space left on device")
        return collect(space, stem)

    iso.collect = full_disk_for_hwpx

    runner(_iso_job(tmp_path))

    out = tmp_path / "app" / "outputs" / "Lacy 2022"
    assert notifier.documents == [
        (OWNER, out / "Lacy 2022_ko.txt", "Lacy 2022.pdf 번역본")
    ]
    assert "No space left" in notifier.messages[-1][1]
    assert not iso.spaces[0].root.exists()


def test_isolated_failed_verify_sends_no_document(tmp_path):
    run = WritingRun(_claude_ok(), _verify(1, "p.3: 문단 수 4 != 5\n"))
    runner, notifier, _ = _iso_runner(tmp_path, run)

    runner(_iso_job(tmp_path))

    assert notifier.documents == []
    assert "검증" in notifier.messages[-1][1]


def test_isolated_workspace_is_discarded_after_success(tmp_path):
    run = WritingRun(_claude_ok(), _verify(0), _hwpx())
    runner, _, iso = _iso_runner(tmp_path, run)

    runner(_iso_job(tmp_path))

    space = iso.spaces[0]
    assert not space.root.exists()
    assert space.uid in iso.swept


def test_isolated_workspace_is_discarded_after_failure(tmp_path):
    payload = {"type": "result", "is_error": True, "result": "스캔본입니다."}
    run = FakeRun(subprocess.CompletedProcess([], 1, stdout=json.dumps(payload)))
    runner, notifier, iso = _iso_runner(tmp_path, run)

    runner(_iso_job(tmp_path))

    assert not iso.spaces[0].root.exists()
    assert iso.spaces[0].uid in iso.swept
    assert "스캔본입니다." in notifier.messages[-1][1]


def test_isolated_workspace_is_discarded_after_timeout(tmp_path):
    run = FakeRun(subprocess.TimeoutExpired("claude", JOB_TIMEOUT_SECONDS))
    runner, _, iso = _iso_runner(tmp_path, run)

    runner(_iso_job(tmp_path))

    assert not iso.spaces[0].root.exists()
    assert iso.spaces[0].uid in iso.swept


def test_isolated_job_sweeps_uid_before_collecting_outputs(tmp_path):
    order: list[str] = []
    run = WritingRun(_claude_ok(), _verify(0), _hwpx())
    runner, _, iso = _iso_runner(tmp_path, run)
    collect = iso.collect

    def sweep(_uid):
        order.append("sweep")
        return 0

    def recording_collect(*args):
        order.append("collect")
        return collect(*args)

    iso._kill_strays = sweep
    iso.collect = recording_collect

    runner(_iso_job(tmp_path))

    assert order[:2] == ["sweep", "collect"]


class EditingRun(FakeRun):
    """Rewrites the live glossary during the claude call; records snapshot text."""

    def __init__(self, live, *results):
        super().__init__(*results)
        self.live = live
        self.seen: list[str] = []

    def __call__(self, argv, **kwargs):
        snapshot = Path(kwargs["env"]["THESIS_TRANSLATE_GLOSSARY"])
        self.seen.append(snapshot.read_text(encoding="utf-8"))
        self.live.write_text('[{"term": "x", ', encoding="utf-8")  # torn write
        return super().__call__(argv, **kwargs)


def test_shared_job_and_verify_read_a_glossary_snapshot(tmp_path):
    _write_outputs(tmp_path)
    live = tmp_path / "glossary.json"
    live.write_text("[]\n", encoding="utf-8")
    run = EditingRun(live, _claude_ok(), _verify(0), _hwpx())
    notifier = FakeNotifier()
    runner = ClaudeRunner(
        notifier, workdir=tmp_path, run=run, env={}, glossary=Glossary(live)
    )

    runner(JOB)

    claude_env, verify_env, export_env = (kwargs["env"] for _, kwargs in run.calls)
    snapshot = claude_env["THESIS_TRANSLATE_GLOSSARY"]
    assert verify_env["THESIS_TRANSLATE_GLOSSARY"] == snapshot
    assert export_env["THESIS_TRANSLATE_GLOSSARY"] == snapshot
    assert Path(snapshot) != live
    # verify still sees the content from job start, not the mid-job write.
    assert run.seen == ["[]\n", "[]\n", "[]\n"]
    assert not Path(snapshot).exists()
    assert notifier.documents


def test_shared_job_glossary_snapshot_failure_is_reported(tmp_path, monkeypatch):
    live = tmp_path / "glossary.json"
    live.write_text("[]\n", encoding="utf-8")
    glossary = Glossary(live)

    def broken(_dest):
        message = "disk full"
        raise OSError(message)

    monkeypatch.setattr(glossary, "copy_to", broken)
    run = FakeRun()
    notifier = FakeNotifier()
    runner = ClaudeRunner(
        notifier, workdir=tmp_path, run=run, env={}, glossary=glossary
    )

    runner(JOB)

    assert run.calls == []
    assert "disk full" in notifier.messages[-1][1]


def test_shared_mode_runs_without_uid_switch(tmp_path):
    run = FakeRun(_claude_ok())
    runner, _ = _runner(tmp_path, run)

    runner(JOB)

    assert "user" not in run.calls[0][1]


def test_failed_copy_out_is_reported_and_workspace_discarded(tmp_path):
    run = WritingRun(_claude_ok())
    runner, notifier, iso = _iso_runner(tmp_path, run)

    def broken(*_a):
        raise OSError(28, "No space left on device")

    iso.collect = broken

    runner(_iso_job(tmp_path))

    assert notifier.documents == []
    assert "No space left" in notifier.messages[-1][1]
    assert not iso.spaces[0].root.exists()


def test_kill_same_uid_strays_skips_zombies(tmp_path):
    proc = _fake_proc(tmp_path, [(40, 10001)])
    status = proc / "40" / "status"
    status.write_text("Name:\tx\nState:\tZ (zombie)\n" + status.read_text())
    killed: list[int] = []

    count = kill_same_uid_strays(
        proc_root=proc, self_pid=1, uid=10001, kill=lambda pid, _s: killed.append(pid)
    )

    assert (count, killed) == (0, [])


def test_failed_hwpx_copy_leaves_only_complete_outputs(tmp_path, monkeypatch):
    def short_copy(src, dst, _length):
        dst.write(src.read(2))
        raise OSError(28, "No space left on device")

    def export(argv, kwargs):
        monkeypatch.setattr("src.bot.workspace.shutil.copyfileobj", short_copy)
        return _hwpx()(argv, kwargs)

    run = WritingRun(_claude_ok(), _verify(0), export)
    runner, notifier, iso = _iso_runner(tmp_path, run)
    job = _iso_job(tmp_path)
    runner(job)

    out = iso.outputs_dir / job.stem
    assert notifier.documents == [
        (OWNER, out / "Lacy 2022_ko.txt", "Lacy 2022.pdf 번역본")
    ]
    assert "No space left" in notifier.messages[-1][1]
    assert not (out / "Lacy 2022_ko.hwpx").exists()


def test_single_long_suggestion_keeps_its_translation_and_following_term(tmp_path):
    _write_outputs(tmp_path)
    line = "method → ".ljust(4096, "가") + " 끝"
    run = FakeRun(_claude_ok(f"{line}\nnext → 다음"), _verify(0), _hwpx())
    runner, notifier = _runner(tmp_path, run)

    runner(JOB)

    messages = [text for _, text in notifier.messages]
    assert all(len(text) <= 4096 for text in messages)  # noqa: PLR2004
    assert "".join(messages[1:]) == f"{line}\nnext → 다음"
