"""Regression tests for scripts/deploy.sh with fake docker and gh on PATH."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "deploy.sh"


def _supports_flock() -> bool:
    if not shutil.which("flock"):
        return False
    version = subprocess.run(["flock", "--version"], capture_output=True, check=False)
    return b"util-linux" in version.stdout


HAS_FLOCK = _supports_flock()
requires_flock = pytest.mark.skipif(not HAS_FLOCK, reason="requires util-linux flock")

FAKE_DOCKER = """#!/usr/bin/env bash
state="$FAKE_STATE"
if [[ "$2" = ps || "$2" = exec ]]; then
  [ -f "$state/fail_$2" ] && exit 1
  [ -f "$state/calls" ] && [ -f "$state/fail_late_$2" ] && exit 1
fi
case "$*" in
  "compose ps -q --status running thesis-bot")
    [ -f "$state/broken_config" ] && [ ! -f new.txt ] && exit 1
    [ -f "$state/running" ] && echo container-id; exit 0 ;;
  "compose exec -T thesis-bot ls -A /jobs")
    if [ -f "$state/crash" ]; then
      rm "$state/running"
      exit 1
    fi
    [ -f "$state/busy" ] && echo job-id; exit 0 ;;
  "ps -q --filter name=^/thesis-bot$ --filter status=running")
    [ -f "$state/legacy" ] && echo legacy-id; exit 0 ;;
  "exec legacy-id "*)
    if [ -f "$state/legacy_crash" ]; then
      rm "$state/legacy"
      exit 1
    fi
    [ -f "$state/legacy_probe_error" ] && exit 1
    shift 2
    cd "$state" || exit 1
    if [ -f no_jobs_dir ]; then
      jobs_dir=missing
      echo 'PPid: 0' > proc/1/status
      if [ -f busy ]; then
        echo 'State: S (sleeping)' > proc/42/status
      else
        echo 'State: Z (zombie)' > proc/42/status
      fi
      echo 'PPid: 1' >> proc/42/status
    else
      jobs_dir=jobs
      if [ -f busy ]; then touch jobs/job-id; else rm -f jobs/job-id; fi
    fi
    # Run the actual probe against this fake container's filesystem.
    proc=/proc
    set -- "${@//$proc/proc}"
    path=/jobs
    exec "${@//$path/$jobs_dir}" ;;
  "ps -aq --filter name=^/thesis-bot$")
    [ -f "$state/legacy" ] && echo legacy-id; exit 0 ;;
  "rm -f thesis-bot"|"rm -f legacy-id")
    [ -f "$state/fail_remove" ] && exit 1
    touch "$state/removed"; exit 0 ;;
  "compose build")
    echo build >> "$state/calls"
    [ -f "$state/busy_after_build" ] && touch "$state/busy"
    if [ -f "$state/overlap" ]; then
      rm "$state/overlap"
      # The timer fires while the manual build is still in progress.
      bash scripts/deploy.sh --auto || exit 1
    fi
    [ -f "$state/fail_build" ] && exit 1; exit 0 ;;
  "compose up -d --no-build")
    echo up >> "$state/calls"; touch "$state/running"; exit 0 ;;
  *) exit 0 ;;
