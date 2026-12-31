"""Tests for the Telegram bot: allowlist, routing, polling, config, API client."""

import io
import json
import logging
from email.message import Message
from http.client import HTTPResponse, RemoteDisconnected
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

import pytest

from src.bot.config import BotConfig, ConfigError, load_config, parse_chat_ids
from src.bot.glossary import MAX_MESSAGE_CHARS, Glossary
from src.bot.handler import (
    HINT,
    MAX_DOWNLOAD_BYTES,
    NOT_PDF,
    TOO_LARGE,
    handle_update,
)
from src.bot.intake import DOWNLOAD_FAILED, Intake
from src.bot.jobs import JobQueue
from src.bot.main import (
    POLL_FAILURE_WARN_AFTER,
    POLL_TIMEOUT_SECONDS,
    PR_SET_DUMPABLE,
    PollFailures,
    build_isolation,
    disable_dumpable,
    poll_once,
)
from src.bot.main import main as bot_main
from src.bot.telegram_api import TelegramClient
from src.bot.updates import open_journal

OWNER = 111
ALLOWED = frozenset({OWNER})


@pytest.fixture
def journal(tmp_path):
    with open_journal(tmp_path / "inbox", "test_bot") as log:
        yield log


class FakeClient:
    def __init__(self, updates=None):
        self.updates = updates or []
        self.sent: list[tuple[int, str]] = []
        self.offsets: list[int | None] = []
        self.timeouts: list[int] = []

    def get_updates(self, offset, timeout):
        self.offsets.append(offset)
        self.timeouts.append(timeout)
        return self.updates

    def send_message(self, chat_id, text):
        self.sent.append((chat_id, text))


class FakeIntake:
    def __init__(self):
        self.prepared: list[tuple[int, dict]] = []
        self.accepted: list[tuple[int, dict]] = []

    def prepare(self, chat_id, document):
        self.prepared.append((chat_id, document))
        return Mock(chat_id=chat_id, document=document), None

    def accept(self, job, _pages):
        self.accepted.append((job.chat_id, job.document))
        return "접수"


def _doc_update(chat_id, update_id=1, **document):
    doc = {"file_id": "F1", "file_name": "paper.pdf", "mime_type": "application/pdf"}
    doc.update(document)
    return {
        "update_id": update_id,
        "message": {"chat": {"id": chat_id}, "document": doc},
    }


def _handle(journal, update):
    client, intake = FakeClient(), FakeIntake()
    handle_update(update, ALLOWED, client, intake, journal=journal)
    return client, intake


def test_non_allowlisted_chat_gets_no_reply_and_no_download(journal):
    client, intake = _handle(journal, _doc_update(999))

    assert client.sent == []
    assert intake.prepared == []
    assert intake.accepted == []


def test_allowlisted_pdf_goes_to_intake_and_reply_is_its_answer(journal):
    client, intake = _handle(journal, _doc_update(OWNER, file_name="Lacy 2022.pdf"))

    assert [doc["file_name"] for _, doc in intake.accepted] == ["Lacy 2022.pdf"]
    assert client.sent == [(OWNER, "접수")]


def test_pdf_detected_by_extension_when_mime_is_generic(journal):
    _, intake = _handle(
        journal,
        _doc_update(OWNER, file_name="a.PDF", mime_type="application/octet-stream"),
    )

    assert len(intake.accepted) == 1


def test_non_pdf_document_is_rejected(journal):
    client, intake = _handle(
        journal, _doc_update(OWNER, file_name="a.docx", mime_type="application/msword")
    )

    assert intake.prepared == []
    assert intake.accepted == []
    assert client.sent == [(OWNER, NOT_PDF)]


def test_pdf_over_download_limit_is_rejected_before_download(journal):
    client, intake = _handle(
        journal, _doc_update(OWNER, file_size=MAX_DOWNLOAD_BYTES + 1)
    )

    assert intake.prepared == []
    assert intake.accepted == []
    assert client.sent == [(OWNER, TOO_LARGE)]


def test_hint_has_no_markdown_backticks():
    assert "`" not in HINT


def test_text_message_gets_hint(journal):
    client, _ = _handle(
        journal, {"update_id": 1, "message": {"chat": {"id": OWNER}, "text": "안녕"}}
    )

    assert client.sent == [(OWNER, HINT)]


