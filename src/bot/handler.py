"""Per-update logic: allowlist gate, document checks, hand-off to intake."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Protocol

from src.bot.glossary import handle_glossary_messages

if TYPE_CHECKING:
    from collections.abc import Set as AbstractSet

    from src.bot.glossary import Glossary
    from src.bot.updates import UpdateJournal

logger = logging.getLogger(__name__)

PDF_MIME = "application/pdf"
# Bot API getFile refuses files above 20 MB.
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
HINT = (
    "번역할 논문 PDF 파일을 보내 주세요.\n\n"
    "용어집: 영어 용어 → 번역어 형식의 줄을 보내면 추가합니다.\n"
    "/glossary 목록 보기\n"
    "/update 영어 용어 → 새 번역어: 번역어 변경\n"
    "/delete 영어 용어: 삭제"
)
NOT_PDF = "PDF 파일만 번역할 수 있습니다."
TOO_LARGE = "20 MB를 넘는 파일은 받을 수 없습니다(Telegram 봇 제한)."


class Sender(Protocol):
    def send_message(self, chat_id: int, text: str) -> None: ...


class Acceptor(Protocol):
    def accept(self, chat_id: int, document: dict[str, Any]) -> str: ...


def _is_pdf(document: dict[str, Any]) -> bool:
    name = str(document.get("file_name") or "")
    return document.get("mime_type") == PDF_MIME or name.lower().endswith(".pdf")


def handle_update(  # noqa: PLR0913, PLR0917 - glossary wiring is optional
    update: dict[str, Any],
    allowed: AbstractSet[int],
    client: Sender,
    intake: Acceptor,
    glossary: Glossary | None = None,
    bot_username: str | None = None,
    *,
    journal: UpdateJournal,
) -> None:
    """Reply to one update. Chats outside ``allowed`` are dropped silently.

    The allowlist check comes before anything else — no download, no reply
    (AGENTS.md golden principle 2).
    """
    message = update.get("message")
    if not isinstance(message, dict):
        return
    chat_id = message.get("chat", {}).get("id")
    if chat_id not in allowed:
        logger.info("허용되지 않은 채팅의 메시지를 무시했습니다: %s", chat_id)
        return
    update_id = update["update_id"]
    if not journal.claim(update_id, message):
        return
    try:
        _respond(message, chat_id, client, intake, glossary, bot_username)
    except Exception:
        logger.exception(
            "업데이트 %d 처리 실패. 재실행 전 확인이 필요합니다.", update_id
        )
    else:
        journal.complete(update_id)


def _respond(  # noqa: PLR0913, PLR0917 - same collaborators as handle_update
    message: dict[str, Any],
    chat_id: int,
    client: Sender,
    intake: Acceptor,
    glossary: Glossary | None,
    bot_username: str | None,
) -> None:
    document = message.get("document")
    text = message.get("text")
    if glossary is not None and isinstance(text, str):
        replies = handle_glossary_messages(text, glossary, bot_username)
        if replies is not None:
            for reply in replies:
                client.send_message(chat_id, reply)
            return
    if not isinstance(document, dict):
        client.send_message(chat_id, HINT)
    elif not _is_pdf(document):
        client.send_message(chat_id, NOT_PDF)
    elif (document.get("file_size") or 0) > MAX_DOWNLOAD_BYTES:
        client.send_message(chat_id, TOO_LARGE)
    else:
        client.send_message(chat_id, intake.accept(chat_id, document))