esac
"""

FAKE_GH = """#!/usr/bin/env bash
echo success
"""


def _env() -> dict[str, str]:
    """The environment without inherited ``GIT_*`` variables.

    Git exports ``GIT_DIR`` and ``GIT_INDEX_FILE`` to hooks run from a linked
    worktree; passed on, they aim these tests at the real repository.
    """
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=_env(),
    ).stdout.strip()


@pytest.fixture
def server(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    """A server checkout one commit behind origin/main, plus fake tools."""
    if shutil.which("git") is None or shutil.which("bash") is None:
        pytest.skip("git and bash are required")
    env = {
        **_env(),
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    checkout = tmp_path / "checkout"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "main", origin], check=True, env=env
    )
    subprocess.run(["git", "init", "-q", "-b", "main", work], check=True, env=env)
    (work / "scripts").mkdir()
    shutil.copy(SCRIPT, work / "scripts" / "deploy.sh")
    (work / ".gitignore").write_text(".env\nglossary.json\n", encoding="utf-8")
    for args in (
        ("add", "."),
        ("commit", "-qm", "first"),
        ("remote", "add", "origin", str(origin)),
        ("push", "-q", "origin", "main"),
    ):
        subprocess.run(["git", *args], cwd=work, check=True, env=env)
    subprocess.run(["git", "clone", "-q", origin, checkout], check=True, env=env)
    (checkout / ".env").write_text("", encoding="utf-8")
    (work / "new.txt").write_text("new", encoding="utf-8")
    for args in (
        ("add", "."),
        ("commit", "-qm", "second"),
        ("push", "-q", "origin", "main"),
    ):
        subprocess.run(["git", *args], cwd=work, check=True, env=env)

    bin_dir = tmp_path / "bin"
    state = tmp_path / "state"
    bin_dir.mkdir()
    (state / "jobs").mkdir(parents=True)
    (state / "proc/1").mkdir(parents=True)
    (state / "proc/42").mkdir()
    tools = {"docker": FAKE_DOCKER, "gh": FAKE_GH}
    if not HAS_FLOCK:
        tools["flock"] = "#!/bin/sh\nexit 0\n"
    for name, body in tools.items():
        tool = bin_dir / name
        tool.write_text(body, encoding="utf-8")
        tool.chmod(0o755)
    env |= {"PATH": f"{bin_dir}{os.pathsep}{env['PATH']}", "FAKE_STATE": str(state)}
    return checkout, state, env


def _deploy(checkout: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(checkout / "scripts" / "deploy.sh"), "--auto"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _calls(state: Path) -> list[str]:
    calls = state / "calls"
    return calls.read_text(encoding="utf-8").split() if calls.exists() else []


@requires_flock
def test_hook_child_does_not_hold_deployment_lock(server):
    checkout, state, env = server
    hook = checkout / ".git/hooks/post-merge"
    hook.write_text(
        "#!/bin/sh\nsleep 4 </dev/null >/dev/null 2>&1 &\n", encoding="utf-8"
    )
    hook.chmod(0o755)

    assert _deploy(checkout, env).returncode == 0
    subprocess.run(
        ["bash", checkout / "scripts/deploy.sh"], env=env, check=True, timeout=10
    )
    assert _calls(state) == ["build", "up", "build", "up"]


@requires_flock
def test_timer_during_manual_build_does_not_start_a_second_swap(server):
    checkout, state, env = server
    (state / "overlap").touch()

    subprocess.run(
        ["bash", checkout / "scripts/deploy.sh"], env=env, check=True, timeout=10
    )

    assert _calls(state) == ["build", "up"]


def test_retries_same_commit_after_failed_build(server):
    checkout, state, env = server
    (state / "fail_build").touch()

    assert _deploy(checkout, env).returncode != 0
    assert _calls(state) == ["build"]

    (state / "fail_build").unlink()
    result = _deploy(checkout, env)

    assert result.returncode == 0, result.stdout
    assert _calls(state) == ["build", "build", "up"]


def test_wait_uses_remaining_seconds_before_retrying_busy_bot(server):
    checkout, state, env = server
    (state / "running").touch()
    (state / "busy_after_build").touch()
    env["DEPLOY_WAIT_SECONDS"] = "65"
    sleep = state.parent / "bin/sleep"
    sleep.write_text('#!/bin/sh\necho "$1" >> "$FAKE_STATE/waits"\n', encoding="utf-8")
    sleep.chmod(0o755)

    assert _deploy(checkout, env).returncode != 0
    assert (state / "waits").read_text(encoding="utf-8").split() == ["60", "5"]
    assert _calls(state) == ["build"]
    assert not (checkout / ".git/thesis-deployed-revision").exists()

    (state / "busy_after_build").unlink()
    (state / "busy").unlink()
    assert _deploy(checkout, env).returncode == 0
    assert _calls(state) == ["build", "build", "up"]


def test_skips_commit_already_deployed_and_running(server):
    checkout, state, env = server
    assert _deploy(checkout, env).returncode == 0

    result = _deploy(checkout, env)

    assert result.returncode == 0
    assert _calls(state) == ["build", "up"]
    assert _git(checkout, "rev-parse", "HEAD") == _git(
        checkout, "rev-parse", "origin/main"
    )


def test_redeploys_recorded_commit_when_bot_is_not_running(server):
    checkout, state, env = server
    assert _deploy(checkout, env).returncode == 0
    (state / "running").unlink()

    result = _deploy(checkout, env)

    assert result.returncode == 0, result.stdout
    assert _calls(state) == ["build", "up", "build", "up"]


@pytest.mark.parametrize("probe", ["ps", "exec", "late_ps", "late_exec"])
def test_failed_status_stops_deploy(server, probe):
    checkout, state, env = server
    (state / "running").touch()
    (state / f"fail_{probe}").touch()

    assert _deploy(checkout, env).returncode != 0
    assert not (state / "removed").exists()
    assert _calls(state) == (["build"] if probe.startswith("late_") else [])
    assert not (checkout / ".git/thesis-deployed-revision").exists()


def test_failed_git_status_stops_before_updating_the_checkout(server):
    checkout, state, env = server
    previous = _git(checkout, "rev-parse", "HEAD")
    git = state.parent / "bin/git"
    git.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = status ]; then exit 128; fi\n'
        'exec "$REAL_GIT" "$@"\n',
        encoding="utf-8",
    )
    git.chmod(0o755)
    env["REAL_GIT"] = shutil.which("git")

    assert _deploy(checkout, env).returncode != 0
    assert _git(checkout, "rev-parse", "HEAD") == previous
    assert _calls(state) == []


def test_rejects_local_commit_ahead_of_target(server):
    checkout, state, env = server
    _git(checkout, "fetch", "origin")
    _git(checkout, "merge", "--ff-only", "origin/main")
    subprocess.run(
        ["git", "commit", "--allow-empty", "-qm", "local"],
        cwd=checkout,
        env=env,
        check=True,
    )
    local = _git(checkout, "rev-parse", "HEAD")

    assert _deploy(checkout, env).returncode != 0
    assert _git(checkout, "rev-parse", "HEAD") == local
    assert _calls(state) == []
    assert not (checkout / ".git/thesis-deployed-revision").exists()


@pytest.mark.parametrize("condition", ["busy", "legacy_probe_error"])
def test_legacy_bot_must_be_idle_before_removal(server, condition):
    checkout, state, env = server
    (state / "legacy").touch()
    (state / condition).touch()

    result = _deploy(checkout, env)

    assert not (state / "removed").exists()
    assert _calls(state) == []
    assert (result.returncode == 0) == (condition == "busy")

    (state / condition).unlink()
    assert _deploy(checkout, env).returncode == 0
    assert (state / "removed").exists()
    assert _calls(state) == ["build", "up"]


@pytest.mark.parametrize("busy", [False, True])
def test_legacy_crash_still_checks_compose(server, busy):
    checkout, state, env = server
    for marker in ("legacy", "legacy_crash", "running"):
        (state / marker).touch()
    if busy:
        (state / "busy").touch()

    assert _deploy(checkout, env).returncode == 0
    assert _calls(state) == ([] if busy else ["build", "up"])


@pytest.mark.parametrize("marker", ["busy", "busy_after_build"])
def test_legacy_image_without_job_isolation_protects_active_work(server, marker):
    checkout, state, env = server
    for flag in ("legacy", "no_jobs_dir", marker):
        (state / flag).touch()
    env["DEPLOY_WAIT_SECONDS"] = "0"

    result = _deploy(checkout, env)

    assert result.returncode == (0 if marker == "busy" else 1)
    assert _calls(state) == ([] if marker == "busy" else ["build"])
    assert not (state / "removed").exists()
    assert not (checkout / ".git/thesis-deployed-revision").exists()


@pytest.mark.parametrize("vanished", [True, False])
def test_legacy_status_disappears_or_is_unreadable(server, vanished):
    checkout, state, env = server
    for flag in ("legacy", "no_jobs_dir", "busy"):
        (state / flag).touch()
    # PID 2 sorts before the busy child. Both entries match the shell glob.
    status = state / "proc/2/status"
    status.parent.mkdir()
    if vanished:
        status.symlink_to("gone")
    else:
        # Reading a directory fails even when the test runs as root.
        status.mkdir()

    result = _deploy(checkout, env)

    assert result.returncode == (0 if vanished else 1), result.stderr
    assert _calls(state) == []
    assert not (state / "removed").exists()


def test_legacy_image_without_job_isolation_can_be_replaced(server):
    checkout, state, env = server
    (state / "legacy").touch()
    (state / "no_jobs_dir").touch()

    assert _deploy(checkout, env).returncode == 0
    assert (state / "removed").exists()
    assert _calls(state) == ["build", "up"]


def test_failed_legacy_removal_prevents_two_pollers_and_retries(server):
    checkout, state, env = server
    (state / "legacy").touch()
    (state / "fail_remove").touch()

    assert _deploy(checkout, env).returncode != 0
    assert _calls(state) == ["build"]
    assert not (checkout / ".git/thesis-deployed-revision").exists()

    (state / "fail_remove").unlink()
    assert _deploy(checkout, env).returncode == 0
    assert _calls(state) == ["build", "build", "up"]


def test_busy_bot_defers_auto_deploy(server):
    checkout, state, env = server
    (state / "running").touch()
    (state / "busy").touch()

    assert _deploy(checkout, env).returncode == 0
    assert _calls(state) == []


@pytest.mark.parametrize("condition", ["crash", "broken_config"])
def test_deploy_recovers_after_bot_or_config_failure(server, condition):
    checkout, state, env = server
    (state / "running").touch()
    (state / condition).touch()

    assert _deploy(checkout, env).returncode == 0
    assert _calls(state) == ["build", "up"]


def test_bot_build_excludes_paper_exports(tmp_path: Path) -> None:
    """Exercise Docker's ignore rules without sending the checkout to the builder."""
    if (
        not shutil.which("docker")
        or subprocess.run(
            ["docker", "info"], capture_output=True, check=False, timeout=15
        ).returncode
    ):
        pytest.skip("requires a running Docker daemon")

    context = tmp_path / "context"
    context.mkdir()
    shutil.copyfile(SCRIPT.parents[1] / ".dockerignore", context / ".dockerignore")
    (context / "main.py").touch()
    artifacts = (
        "paper.pdf",
        "paper_ko.txt",
        "paper_terms.json",
        "paper_review.md",
        "paper_ko.hwpx",
        "paper_tables.json",
        "paper_tables_ko.json",
    )
    for name in artifacts:
        (context / name).touch()

    result = tmp_path / "result"
    subprocess.run(
        ["docker", "build", "-f", "-", "--output", f"type=local,dest={result}", "."],
        cwd=context,
        input=b"FROM scratch\nCOPY . .\n",
        check=True,
        timeout=60,
    )
    assert (result / "main.py").is_file()
    assert not [name for name in artifacts if (result / name).exists()]


def test_auto_deploy_reports_lock_tool_failure_before_updating(server):
    checkout, state, env = server
    previous = _git(checkout, "rev-parse", "HEAD")
    flock = state.parent / "bin/flock"
    flock.write_text("#!/bin/sh\nexit 127\n", encoding="utf-8")
    flock.chmod(0o755)

    assert _deploy(checkout, env).returncode == 127  # noqa: PLR2004
    assert _git(checkout, "rev-parse", "HEAD") == previous
    assert _calls(state) == []
