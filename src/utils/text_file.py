"""Read text files, naming the file when its encoding is wrong."""

import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory


class NotUtf8Error(ValueError):
    """A text file is not UTF-8; the message is Korean and names the file."""


def read_text(path: Path) -> str:
    """Return the file's UTF-8 text; raise ``NotUtf8Error`` for another encoding."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        msg = f"UTF-8 텍스트 파일이 아닙니다: {path}"
        raise NotUtf8Error(msg) from exc


def replace_text(path: Path, text: str) -> None:
    """Replace a UTF-8 file only after writing the complete text."""
    # Follow a symlink as open("w") did, without truncating its target on error.
    target = path.resolve(strict=True)
    if not os.access(target, os.W_OK):
        raise PermissionError(target)
    with TemporaryDirectory(dir=target.parent) as directory:
        scratch = Path(directory) / target.name
        scratch.write_text(text, encoding="utf-8")
        shutil.copymode(target, scratch)
        scratch.replace(target)
