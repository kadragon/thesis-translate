# Third-party notices

The [MIT license](LICENSE) covers this project's own code and documentation.
The source tree includes the project’s translate-paper instructions, a link to
those instructions, an example glossary and test fixtures. It ships no paper,
translation, font file, HWPX template, third-party executable or plugin.
HWPX export uses `HwpxDocument.new()` from python-hwpx and requests fonts
such as Malgun Gothic by name. Display depends on locally installed fonts.

## Separately installed software

- [Locked Python packages](uv.lock) include Rich and pdfplumber (MIT) and
  [python-hwpx](https://github.com/airmang/python-hwpx) (Apache-2.0).
  Development tools Ruff, mypy, pre-commit, pytest and pytest-cov use MIT.
  Keep each distribution's license and relevant notices when redistributing
  dependencies, including PDFium and its dependency licenses in pypdfium2,
  and the MPL-2.0 terms for pathspec in development environments.
- Python uses the PSF license. uv is available under MIT or Apache-2.0.
  [Poppler](https://formulae.brew.sh/formula/poppler) (GPL-2.0-only or
  GPL-3.0-only in Homebrew) supplies separate commands `pdftotext` and
  `pdfinfo`. Check the actual distribution's license and corresponding
  source obligations before distributing its binaries.
- The Docker build installs additional software, including Poppler,
  [Claude Code](https://github.com/anthropics/claude-code/blob/main/LICENSE.md)
  and the [prod plugin](https://github.com/kadragon/agent-toolkit).
  Check the base image, packages, service terms and plugin permissions before
  sharing an image. This repository grants no redistribution rights to them.

## python-hwpx attribution

python-hwpx, Copyright 2025-2026 airmang. This product includes software
developed by airmang when installed. Preserve the package's [Apache license](https://www.apache.org/licenses/LICENSE-2.0)
and applicable [NOTICE](https://github.com/airmang/python-hwpx/blob/main/NOTICE)
attributions when redistributing it. Its Hancom specification notice reads

> 본 제품은 한글과컴퓨터의 ᄒᆞᆫ글 문서 파일(.hwp) 공개 문서를 참고하여 개발하였습니다.

HWPX is a Hancom Inc. format and trademark. This project is independent of Hancom.
