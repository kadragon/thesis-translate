"""Output formatting utility for translation results."""

import io
import logging
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from src.utils.text_file import read_text

logger = logging.getLogger(__name__)


class OutputFormatter:
    """Utility class for formatting translation output files."""

    @staticmethod
    def format_output(file_path: str) -> None:
        """
        Format the output file by adding indentation to non-empty lines.

        Each non-empty line that doesn't start with spaces will be prefixed
        with two spaces for consistent indentation.

        Args:
            file_path: Path to the output file to format.

        Raises:
            FileNotFoundError: If the file does not exist.
            NotUtf8Error: If the file is not UTF-8.
        """
        output_path = Path(file_path)

        lines = io.StringIO(read_text(output_path)).readlines()

        new_lines = []
        for line in lines:
            stripped = line.rstrip("\n")
            if stripped.strip() == "":
                # Keep empty lines as-is
                new_lines.append(line)
            elif not stripped.startswith("  "):
                # Add indentation to non-indented lines
                new_lines.append("  " + stripped + "\n")
            else:
                # Keep already indented lines as-is
                new_lines.append(line)

        # Follow a symlink as open("w") did, without truncating its target on error.
        target = output_path.resolve(strict=True)
        if not os.access(target, os.W_OK):
            raise PermissionError(target)
        with TemporaryDirectory(dir=target.parent) as directory:
            scratch = Path(directory) / target.name
            with scratch.open("w", encoding="utf-8") as f:
                f.writelines(new_lines)
            shutil.copymode(target, scratch)
            scratch.replace(target)

        logger.info("Output formatting completed for %s", file_path)
