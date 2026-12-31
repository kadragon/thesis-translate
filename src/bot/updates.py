"""Local receipts for Telegram updates. Never replay an uncertain side effect."""

from __future__ import annotations

import logging
import sqlite3
import time
from contextlib import closing, contextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

logger = logging.getLogger(__name__)


class UpdateJournal:
    """Keep the message locator until both dispatch and acknowledgement succeed."""

    def __init__(self, db: sqlite3.Connection, bot: str) -> None:
        self.db = db
        self.bot = bot
        self.last_update = time.monotonic()
        self._completed: set[int] = set()

    def seen(self, update_id: int) -> bool:
        return (
            self.db.execute(
                """SELECT 1 FROM updates WHERE bot = ? AND update_id = ?
               AND received >= unixepoch('now', '-2 days')""",
                (self.bot, update_id),
            ).fetchone()
            is not None
        )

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
        self._completed.add(update_id)

    def confirm(self, offset: int) -> None:
        # Only clear this process's successes. A previous process may have
        # stopped after enqueueing but before its worker ran the job.
        confirmed = {i for i in self._completed if i < offset}
        if not confirmed:
            return
        with self.db:
            self.db.executemany(
                """UPDATE updates SET chat_id = NULL, message_id = NULL
                   WHERE bot = ? AND update_id = ?""",
                ((self.bot, i) for i in confirmed),
            )
        self._completed.difference_update(confirmed)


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
