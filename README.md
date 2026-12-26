# ScholarTranslate

영어 학술 논문 PDF를 한국어로 번역하는 도구입니다. 번역은 외부 API 대신 Claude Code가 직접 수행하고, 이 저장소의 CLI는 그 앞뒤 단계(PDF 추출, 구조 검증, 출력 정리)를 맡습니다.

## 흐름

1. **추출**: `pdftotext`로 PDF를 읽어 문단 단위 원문 파일(`<PDF 이름>_en.txt`)을 만듭니다. 각 페이지 앞에 `p.N` 표시를 넣습니다.
2. **정리·번역**: Claude Code가 입력 파일의 머리말·꼬리말·참고문헌을 정리한 뒤, 문단마다 1:1로 번역해 `<PDF 이름>_ko.txt`에 씁니다. 번역 후 kr-style 스킬로 번역투를 다듬습니다. 절차는 `.claude/skills/translate-paper/SKILL.md`에 있습니다.
3. **검증**: 원문과 번역문의 `p.N` 표시와 페이지별 문단 수가 같은지 확인합니다.
4. **정리**: 비어 있지 않은 모든 줄 앞에 공백 2칸 들여쓰기를 붙입니다.

## 준비

- Python 3.12 이상, [uv](https://docs.astral.sh/uv/)
- poppler(`pdftotext`): `brew install poppler`

```bash
uv sync
cp glossary.json.example glossary.json   # 선택: 용어집
```

용어집 형식은 `[{"term": "...", "translation": "..."}]`입니다.

## 사용법

Claude Code에서 "이 논문 번역해줘"라고 PDF 경로와 함께 요청하면 아래 명령을 순서대로 실행합니다. 직접 실행할 수도 있습니다.

```bash
uv run thesis-translate extract paper.pdf --start-page 174   # → paper_en.txt
uv run thesis-translate verify paper_en.txt paper_ko.txt     # 구조 비교, 미번역 문단 경고
uv run thesis-translate format paper_ko.txt                  # 들여쓰기
uv run thesis-translate polish --commas paper_ko.txt         # 연결어미 뒤 쉼표 삭제(하며, → 하며)
uv run thesis-translate terms-check glossary.json paper_terms.json  # 가려지는 번역어 확인
uv run thesis-translate terms-check --source paper_en.txt  # verify와 같은 용어 파일 확인
```

`--start-page`에는 논문에 인쇄된 첫 페이지 번호를 넣습니다. 표지가 붙은 PDF는 `--first-pdf-page 2`로 건너뜁니다. 이미 있는 `_en.txt`는 `--force` 없이 덮어쓰지 않습니다. 추출할 때 여러 쪽 위아래에 반복되는 머리말·꼬리말과 표 격자 안의 글자는 뺍니다(표 제목과 `Note.`는 남깁니다). `verify`는 구조가 다르면 해당 페이지를 출력하고 종료 코드 1을 반환합니다. 번역문이 비었거나 쪽 번호만 있어도 검증에 실패합니다. `terms-check`는 앞쪽 용어 파일이 채택되는 병합 규칙에 따라, 같은 용어에 다른 번역어가 있어 가려지는 항목을 파일명·항목 번호와 함께 보여 주고 종료 코드 1을 반환합니다. 번역어까지 같은 중복은 알림만 합니다. 파일을 지정하지 않으면 `verify`와 같은 용어 파일을 봅니다. `--source`를 주면 `glossary.json`과 `<PDF 이름>_terms.json`을, 주지 않으면 `glossary.json`만 검사하며 없는 기본 파일은 건너뜁니다. `--source`로 준 원문 파일이 없으면 종료 코드 1입니다. 직접 지정한 파일이 없거나 형식이 틀리면 종료 코드 1입니다. 파일은 수정하지 않습니다.

## 한글 문서로 저장

번역을 검토한 뒤 원본 PDF와 원문·번역 TXT를 지정하면 `paper_ko.hwpx`가 생깁니다. A4 문서에 개요 제목, 서지 상자, 원문 쪽 표시, 원문 참고문헌을 넣습니다. 같은 폴더의 `paper_terms.json`이 있으면 용어가 처음 나올 때 원어를 작은 글씨로 병기합니다.

```bash
uv run thesis-translate hwpx-tables paper.pdf -o paper_tables.json
# paper_tables.json을 paper_tables_ko.json으로 복사해 표 셀과 주를 번역
uv run thesis-translate hwpx paper.pdf paper_en.txt paper_ko.txt --tables paper_tables_ko.json
```

표 번호, 행·열 수, 병합 셀을 뜻하는 `null`은 그대로 둡니다. 번역 JSON에 빠진 표는 경고와 함께 원문 셀을 편집 가능한 한글 표로 넣습니다. 셀 경계를 읽을 수 없는 표는 JSON에 표 번호를 키로 추가하고 `rows`에 셀을 행별로 입력합니다. PDF에서 확인하기 어려운 서지 항목은 빈 값으로 표시합니다. 번역일을 지정하려면 `--translated-on YYYY-MM-DD`를 씁니다. 기존 출력 파일이 있으면 `-o`로 새 경로를 지정합니다.

## 라이선스

MIT
