"""Read and write UTF-8 text files."""

import errno
import os
import shutil
from contextlib import suppress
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


def _create_exclusive(target: Path, text: str) -> None:
    """Write directly when the filesystem cannot publish a hard link."""
    output = target.open("x", encoding="utf-8")
    created = os.fstat(output.fileno())
    try:
        with output:
            output.write(text)
    except BaseException:
        # A different writer may have replaced the failed file.
        with suppress(FileNotFoundError):
            if os.path.samestat(created, target.lstat()):
                target.unlink()
        raise


def write_text_atomic(path: Path, text: str, *, replace: bool) -> None:
    """Stage UTF-8 text and publish it atomically where supported."""
    # Resolve directory links before tempfile normalizes "..", and reject
    # missing components instead of silently skipping over them.
    target = path.parent.resolve(strict=True) / path.name
    links: set[Path] = set()
    while replace and target.is_symlink():
        if target in links:
            raise PermissionError(path)
        links.add(target)
        # Only the final file may be missing, including through a link chain.
        linked = target.parent / target.readlink()
        target = linked.parent.resolve(strict=True) / linked.name
    with TemporaryDirectory(dir=target.parent) as directory:
        scratch = Path(directory) / target.name
        scratch.write_text(text, encoding="utf-8")
        if not replace:
            try:
                os.link(scratch, target)
            except OSError as exc:
                if exc.errno not in {errno.EPERM, errno.ENOTSUP, errno.ENOSYS}:
                    raise
                _create_exclusive(target, text)
            return
        if target.exists():
            if not path.is_file() or not os.access(path, os.W_OK):
                raise PermissionError(target)
            shutil.copymode(target, scratch)
        scratch.replace(target)
