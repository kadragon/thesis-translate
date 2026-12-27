"""Read and write UTF-8 text files."""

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


def write_text_atomic(path: Path, text: str, *, replace: bool) -> None:
    """Publish complete UTF-8 text without overwriting a concurrent create."""
    # Follow symlinks for in-place edits, but never for exclusive creation.
    # Resolving a missing/../ component can silently select a different file.
    target = path.resolve() if replace and path.is_symlink() else path
    with TemporaryDirectory(dir=target.parent) as directory:
        scratch = Path(directory) / target.name
        scratch.write_text(text, encoding="utf-8")
        if not replace:
            os.link(scratch, target)
            return
        if target.exists():
            if not path.is_file() or not os.access(path, os.W_OK):
                raise PermissionError(target)
            shutil.copymode(target, scratch)
        scratch.replace(target)