def _text_update(chat_id, text, update_id=1):
    return {"update_id": update_id, "message": {"chat": {"id": chat_id}, "text": text}}


def test_allowlisted_arrow_text_adds_to_glossary(tmp_path, journal):
    path = tmp_path / "glossary.json"
    client, intake = FakeClient(), FakeIntake()

    handle_update(
        _text_update(OWNER, "frames of reference → 준거 틀"),
        ALLOWED,
        client,
        intake,
        journal=journal,
        glossary=Glossary(path),
    )

    assert json.loads(path.read_text(encoding="utf-8")) == [
        {"term": "frames of reference", "translation": "준거 틀"}
    ]
    assert len(client.sent) == 1
    assert "frames of reference → 준거 틀" in client.sent[0][1]


def test_non_allowlisted_glossary_command_gets_no_reply_and_no_write(tmp_path, journal):
    path = tmp_path / "glossary.json"
    client, intake = FakeClient(), FakeIntake()

    for text in ("a → 가", "/glossary", "/delete a"):
        handle_update(
            _text_update(999, text),
            ALLOWED,
            client,
            intake,
            journal=journal,
            glossary=Glossary(path),
        )

    assert client.sent == []
    assert not path.exists()


def test_glossary_list_sends_each_chunk_as_its_own_message(tmp_path, journal):
    path = tmp_path / "glossary.json"
    path.write_text(
        json.dumps(
            [{"term": f"term {i}", "translation": "번역어" * 30} for i in range(200)],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    client, intake = FakeClient(), FakeIntake()

    handle_update(
        _text_update(OWNER, "/glossary"),
        ALLOWED,
        client,
        intake,
        journal=journal,
        glossary=Glossary(path),
    )

    assert len(client.sent) > 1
    assert all(len(text) <= MAX_MESSAGE_CHARS for _, text in client.sent)


def test_plain_text_still_gets_hint_with_glossary(tmp_path, journal):
    client, intake = FakeClient(), FakeIntake()

    handle_update(
        _text_update(OWNER, "안녕"),
        ALLOWED,
        client,
        intake,
        journal=journal,
        glossary=Glossary(tmp_path / "g.json"),
    )

    assert client.sent == [(OWNER, HINT)]


def test_command_for_another_bot_gets_no_reply_and_no_write(tmp_path, journal):
    path = tmp_path / "glossary.json"
    path.write_text('[{"term": "a", "translation": "가"}]', encoding="utf-8")
    before = path.read_bytes()
    client, intake = FakeClient(), FakeIntake()

    for index, text in enumerate(("/delete@other_bot a", "/glossary@other_bot"), 1):
        handle_update(
            _text_update(OWNER, text, index),
            ALLOWED,
            client,
            intake,
            journal=journal,
            glossary=Glossary(path),
            bot_username="thesis_bot",
        )

    assert client.sent == []
    assert path.read_bytes() == before


def test_command_for_this_bot_is_handled(tmp_path, journal):
    path = tmp_path / "glossary.json"
    path.write_text('[{"term": "a", "translation": "가"}]', encoding="utf-8")
    client, intake = FakeClient(), FakeIntake()

    handle_update(
        _text_update(OWNER, "/delete@thesis_bot a"),
        ALLOWED,
        client,
        intake,
        journal=journal,
        glossary=Glossary(path),
        bot_username="thesis_bot",
    )

    assert json.loads(path.read_text(encoding="utf-8")) == []
    assert len(client.sent) == 1


def test_poll_once_passes_the_bot_username_to_glossary_commands(tmp_path, journal):
    path = tmp_path / "glossary.json"
    path.write_text('[{"term": "a", "translation": "가"}]', encoding="utf-8")
    client = FakeClient([_text_update(OWNER, "/glossary@thesis_bot")])

    poll_once(
        client,
        ALLOWED,
        FakeIntake(),
        offset=None,
        journal=journal,
        glossary=Glossary(path),
        bot_username="thesis_bot",
    )

    assert len(client.sent) == 1
    assert "a → 가" in client.sent[0][1]


def test_update_without_message_is_ignored(journal):
    client, _ = _handle(
        journal, {"update_id": 1, "edited_message": {"chat": {"id": OWNER}}}
    )

    assert client.sent == []


def test_poll_once_handles_updates_and_advances_offset(journal):
    client, intake = (
        FakeClient([_doc_update(OWNER, 5), _doc_update(999, 6)]),
        FakeIntake(),
    )

    offset = poll_once(client, ALLOWED, intake, offset=None, journal=journal)

    assert offset == 6 + 1
    assert client.offsets == [None]
    assert client.timeouts == [POLL_TIMEOUT_SECONDS]
    assert [chat for chat, _ in client.sent] == [OWNER]


def test_poll_once_keeps_offset_when_no_updates(journal):
    offset = 3

    assert (
        poll_once(FakeClient(), ALLOWED, FakeIntake(), offset=offset, journal=journal)
        == offset
    )


def test_parse_chat_ids_accepts_commas_spaces_and_negative_ids():
    assert parse_chat_ids("111, -100222 ,") == frozenset({111, -100222})


def test_parse_chat_ids_rejects_non_numbers():
    with pytest.raises(ConfigError, match="abc"):
        parse_chat_ids("111,abc")


def test_load_config_reads_env():
    env = {"TELEGRAM_BOT_TOKEN": "t0k", "TELEGRAM_ALLOWED_CHAT_IDS": "111"}

    assert load_config(env) == BotConfig(token="t0k", allowed_chat_ids=ALLOWED)


@pytest.mark.parametrize(
    "env",
    [
        {"TELEGRAM_ALLOWED_CHAT_IDS": "111"},
        {"TELEGRAM_BOT_TOKEN": "t0k"},
        {"TELEGRAM_BOT_TOKEN": "t0k", "TELEGRAM_ALLOWED_CHAT_IDS": " , "},
    ],
)
def test_load_config_requires_token_and_nonempty_allowlist(env):
    with pytest.raises(ConfigError):
        load_config(env)


def test_main_exits_1_on_missing_config():
    assert bot_main({}) == 1


def test_bot_config_repr_hides_token():
    assert "t0k" not in repr(BotConfig(token="t0k", allowed_chat_ids=ALLOWED))


def _response(payload):
    return io.BytesIO(json.dumps(payload).encode())


def test_client_get_updates_posts_offset_and_returns_result():
    with patch(
        "src.bot.telegram_api.urlopen",
        return_value=_response({"ok": True, "result": [{"update_id": 1}]}),
    ) as urlopen:
        result = TelegramClient("t0k").get_updates(offset=4, timeout=30)

    assert result == [{"update_id": 1}]
    request = urlopen.call_args.args[0]
    assert request.full_url == "https://api.telegram.org/bott0k/getUpdates"
    assert json.loads(request.data) == {
        "offset": 4,
        "timeout": 30,
        "allowed_updates": ["message"],
    }


def test_client_send_message():
    with patch(
        "src.bot.telegram_api.urlopen",
        return_value=_response({"ok": True, "result": {}}),
    ) as urlopen:
        TelegramClient("t0k").send_message(111, "안녕")

    request = urlopen.call_args.args[0]
    assert request.full_url.endswith("/sendMessage")
    assert json.loads(request.data) == {"chat_id": 111, "text": "안녕"}


def test_client_raises_on_api_error_without_token_in_message():
    with (
        patch(
            "src.bot.telegram_api.urlopen",
            return_value=_response({"ok": False, "description": "Unauthorized"}),
        ),
        pytest.raises(RuntimeError, match="Unauthorized") as exc,
    ):
        TelegramClient("t0k").get_updates(offset=None, timeout=30)

    assert "t0k" not in str(exc.value)


def test_client_get_me_returns_the_bot_username():
    with patch(
        "src.bot.telegram_api.urlopen",
        return_value=_response({"ok": True, "result": {"username": "thesis_bot"}}),
    ) as urlopen:
        username = TelegramClient("t0k").get_me()

    assert username == "thesis_bot"
    assert urlopen.call_args.args[0].full_url.endswith("/getMe")


def test_client_repr_hides_token():
    assert "t0k" not in repr(TelegramClient("t0k"))


def test_client_get_file_returns_file_path():
    with patch(
        "src.bot.telegram_api.urlopen",
        return_value=_response(
            {"ok": True, "result": {"file_path": "documents/a.pdf"}}
        ),
    ) as urlopen:
        path = TelegramClient("t0k").get_file("F1")

    assert path == "documents/a.pdf"
    assert json.loads(urlopen.call_args.args[0].data) == {"file_id": "F1"}


def test_client_get_file_retries_once_on_timeout():
    ok = _response({"ok": True, "result": {"file_path": "documents/a.pdf"}})
    with patch(
        "src.bot.telegram_api.urlopen",
        side_effect=[TimeoutError("The read operation timed out"), ok],
    ) as urlopen:
        path = TelegramClient("t0k").get_file("F1")

    assert path == "documents/a.pdf"
    assert urlopen.call_count == 2  # noqa: PLR2004 - first try + one retry


def test_client_get_file_retries_once_on_connect_timeout():
    ok = _response({"ok": True, "result": {"file_path": "documents/a.pdf"}})
    with patch(
        "src.bot.telegram_api.urlopen",
        side_effect=[URLError(TimeoutError("timed out")), ok],
    ) as urlopen:
        path = TelegramClient("t0k").get_file("F1")

    assert path == "documents/a.pdf"
    assert urlopen.call_count == 2  # noqa: PLR2004 - first try + one retry


def test_client_get_file_does_not_retry_other_url_errors():
    with (
        patch(
            "src.bot.telegram_api.urlopen",
            side_effect=URLError(ConnectionRefusedError("refused")),
        ) as urlopen,
        pytest.raises(URLError),
    ):
        TelegramClient("t0k").get_file("F1")

    assert urlopen.call_count == 1


def test_client_get_file_raises_after_second_timeout():
    with (
        patch(
            "src.bot.telegram_api.urlopen",
            side_effect=[TimeoutError("first"), TimeoutError("second")],
        ) as urlopen,
        pytest.raises(TimeoutError, match="second"),
    ):
        TelegramClient("t0k").get_file("F1")

    assert urlopen.call_count == 2  # noqa: PLR2004 - first try + one retry


def test_client_short_calls_use_request_timeout():
    with patch(
        "src.bot.telegram_api.urlopen",
        side_effect=[
            _response({"ok": True, "result": {"file_path": "documents/a.pdf"}}),
            _response({"ok": True, "result": {}}),
        ],
    ) as urlopen:
        client = TelegramClient("t0k")
        client.get_file("F1")
        client.send_message(111, "안녕")

    assert [c.kwargs["timeout"] for c in urlopen.call_args_list] == [30, 30]


def _pdf_response(length):
    header = b"" if length is None else f"Content-Length: {length}\r\n".encode()
    sock = Mock()
    sock.makefile.return_value = io.BytesIO(
        b"HTTP/1.1 200 OK\r\n" + header + b"\r\n%PDF-1.7 body"
    )
    response = HTTPResponse(sock)
    response.begin()
    return response


def test_truncated_pdf_download_is_discarded(tmp_path):
    client = TelegramClient("t0k")
    queue = JobQueue(lambda _job: None)
    inbox = tmp_path / "inbox"
    intake = Intake(
        client, queue, inbox=inbox, workdir=tmp_path, count_pages=lambda _: None
    )
    with (
        patch.object(client, "get_file", return_value="documents/a.pdf"),
        patch("src.bot.telegram_api.urlopen", return_value=_pdf_response(12000)),
    ):
        reply = intake.prepare(OWNER, {"file_id": "F1", "file_name": "a.pdf"})

    assert reply == DOWNLOAD_FAILED
    assert queue.pending() == []
    assert not (inbox / "a.pdf").exists()


@pytest.mark.parametrize("length", [None, len(b"%PDF-1.7 body")])
def test_client_download_file_writes_bytes(tmp_path, length):
    dest = tmp_path / "a.pdf"

    with patch(
        "src.bot.telegram_api.urlopen", return_value=_pdf_response(length)
    ) as urlopen:
        TelegramClient("t0k").download_file("documents/a.pdf", dest)

    assert dest.read_bytes() == b"%PDF-1.7 body"
    request = urlopen.call_args.args[0]
    assert request.full_url == "https://api.telegram.org/file/bott0k/documents/a.pdf"


@pytest.mark.parametrize(
    ("suffix", "content", "media_type"),
    [
        ("txt", "  번역문\n".encode(), b"text/plain; charset=utf-8"),
        ("hwpx", b"PK\x03\x04\xff", b"application/octet-stream"),
    ],
)
def test_client_send_document_uploads_multipart(tmp_path, suffix, content, media_type):
    ko = tmp_path / f"논문_ko.{suffix}"
    ko.write_bytes(content)

    with patch(
        "src.bot.telegram_api.urlopen",
        return_value=_response({"ok": True, "result": {}}),
    ) as urlopen:
        TelegramClient("t0k").send_document(OWNER, ko, "번역본")

    request = urlopen.call_args.args[0]
    assert request.full_url.endswith("/sendDocument")
    assert request.get_header("Content-type").startswith(
        "multipart/form-data; boundary="
    )
    body = request.data
    assert b"Content-Type: " + media_type + b"\r\n\r\n" + content + b"\r\n" in body
    assert f'filename="{ko.name}"'.encode() in body
    assert b'name="chat_id"\r\n\r\n111\r\n' in body
    assert "번역본".encode() in body


class FakeLibc:
    def __init__(self, result=0):
        self.result = result
        self.calls: list[tuple[int, ...]] = []

    def prctl(self, *args):
        self.calls.append(args)
        return self.result


def test_disable_dumpable_calls_prctl_on_linux():
    libc = FakeLibc()

    assert disable_dumpable("linux", lambda: libc) is True
    assert libc.calls == [(PR_SET_DUMPABLE, 0, 0, 0, 0)]


def test_disable_dumpable_is_noop_elsewhere():
    assert disable_dumpable("darwin", FakeLibc) is False


def test_disable_dumpable_raises_when_prctl_fails():
    with pytest.raises(OSError, match="prctl"):
        disable_dumpable("linux", lambda: FakeLibc(result=-1))


def test_main_refuses_to_start_when_hardening_fails():
    env = {"TELEGRAM_BOT_TOKEN": "t0k", "TELEGRAM_ALLOWED_CHAT_IDS": "111"}

    with patch("src.bot.main.disable_dumpable", side_effect=OSError("prctl")):
        assert bot_main(env) == 1


def test_poll_once_survives_a_failing_update_and_still_advances(journal):
    class BoomIntake(FakeIntake):
        def accept(self, job, pages):
            if job.document["file_name"] == "boom.pdf":
                raise KeyError(job.document["file_name"])
            return super().accept(job, pages)

    client = FakeClient(
        [_doc_update(OWNER, 5, file_name="boom.pdf"), _doc_update(OWNER, 6)]
    )
    intake = BoomIntake()

    offset = poll_once(client, ALLOWED, intake, offset=None, journal=journal)

    assert offset == 6 + 1
    assert poll_once(client, ALLOWED, intake, None, journal=journal) == offset
    assert len(intake.accepted) == 1


BLOCKED = "403 Forbidden: bot was blocked by the user"


def test_poll_once_advances_even_when_reply_fails(journal):
    class FailingSend(FakeClient):
        def send_message(self, _chat_id, _text):
            raise OSError(BLOCKED)

    client = FailingSend([_doc_update(OWNER, 9)])
    intake = FakeIntake()

    for _ in range(2):
        assert poll_once(client, ALLOWED, intake, offset=None, journal=journal) == 9 + 1
    assert len(intake.accepted) == 1


def test_isolation_is_off_and_warned_when_not_root(tmp_path, caplog):
    assert build_isolation(tmp_path, shared_tmp=(), euid=1000, pid=4321) is None
    assert "격리" in caplog.text
    assert "남은 프로세스도 정리하지 않습니다" in caplog.text


def test_non_root_pid_1_warning_does_not_claim_missing_cleanup(tmp_path, caplog):
    # As PID 1 the runner still sweeps same-UID strays after each job.
    assert build_isolation(tmp_path, shared_tmp=(), euid=1000, pid=1) is None
    assert "격리" in caplog.text
    assert "정리하지 않습니다" not in caplog.text


def test_isolation_is_built_and_reset_when_root(tmp_path):
    jobs = tmp_path / "jobs"
    (jobs / "stale").mkdir(parents=True)

    template = tmp_path / "claude-home"
    (template / ".claude").mkdir(parents=True)

    shared = tmp_path / "shared-tmp"
    shared.mkdir()
    with patch("src.bot.workspace._remove_owned") as cleanup:
        iso = build_isolation(
            tmp_path,
            euid=0,
            jobs_dir=jobs,
            home_template=template,
            shared_tmp=(shared,),
        )
    assert [call.args[0] for call in cleanup.call_args_list] == [shared]

    assert iso is not None
    assert iso.home_template == template
    assert iso.outputs_dir == tmp_path / "outputs"
    assert list(jobs.iterdir()) == []


def test_isolation_snapshots_through_the_shared_glossary(tmp_path):
    template = tmp_path / "claude-home"
    (template / ".claude").mkdir(parents=True)
    glossary = Glossary(tmp_path / "glossary.json")

    iso = build_isolation(
        tmp_path,
        euid=0,
        jobs_dir=tmp_path / "jobs",
        shared_tmp=(),
        home_template=template,
        glossary=glossary,
    )

    assert iso is not None
    assert iso.glossary is glossary


def test_isolation_refuses_missing_home_template(tmp_path):
    # A broken image would otherwise run every job without the prod plugin.
    with pytest.raises(FileNotFoundError, match="claude-home"):
        build_isolation(
            tmp_path,
            euid=0,
            jobs_dir=tmp_path / "jobs",
            shared_tmp=(),
            home_template=tmp_path / "claude-home",
        )


def test_main_exits_1_when_isolation_cannot_start():
    env = {"TELEGRAM_BOT_TOKEN": "t0k", "TELEGRAM_ALLOWED_CHAT_IDS": "111"}

    with (
        patch("src.bot.main.disable_dumpable", return_value=False),
        patch("src.bot.main.build_isolation", side_effect=FileNotFoundError),
        patch("src.bot.main._serve") as serve,
    ):
        assert bot_main(env) == 1
    serve.assert_not_called()


def _http_error(code):
    return HTTPError("https://api.telegram.org", code, "err", Message(), None)


@pytest.mark.parametrize(
    "exc",
    [
        URLError(ConnectionResetError(104, "Connection reset by peer")),
        RemoteDisconnected("Remote end closed connection without response"),
        TimeoutError("The read operation timed out"),
        _http_error(502),
    ],
)
def test_transient_poll_failure_logs_info_until_threshold(exc, caplog):
    failures = PollFailures()
    with caplog.at_level(logging.INFO, logger="src.bot.main"):
        for _ in range(POLL_FAILURE_WARN_AFTER):
            failures.record(exc)

    levels = [r.levelno for r in caplog.records]
    assert levels == [logging.INFO] * (POLL_FAILURE_WARN_AFTER - 1) + [logging.WARNING]


def test_successful_poll_resets_the_consecutive_failure_count(caplog):
    failures = PollFailures()
    exc = URLError(ConnectionResetError(104, "reset"))
    with caplog.at_level(logging.INFO, logger="src.bot.main"):
        for _ in range(POLL_FAILURE_WARN_AFTER - 1):
            failures.record(exc)
        failures.reset()
        failures.record(exc)

    assert all(r.levelno == logging.INFO for r in caplog.records)


@pytest.mark.parametrize(
    "exc", [_http_error(409), _http_error(401), ValueError("bad json")]
)
def test_non_transient_poll_failure_warns_immediately(exc, caplog):
    with caplog.at_level(logging.INFO, logger="src.bot.main"):
        PollFailures().record(exc)

    assert [r.levelno for r in caplog.records] == [logging.WARNING]


def test_repeated_ids_and_stale_offsets(journal):
    updates = [_doc_update(OWNER, i, file_id=str(i)) for i in (8, 7, 8, 5)]
    client, intake = FakeClient(updates), FakeIntake()
    offset = poll_once(client, ALLOWED, intake, 7, journal=journal)
    assert [doc["file_id"] for _, doc in intake.accepted] == ["7", "8"]
    assert offset == 8 + 1


def test_repeated_updates_do_not_enqueue_twice_after_restart(tmp_path):
    inbox = tmp_path / "inbox"
    queue = JobQueue(lambda _job: None)
    client = FakeClient([_doc_update(OWNER, i) for i in (8, 7, 8, 5)])
    download = Mock()
    download.download_file.side_effect = lambda _, dest: dest.write_bytes(b"%PDF-")
    intake = Intake(
        download, queue, inbox=inbox, workdir=tmp_path, count_pages=lambda _: None
    )
    with open_journal(inbox, "test_bot") as journal:
        offset = poll_once(client, ALLOWED, intake, 7, journal=journal)
        assert offset == 8 + 1
        assert poll_once(client, ALLOWED, intake, offset, journal=journal) == offset
    client.updates = [_doc_update(OWNER, i) for i in (7, 8, 9)]
    with open_journal(inbox, "test_bot") as journal:
        assert poll_once(client, ALLOWED, intake, None, journal=journal) == 9 + 1
    unique_count = len({7, 8, 9})
    assert len(queue.pending()) == unique_count
    assert download.download_file.call_count == unique_count
    assert len(client.sent) == unique_count


def test_journal_failure_does_not_ack_or_repeat_earlier_jobs(journal):
    client = FakeClient([_doc_update(OWNER, 5), _doc_update(OWNER, 6)])
    intake = FakeIntake()
    claim = journal.claim

    def fail_second(update_id, message):
        if update_id == client.updates[1]["update_id"]:
            msg = "disk full"
            raise OSError(msg)
        return claim(update_id, message)

    with (
        patch.object(journal, "claim", side_effect=fail_second),
        pytest.raises(OSError, match="disk full"),
    ):
        poll_once(client, ALLOWED, intake, None, journal=journal)
    assert len(intake.accepted) == 1
    assert poll_once(client, ALLOWED, intake, None, journal=journal) == 6 + 1
    assert len(intake.accepted) == len(client.updates)


def test_no_claim_for_unauthorized_chat(journal):
    client = FakeClient([_doc_update(999, 5)])
    with patch.object(journal, "claim") as claim:
        assert poll_once(client, ALLOWED, FakeIntake(), None, journal=journal) == 5 + 1
    claim.assert_not_called()
    assert not client.sent


def test_partial_glossary_edit_is_not_replayed(tmp_path, journal):
    path = tmp_path / "glossary.json"
    glossary = Glossary(path)
    glossary.add([("term", "번역")])
    client = FakeClient([_text_update(OWNER, "/delete term")])
    with patch.object(client, "send_message", side_effect=TimeoutError):
        poll_once(client, ALLOWED, FakeIntake(), None, glossary, journal=journal)
    glossary.add([("term", "수정")])
    poll_once(client, ALLOWED, FakeIntake(), None, glossary, journal=journal)
    assert glossary.entries() == [{"term": "term", "translation": "수정"}]
    assert not client.sent


def test_failed_update_keeps_locator_only_and_does_not_replay(tmp_path):
    inbox = tmp_path / "inbox"
    update = _doc_update(OWNER, 42)
    update["message"]["message_id"] = 73
    client, intake = FakeClient([update, _doc_update(OWNER, 43)]), FakeIntake()
    with (
        open_journal(inbox, "test_bot") as log,
        patch.object(client, "send_message", side_effect=[TimeoutError, None]),
    ):
        offset = poll_once(client, ALLOWED, intake, None, journal=log)
        assert offset == 43 + 1
        assert poll_once(client, ALLOWED, intake, offset, journal=log) == offset
    with open_journal(inbox, "test_bot") as log:
        poll_once(client, ALLOWED, intake, None, journal=log)
        rows = log.db.execute(
            "SELECT update_id, chat_id, message_id FROM updates ORDER BY update_id"
        )
        assert rows.fetchall() == [(42, OWNER, 73), (43, None, None)]
    assert len(intake.accepted) == len(client.updates)
    path = inbox / ".telegram" / "updates.sqlite3"
    assert b"paper.pdf" not in path.read_bytes()


def test_download_failure_does_not_multiply_get_file_retries(tmp_path):
    queue = JobQueue(lambda _job: None)
    intake = Intake(
        TelegramClient("t0k"), queue, inbox=tmp_path / "inbox", workdir=tmp_path
    )
    with patch("src.bot.telegram_api.urlopen", side_effect=TimeoutError) as request:
        assert intake.prepare(OWNER, {"file_id": "F1"}) == DOWNLOAD_FAILED
    assert request.call_count == 2  # noqa: PLR2004 - getFile retries once
    assert queue.pending() == []


def test_interrupted_claim_is_not_replayed_after_restart(tmp_path, caplog):
    inbox = tmp_path / "inbox"
    client = FakeClient([_doc_update(OWNER, 42)])
    intake = FakeIntake()
    with (
        open_journal(inbox, "test_bot") as journal,
        patch.object(journal, "complete", side_effect=KeyboardInterrupt),
        pytest.raises(KeyboardInterrupt),
    ):
        poll_once(client, ALLOWED, intake, None, journal=journal)
    with open_journal(inbox, "test_bot") as journal:
        poll_once(client, ALLOWED, intake, None, journal=journal)
    assert "업데이트 42" in caplog.text
    assert len(intake.accepted) == 1


def test_old_receipts_do_not_block_reused_ids_after_inactivity(journal):
    update = _doc_update(OWNER, 42)
    assert journal.claim(42, update["message"])
    journal.complete(42)
    journal.db.execute("UPDATE updates SET received = unixepoch('now', '-8 days')")
    assert journal.claim(42, update["message"])


def test_long_idle_poll_accepts_lower_update_id(journal):
    client, intake = FakeClient([_doc_update(OWNER, 900000)]), FakeIntake()
    offset = poll_once(client, ALLOWED, intake, None, journal=journal)
    client.updates = [_doc_update(OWNER, 500)]
    with patch("time.monotonic", return_value=float("inf")):
        assert poll_once(client, ALLOWED, intake, offset, journal=journal) == 500 + 1
    assert client.offsets == [None, None]
    assert len(intake.accepted) == len(client.offsets)


def test_restart_before_ack_reports_queued_update(tmp_path, caplog):
    inbox = tmp_path / "inbox"
    client, intake = FakeClient([_doc_update(OWNER, 42)]), FakeIntake()
    with open_journal(inbox, "test_bot") as journal:
        poll_once(client, ALLOWED, intake, None, journal=journal)
    with open_journal(inbox, "test_bot") as journal:
        poll_once(client, ALLOWED, intake, None, journal=journal)
    assert "업데이트 42" in caplog.text
    assert len(intake.accepted) == 1


def test_restart_during_download_allows_safe_redelivery(tmp_path):
    inbox = tmp_path / "inbox"
    queue = JobQueue(lambda _job: None)
    client = FakeClient([_doc_update(OWNER, 42)])
    download = Mock()
    intake = Intake(
        download, queue, inbox=inbox, workdir=tmp_path, count_pages=lambda _: None
    )

    def interrupt(_, dest):
        dest.write_bytes(b"partial")
        raise KeyboardInterrupt

    download.download_file.side_effect = interrupt
    with open_journal(inbox, "test_bot") as journal, pytest.raises(KeyboardInterrupt):
        poll_once(client, ALLOWED, intake, None, journal=journal)
    assert not queue.pending()
    download.download_file.side_effect = lambda _, dest: dest.write_bytes(b"%PDF-")
    with open_journal(inbox, "test_bot") as journal:
        poll_once(client, ALLOWED, intake, None, journal=journal)
        poll_once(client, ALLOWED, intake, None, journal=journal)
    assert len(queue.pending()) == 1
    assert queue.pending()[0].pdf_path.read_bytes() == b"%PDF-"
    assert len(client.sent) == 1


def test_failed_receipt_write_discards_only_unqueued_download(tmp_path, journal):
    inbox = tmp_path / "inbox"
    existing = inbox / "paper.pdf"
    existing.write_bytes(b"existing")
    queue = JobQueue(lambda _job: None)
    client = FakeClient([_doc_update(OWNER, 42)])
    download = Mock()
    download.download_file.side_effect = lambda _, dest: dest.write_bytes(b"%PDF-")
    intake = Intake(
        download, queue, inbox=inbox, workdir=tmp_path, count_pages=lambda _: None
    )
    with patch.object(journal, "claim", side_effect=OSError), pytest.raises(OSError):
        poll_once(client, ALLOWED, intake, None, journal=journal)
    assert not queue.pending()
    assert list(inbox.glob("*.pdf")) == [existing]
    assert existing.read_bytes() == b"existing"


def test_failed_first_poll_after_idle_never_reuses_old_offset(journal):
    client, intake = FakeClient([_doc_update(OWNER, 900000)]), FakeIntake()
    offset = poll_once(client, ALLOWED, intake, None, journal=journal)
    journal.last_update -= 8 * 24 * 60 * 60
    client.updates = [_doc_update(OWNER, 500)]
    with patch.object(journal, "claim", side_effect=OSError), pytest.raises(OSError):
        poll_once(client, ALLOWED, intake, offset, journal=journal)
    assert poll_once(client, ALLOWED, intake, offset, journal=journal) == 500 + 1
    assert client.offsets == [None, None, None]
    assert len(intake.accepted) == 2  # noqa: PLR2004 - one per ID sequence
