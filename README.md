# ScholarTranslate

ScholarTranslate extracts text from English academic PDFs, checks Korean translations and exports editable HWPX documents. Supply your own translation or use Claude Code. See [Contributing](CONTRIBUTING.md) and the [MIT license](LICENSE).

영어 학술 논문 PDF를 한국어로 번역하고 편집 가능한 한글 문서(HWPX)로 저장하는 도구입니다. Claude Code가 번역을 맡고, `thesis-translate` 명령줄 도구는 PDF 추출, 번역 검증, 문서 출력을 담당합니다. 이 도구는 외부 언어 모델 API를 직접 호출하지 않습니다.

## 흐름

1. `pdftotext`로 PDF에서 문단을 추출해 `paper_en.txt`에 한 문단씩 한 줄에 씁니다. 각 쪽의 첫머리에는 `p.N`으로 쪽 번호를 표시합니다.
2. Claude Code가 원문에서 남은 머리말·꼬리말과 참고문헌 목록을 걷어 내고 논문별 용어집(`paper_terms.json`)을 만듭니다. 원문 한 문단을 번역문 한 문단으로 옮겨 `paper_ko.txt`에 저장하고, 정확성을 검토한 뒤 `kr-style` 스킬로 번역투를 다듬습니다.
3. 원문과 번역문의 쪽 표시와 쪽별 문단 수가 일치하는지 검증합니다.
4. 빈 줄을 제외하고 두 칸 들여쓰기가 없는 줄 앞에 공백 두 칸을 붙입니다.

## 준비

**직접 번역한다면 Python, uv, Poppler만 준비하세요.** PDF 추출, 번역문 검증, 원문 병기본과 한글 문서 생성은 모두 로컬에서 할 수 있습니다. 운영자의 컴퓨터, 서버, 텔레그램 봇이나 Claude 계정은 필요 없습니다.

