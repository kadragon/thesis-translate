"""Local receipts for Telegram updates. Never replay an uncertain side effect."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing, contextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

logger = logging.getLogger(__name__)


class UpdateJournal:
    """Commit a message locator before dispatch. Clear it only on success."""

    def __init__(self, db: sqlite3.Connection, bot: str) -> None:
        self.db = db
        self.bot = bot

    def claim(self, update_id: int, message: dict[str, Any]) -> bool:
        with self.db:
            # Telegram retains updates for up to 24 hours. Allow another day
            # for redelivery, but don't remember IDs across a week of silence.
            self.db.execute(
                "DELETE FROM updates WHERE received < unixepoch('now', '-2 days')"
            )
            result = self.db.execute(
                """INSERT INTO updates (bot, update_id, chat_id, message_id)
                   VALUES (?, ?, ?, ?) ON CONFLICT(bot, update_id) DO NOTHING""",
                (self.bot, update_id, message["chat"]["id"], message.get("message_id")),
            )
        return result.rowcount == 1

    def complete(self, update_id: int) -> None:
        with self.db:
            self.db.execute(
                """UPDATE updates SET chat_id = NULL, message_id = NULL
                   WHERE bot = ? AND update_id = ?""",
                (self.bot, update_id),
            )


@contextmanager
def open_journal(inbox: Path, bot: str) -> Iterator[UpdateJournal]:
    directory = inbox / ".telegram"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "updates.sqlite3")) as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS updates (
                bot TEXT NOT NULL, update_id INTEGER NOT NULL,
                received INTEGER NOT NULL DEFAULT (unixepoch()),
                chat_id INTEGER, message_id INTEGER,
                PRIMARY KEY (bot, update_id)
            )"""
        )
        db.execute("CREATE INDEX IF NOT EXISTS by_time ON updates(received)")
        for (update_id,) in db.execute(
            "SELECT update_id FROM updates WHERE bot = ? AND chat_id IS NOT NULL",
            (bot,),
        ):
            logger.warning("업데이트 %d 처리 결과를 확인해 주세요.", update_id)
        yield UpdateJournal(db, bot)
