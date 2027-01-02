# 기여 안내

English contributions are welcome. Run the checks below and reproduce problems with a synthetic or openly licensed PDF. Never post copyrighted papers, translations, keys or personal data in issues or pull requests.

## 개발 환경과 검사

[설치 안내](README.md#준비)에 따라 uv와 Poppler를 준비하고 저장소 최상위 폴더에서 [CI](.github/workflows/ci.yml)와 같은 명령을 실행하세요. `uv sync`가 프로젝트를 빌드하고 개발 도구까지 설치합니다.

```bash
uv python install 3.12
uv sync --all-extras
uv run ruff check .
uv run ruff format --check .
uv run mypy .
uv run pytest
```

배포 파일이 필요할 때만 **개인 자료나 `.env`가 없는 새 복제본**에서 `uv build`를 실행하세요. CI에는 없는 단계입니다. 소스 압축 파일에 작업 폴더의 PDF나 번역문이 포함될 수 있으므로 공유 전에 `tar -tf dist/*.tar.gz`로 목록을 확인하세요.

동작을 바꾸는 PR은 먼저 실패하는 테스트를 작성하고 변경 이유와 검사 결과를 적어 주세요.

## 추출·출력 오류 제보

1. 가상의 문장과 표로 작은 PDF를 만들거나, 공개 라이선스가 적용된 PDF의 원문 링크와 라이선스를 알려 주세요.
2. 운영체제, Python과 Poppler 버전(`pdftotext -v`), 커밋 번호, 실행한 명령과 옵션을 적어 주세요.
3. 문제가 생긴 쪽이나 표 번호를 밝히고 기대한 결과와 실제 결과를 비교해 주세요. 예를 들어 “2쪽 오른쪽 단 첫 문단이 왼쪽 단보다 먼저 나옵니다”처럼 적으면 됩니다. HWPX 표시 문제는 열어 본 프로그램과 버전도 알려 주세요.

**이슈와 PR에 저작권이 있는 논문, 번역문, API 키나 토큰을 절대 올리지 마세요.** 로그와 화면 캡처에서도 본문, 개인정보, 로컬 경로와 인증 정보를 지워 주세요.