- Python 3.12 이상과 [uv](https://docs.astral.sh/uv/)를 설치합니다.
- PDF 추출에는 Poppler의 `pdftotext`가 필요합니다. macOS에서는 `brew install poppler`로, Ubuntu와 Debian에서는 `sudo apt install poppler-utils`로 설치합니다. 텍스트가 없는 스캔본은 먼저 문자 인식(OCR)을 거쳐야 합니다.

이미 저장소를 복제했다면 최상위 폴더에서 `uv sync`부터 실행하세요.

```bash
git clone https://github.com/kadragon/thesis-translate.git
cd thesis-translate
uv sync
uv run thesis-translate --help
cp glossary.json.example glossary.json   # 공통 용어집을 처음 만들 때만 실행
```

용어집 형식은 `[{"term": "...", "translation": "..."}]`입니다. CLI는 원어와 번역어 양끝의 공백을 무시합니다. 공백을 빼고 빈 항목이 있으면 파일명과 항목 번호를 알려 줍니다. 공통 용어집 경로는 환경 변수 `THESIS_TRANSLATE_GLOSSARY`로 바꿀 수 있습니다.

## 사용법

Claude에 번역을 맡기려면 Claude Code를 설치하고 본인 계정으로 로그인하세요. 논문 내용이 외부 서비스로 전송될 수 있으므로 먼저 이용 조건을 확인하세요. 저장소 최상위 폴더에서 Claude Code를 열고 PDF 경로와 함께 "이 논문 번역해줘"라고 요청하면 [논문 번역 절차](.claude/skills/translate-paper/SKILL.md)를 따릅니다. `translate-paper`는 저장소에 포함되어 있지만 7단계의 [`kr-style`](https://github.com/kadragon/agent-toolkit/tree/HEAD/prod/skills/kr-style)은 별도로 설치해야 합니다.

`kr-style`이 없어도 아래 명령은 모두 실행할 수 있습니다. `polish --commas`는 쉼표만 정리하므로 문체는 직접 다듬으세요. 예시에서는 현재 폴더에 `paper.pdf`를 두고 추출한 원문 한 문단마다 번역문 한 문단을 한 줄에 씁니다.

```bash
uv run thesis-translate extract paper.pdf --start-page 174
# paper_en.txt를 정리한 뒤 p.N 줄을 그대로 유지해 paper_ko.txt로 번역
uv run thesis-translate polish --commas paper_ko.txt  # 연결 어미 뒤의 쉼표 삭제
uv run thesis-translate verify paper_en.txt paper_ko.txt
uv run thesis-translate format paper_ko.txt
uv run thesis-translate dual paper_en.txt paper_ko.txt  # 원문 병기본 paper_dual.txt 생성
```

`--start-page`에는 추출을 시작할 쪽에 인쇄된 번호를 넣습니다. PDF 첫 장이 표지라면 `--first-pdf-page 2`를 추가합니다. `extract`는 여러 쪽에 반복되는 머리말·꼬리말과 감지한 표 격자 안의 글자를 제외하고 그림·표 제목과 표 주석(`Note.`)은 남깁니다. 기존 원문 파일을 덮어쓰려면 `--force`가 필요합니다.

`verify`는 구조가 다르면 문제가 있는 쪽을 알리고 종료 코드 1을 반환합니다. 번역문이 비었거나 쪽 표시만 있어도 실패합니다. 한글이 없거나 길이가 의심스러운 문단, 숫자 누락, 같은 수치의 백분율과 퍼센트포인트 혼동, 용어·그림 및 표 번호의 불일치는 경고만 합니다. 점이나 붙임표가 들어간 번호, 로마 숫자, 연속된 번호를 범위로 옮긴 경우도 확인합니다.

### 용어집 점검

```bash
uv run thesis-translate terms-check glossary.json paper_terms.json
uv run thesis-translate terms-check --source paper_en.txt
```

`terms-check`는 파일을 수정하지 않습니다. 같은 원어가 여러 번 나오면 대소문자를 구분하지 않고 첫 항목을 우선합니다. 번역어가 다르면 채택되지 않은 항목의 파일명과 항목 번호를 표시하고 종료 코드 1을 반환합니다. 번역어까지 같으면 중복 사실만 알립니다.

파일을 지정하지 않으면 공통 용어집만 검사합니다. `--source paper_en.txt`를 주면 `verify`의 기본 순서대로 공통 용어집과 원문 옆의 `paper_terms.json`을 검사합니다. 없는 기본 용어집은 건너뛰지만 직접 지정한 용어집이나 원문이 없거나 용어집 형식이 잘못되면 종료 코드 1을 반환합니다. `verify`에서는 `--glossary`를 반복해 사용할 파일과 순서를 직접 정할 수 있습니다.

## 한글 문서로 저장

원본 PDF와 원문·번역문을 지정하면 A4 크기의 `paper_ko.hwpx`에 개요 제목, 서지 상자, 원문 쪽 표시와 PDF에서 읽은 참고문헌을 넣습니다. 원문 옆에 `paper_terms.json`이 있으면 표 제목을 포함해 용어가 처음 나올 때 원어를 작은 글씨로 병기합니다. 규칙적인 복수형도 인식하며 이미 병기한 원어나 약어는 중복해서 넣지 않습니다.

```bash
uv run thesis-translate hwpx-tables paper.pdf -o paper_tables.json
# paper_tables.json을 paper_tables_ko.json으로 복사해 표 셀을 번역하고 번역문에 빠진 표 제목·주석도 번역
uv run thesis-translate hwpx paper.pdf paper_en.txt paper_ko.txt --tables paper_tables_ko.json
```

표 번호, 행·열 수, 병합 셀을 나타내는 `null`은 그대로 둡니다. 셀 경계를 읽지 못한 표는 원문과 번역문에 표 제목을 남기고 JSON에 표 번호를 키로 추가해 `rows`에 셀을 행별로 입력합니다. `--tables`를 생략하거나 번역 파일에서 표를 누락하면 경고를 표시하고 PDF에서 읽은 원문 셀로 편집 가능한 표를 만듭니다.

PDF에서 확인하기 어려운 서지 항목은 빈칸으로 남깁니다. 번역일은 기본적으로 실행한 날이며 `--translated-on YYYY-MM-DD`로 지정할 수 있습니다. 출력 파일이 이미 있으면 `-o`로 새 경로를 지정하세요. `hwpx`는 `--force`로 기존 한글 문서를 덮어쓸 수 있습니다.

## 텔레그램 봇

봇은 선택 사항입니다. 본인 봇을 운영할 때는 macOS나 Linux에서 Claude Code 인증과 위 스킬을 준비하세요. 일반 사용자로 실행하면 작업별 격리가 적용되지 않습니다.

환경 변수 `TELEGRAM_BOT_TOKEN`에 봇 토큰을, `TELEGRAM_ALLOWED_CHAT_IDS`에 허용할 채팅 ID를 쉼표로 구분해 설정한 뒤 저장소 최상위 폴더에서 `uv run thesis-translate-bot`을 실행합니다. 봇은 허용된 채팅의 PDF만 받아 `claude -p`로 한 번에 한 편씩 번역합니다.

검증에 실패하면 문서를 보내지 않습니다. 검증을 통과하면 한글 문서를 보내고, 한글 문서 생성에 실패하면 사유와 함께 번역문 TXT를 보냅니다. 전송할 파일이 50 MiB를 넘거나 업로드에 실패하면 서버의 파일 경로를 알려 줍니다.

기본 Docker 이미지는 빌드할 때 외부 저장소 `kadragon/agent-toolkit`에서 `prod@kadragon` 플러그인을 설치하므로 해당 저장소에 접근할 수 있어야 합니다. 컨테이너에서는 `CLAUDE_CODE_OAUTH_TOKEN`도 필요합니다. 운영자용 systemd 서비스의 경로(`%h/Dev/thesis-translate`)는 본인 환경에 맞게 바꾸세요. 컨테이너 배포 방법은 [운영 안내서](docs/runbook.md)에 있습니다.

## 라이선스

프로젝트 코드와 문서에는 [MIT 라이선스](LICENSE)가 적용됩니다. 복사하거나 배포할 때 저작권 표시와 허가문을 함께 유지하세요. 외부 도구와 라이브러리의 조건은 [제3자 고지](THIRD_PARTY.md)를 참고하세요.

**논문 원문과 번역문에는 이 MIT 라이선스가 적용되지 않습니다.** 논문을 번역하고 원문이나 번역문을 공유할 권한이 있는지 확인할 책임은 사용자에게 있습니다. 오류를 제보할 때는 [기여 안내](CONTRIBUTING.md)를 따라 주세요.
