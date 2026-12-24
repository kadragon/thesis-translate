"""Read text files, naming the file when its encoding is wrong."""

from pathlib import Path


class NotUtf8Error(ValueError):
    """A text file is not UTF-8; the message is Korean and names the file."""


def read_text(path: Path) -> str:
    """Return the file's UTF-8 text; raise ``NotUtf8Error`` for another encoding."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        msg = f"UTF-8 텍스트 파일이 아닙니다: {path}"
        raise NotUtf8Error(msg) from exc
