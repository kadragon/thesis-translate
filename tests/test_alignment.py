"""Tests for source/translation block alignment checks."""

import pytest

from src.core.alignment import (
    find_figure_ref_mismatches,
    find_length_outliers,
    find_misalignments,
    find_number_mismatches,
    find_percent_unit_mismatches,
    find_term_shadows,
    find_term_violations,
    find_untranslated,
    interleave,
    load_terms,
    read_blocks,
)


def test_read_blocks_returns_stripped_non_empty_lines(tmp_path):
    path = tmp_path / "f.txt"
    path.write_text("  p.1\n\n  Body one.\n\n\n  Body two.\n\n", encoding="utf-8")

    assert read_blocks(str(path)) == ["p.1", "Body one.", "Body two."]


def test_find_misalignments_accepts_matching_structure():
    source = ["Title", "p.1", "A.", "B.", "p.2", "C."]
    translation = ["제목", "p.1", "가.", "나.", "p.2", "다."]

    assert find_misalignments(source, translation) == []


def test_find_misalignments_reports_page_with_missing_paragraph():
    source = ["p.1", "A.", "B.", "p.2", "C."]
    translation = ["p.1", "가.", "p.2", "다."]

    assert find_misalignments(source, translation) == [
        "p.1: source has 2 paragraphs, translation has 1"
    ]


def test_find_misalignments_reports_paragraphs_before_first_marker():
    source = ["Title", "p.1", "A."]
    translation = ["p.1", "가."]

    assert find_misalignments(source, translation) == [
        "(before first page marker): source has 1 paragraphs, translation has 0"
    ]


def test_find_misalignments_reports_marker_sequence_mismatch():
    source = ["p.1", "A.", "p.2", "B."]
    translation = ["p.1", "가.", "p.3", "나."]

    assert find_misalignments(source, translation) == [
        "page markers differ: source [p.1, p.2], translation [p.1, p.3]"
    ]


def test_find_untranslated_lists_blocks_without_hangul():
    translation = ["p.1", "가.", "Alicia M. Pike Lacy, PhD", "p.2", "Not translated."]

    assert find_untranslated(translation) == [
        "p.1 #2: Alicia M. Pike Lacy, PhD",
        "p.2 #1: Not translated.",
    ]


def test_find_length_outliers_flags_suspiciously_short_translation():
    long_source = "Word " * 60
    translation_ok = "가" * 150
    translation_short = "가" * 20
    source = ["p.1", long_source, long_source]
    translation = ["p.1", translation_ok, translation_short]

    assert find_length_outliers(source, translation) == [
        f"p.1 #2: ratio 0.07: {long_source[:60]}"
    ]


def test_find_length_outliers_ignores_short_source_paragraphs():
    source = ["p.1", "Figure 1: A caption."]
    translation = ["p.1", "그림 1"]

    assert find_length_outliers(source, translation) == []


def test_find_number_mismatches_accepts_preserved_numbers_and_citations():
    source = ["p.1", "Accuracy rose 12.5% in 2020 [3] (Smith, 2019)."]
    translation = ["p.1", "2020년 정확도가 12.5% 올랐다[3](Smith, 2019)."]

    assert find_number_mismatches(source, translation) == []


def test_find_number_mismatches_reports_missing_and_extra_numbers():
    source = ["p.1", "Fine.", "We used 1,024 samples and 3 seeds [7]."]
    translation = ["p.1", "좋다.", "1,000개 표본과 시드 3개를 썼다[7]."]

    assert find_number_mismatches(source, translation) == [
        "p.1 #2: missing [1,024], extra [1,000]: We used 1,024 samples and 3 seeds [7]."
    ]


def test_missing_second_occurrence_of_a_number_is_reported():
    source = ["p.3", "12 trials, 12 controls."]
    translation = ["p.3", "실험 12건과 대조군."]

    assert find_number_mismatches(source, translation) == [
        "p.3 #1: missing [12], extra []: 12 trials, 12 controls."
    ]


def test_find_number_mismatches_ignores_spelled_out_numbers_written_as_digits():
    source = ["p.1", "Twenty tasks with ten classes each."]
    translation = ["p.1", "클래스 10개로 된 과제 20개."]

    assert find_number_mismatches(source, translation) == []


@pytest.mark.parametrize(
    ("source_text", "translation_text", "expected"),
    [
        ("Rose 5 percentage points.", "5퍼센트p 올랐다.", []),
        ("Rose 5 percent.", "5퍼센트p 올랐다.", ["5 percent → 5퍼센트p"]),
        (
            "Rose 5 percentage points.",
            "5퍼센트 올랐다.",
            ["5 percentage points → 5퍼센트"],
        ),
        ("Rose 1 percentage point.", "1퍼센트포인트 올랐다.", []),
        ("Rose 5 percentage points.", "5%포인트 올랐다.", []),
        ("Rose 5%.", "5% 포인트 올랐다.", ["5% → 5% 포인트"]),
        ("Rose 5 percent.", "5 퍼센트 올랐다.", []),
        ("Rose 5 percent.", "5% 올랐다.", []),
        ("Rose 5%.", "5퍼센트포인트 올랐다.", ["5% → 5퍼센트포인트"]),
        ("Rose 5 percent.", "6%p 올랐다.", []),
        ("Rose 5 percentage points.", "5만큼 올랐다.", []),
        ("5 percent and 5 percentage points.", "5%", []),
        ("5 percent.", "5% and 5%p", []),
        ("5 percent and 5 percentage points.", "5%p 및 5%.", []),
        (
            "5 percent and 5 percentage points.",
            "5% 및 5%.",
            ["5 percentage points → 5%"],
        ),
        (
            "Rose 2.5 PERCENTAGE POINTS.",
            "2.5 % 올랐다.",
            ["2.5 PERCENTAGE POINTS → 2.5 %"],
        ),
    ],
)
def test_find_percent_unit_mismatches(source_text, translation_text, expected):
    source = ["p.1", "Title", "p.7", "Results", source_text]
    translation = ["p.1", "제목", "p.7", "결과", translation_text]

    assert find_percent_unit_mismatches(source, translation) == [
        f"p.7 #2: {change}" for change in expected
    ]


@pytest.mark.parametrize(
    ("source", "translation", "missing"),
    [
        ("Table 3\u20131 shows results.", "표 3-1은 결과를 제시한다.", ""),
        ("Table 3-1.", "표 3\u20131.", ""),
        ("Table 3\u20111.", "표 3-1.", ""),
        ("Fig. 1-3 show results.", "그림 1~3은 결과를 제시한다.", ""),
        ("Fig. 1\u20133.", "그림 1-3.", ""),
        ("Table I-1 and Table III.2.", "표 I-1과 표 III.2.", ""),
        ("Table III.2.", "표 III.3.", "표 III.2"),
        ("Table 1 \u2014 2024 results", "표 1. 2024년 결과", ""),
        ("Fig. 1\u20133 show", "그림 1 ~ 3은", ""),
        ("Fig. 1\u20133 show", "그림 1, 2, 3은", ""),
        ("Fig. 1 \u2013 3 show", "그림 1~3은", ""),
        ("Figure 1 to 3 show", "그림 1~3은", ""),
        ("Table 1, 2 and 3 show", "표 1~3은", ""),
        ("Fig. 1 \u2013 3 show", "그림 1-3은", ""),
        ("Table 3.1a shows results.", "표 4.1a는 결과를 보여 준다.", "표 3.1a"),
        ("Table 3.1a.", "표 3.1은", "표 3.1a"),
        ("Table 3.1a.", "표 3.1a는", ""),
        ("Table 3.1a.", "표 3.1ab는", "표 3.1a"),
        ("Table 3.1.", "표 3.1a는", "표 3.1"),
        ("Fig. 1\u20133 show", "그림 1부터 3까지", ""),
        ("Fig. 1\u20133 show", "그림 1, 그림 2, 그림 3은", ""),
        ("Table I-1a.", "표 II-1a.", "표 I-1a"),
        ("Table I-1a.", "표 I-1a를", ""),
        ("Table 3.1shows results.", "결과.", ""),
        ("Figure 1 to 3 show", "그림 1-3은", ""),
        ("Table 1, 2 and 3 show", "표 1-3은", ""),
        ("Table 1 and 2 show", "표 1-2는", ""),
        ("Table 1 & 2 show", "표 1\u20132는", ""),
        ("Table 1, 2, and 3 show", "표 1-3은", ""),
        ("Table 3.1 and 3.2", "표 3.1\u20133.2", ""),
        ("Table 3.9 and 3.10", "표 3.9-3.10", ""),
        ("Figure 1.2, 1.3, and 1.4", "그림 1.2-1.4", ""),
        ("Figure 1 and 2(a) show", "그림 1-2(a)는", ""),
        ("Fig. 1, 2 and 3(b)", "그림 1-3(b)", ""),
        ("Table 2a and 2b", "표 2a-2b", ""),
        ("Table 3.1(a) and 3.1(b)", "표 3.1A-3.1B", ""),
        ("Table 3.1 and 3.2", "표 3.1-3.3", "표 3.1"),
        ("Table 3.1 and 3.2", "표 3.1-3-2", "표 3.1"),
        ("Table 3.1 and 4.2", "표 3.1-4.2", "표 3.1"),
        ("Figure 1.2, 1.4 and 1.5", "그림 1.2-1.5", "그림 1.2"),
        ("Table 2a and 2b", "표 2a-2c", "표 2a"),
        ("Table 2a and 2c", "표 2a-2c", "표 2a"),
        ("Table 2a or 2b", "표 2a-2b", "표 2a"),
        ("In Table 1, 20 students", "표 1-3에서 20명", "표 1"),
        ("Table 2 and 5 were", "표 2-5는", "표 2"),
        ("Table 2 or 3", "표 2-3", "표 2"),
        ("Table 1 and 2", "표 1-4", "표 1"),
        ("Table 2a shows", "표 2A는", ""),
        ("Table 2(a) shows", "표 2a는", ""),
        ("Table 3\u20131", "표 3~표 2", "표 3-1"),
        ("Table 1, " + "2" * 4400, "표 1", ""),
        ("Table 3.1a shows", "표 3.1(a)는", ""),
        ("Table I-1a shows", "표 I-1(b)는", "표 I-1a"),
        ("Table 1\u20133 show", "표 1에서 표 3까지", ""),
        ("Table 1\u20133 show", "표 1~표 3은", ""),
        ("Fig. 1\u20133", "그림 1·2·3은", ""),
        ("Fig. 1\u20133", "그림 1 내지 3", ""),
        ("Fig. 3.1\u20133.3", "그림 3.1에서 3.3까지", ""),
        ("Fig. 1\u20133", "<그림 1>부터 <그림 3>까지", ""),
        ("Fig. 1\u20133", "[그림 1], [그림 3]", ""),
        ("Fig. 1\u20133", "<그림 1>~<그림 3>", ""),
        ("Fig. 1\u20133", "\u3008그림 1\u3009~\u3008그림 3\u3009", ""),
        ("Table 1\u20133", "[표 1]-[표 3]", ""),
        ("Table 1\u20133", "\u3008표 1\u3009부터 \u3008표 3\u3009", ""),
        ("Table 3\u20131", "[표 3]-[표 2]", "표 3-1"),
        ("Fig. 1\u20133", "그림 1\u223c3은", ""),
        ("Fig. 1\u20133", "그림 1\uff5e3은", ""),
        ("Fig. 1\u20133", "그림 1\u301c3은", ""),
        ("Table 1 and Figure 2.", "표 1-2와 그림 2.", "표 1"),
        ("Table 1.", "표 1-3은", "표 1"),
        ("Table 1.", "표 1\u20133은", "표 1"),
        ("Table 3\u20131 and Figure 3-2.", "표 3-1과 그림 3\u20132.", ""),
        ("Table 3.1.", "표 3-1.", "표 3.1"),
        ("Table 3-1.", "표 3-10.", "표 3-1"),
        ("Figure 3.", "그림 3.1.", "그림 3"),
        ("See Figures 1-3 and Figure 1.", "도해 1~3 및 도해 1.", "그림 1"),
        ("Fig. 3.1.", "그림 3.1.2.", "그림 3.1"),
        ("Figure 3-1.", "그림 3.", "그림 3-1"),
        ("See table 3.1.2 and FIG. 3-2.", "그림 3-2와 표 3.1.2 참조.", ""),
        ("Figures 1-3 and Tables 4\u20136.", "그림 1~3 및 표 4-6.", ""),
    ],
)
def test_compound_reference_numbers(source, translation, missing):
    expected = [f"p.1 #1: {missing} 없음: {source}"] if missing else []
    assert find_figure_ref_mismatches(["p.1", source], ["p.1", translation]) == expected


@pytest.mark.parametrize(
    ("source", "translation", "missing"),
    [
        ("Figure III. Learning curves.", "그림 IV. 학습 곡선.", "그림 III"),
        ("See Fig. II.", "결과를 참조하라.", "그림 II"),
        ("Fig. I.", "그림 II.", "그림 I"),
        ("Figure I shows results.", "그림 I은 결과를 보여 준다.", ""),
        ("See FIG. IV and figure II.", "그림 IV와 그림 II를 보라.", ""),
        ("A figure I drew.", "내가 그린 그림.", ""),
        ("See figures I and II.", "그림을 참조하라.", "그림 I"),
        ("See figures I and II.", "그림 I과 II를 참조하라.", ""),
        ("as figures I to III show", "그림을 참조하라.", "그림 I"),
        ("as figures I to III show", "그림 I-III에서 보듯", ""),
        ("The figures I and my team drew.", "우리 팀과 내가 그린 그림들.", ""),
        ("The figures I drew.", "내가 그린 그림들.", ""),
        ("A figure I've drawn.", "내가 그린 그림.", ""),
        ("The figures I\u2019ve drawn.", "내가 그린 그림들.", ""),
        ("See the figure. I think so.", "그림을 보라. 그렇다.", ""),
        ("See the figures. I agree.", "그림들을 보라. 동의한다.", ""),
        ("See Fig.I.", "결과를 참조하라.", "그림 I"),
        ("See Figure.2.", "결과를 참조하라.", "그림 2"),
        ("The figure illustrates this.", "그림은 이를 보여 준다.", ""),
        ("Figure Index", "그림 색인", ""),
        ("See Fig.2a.", "결과를 참조하라.", "그림 2"),
    ],
)
def test_roman_figure_references(source, translation, missing):
    expected = [f"p.1 #1: {missing} 없음: {source}"] if missing else []
    assert find_figure_ref_mismatches(["p.1", source], ["p.1", translation]) == expected


def test_swapped_en_dash_references():
    source = "Table 3\u20131 and Figure 3\u20132."
    assert find_figure_ref_mismatches(
        ["p.1", source], ["p.1", "표 3-2와 그림 3-1."]
    ) == [
        f"p.1 #1: 그림 3-2 없음: {source}",
        f"p.1 #1: 표 3-1 없음: {source}",
    ]


def test_find_figure_ref_mismatches_handles_roman_and_uppercase_refs():
    source = ["p.1", "TABLE III: Results (see FIG. 4).", "As Table IV shows."]
    translation = ["p.1", "표 III: 결과(그림 4 참조).", "Table IV에서 보듯이."]

    assert find_figure_ref_mismatches(source, translation) == [
        "p.1 #2: 표 IV 없음: As Table IV shows."
    ]


def test_find_figure_ref_mismatches_does_not_match_longer_roman_numeral():
    source = ["p.1", "Table I lists them."]
    translation = ["p.1", "표 II에 정리하였다."]

    assert find_figure_ref_mismatches(source, translation) == [
        "p.1 #1: 표 I 없음: Table I lists them."
    ]


def test_find_figure_ref_mismatches_requires_korean_figure_and_table_refs():
    source = ["p.1", "See Fig. 2 and Table 1.", "Figure 3 shows it."]
    translation = ["p.1", "그림 2와 표 1을 보라.", "Figure 3은 이를 보여 준다."]

    assert find_figure_ref_mismatches(source, translation) == [
        "p.1 #2: 그림 3 없음: Figure 3 shows it."
    ]


def test_find_term_violations_reports_missing_korean_term():
    terms = [{"term": "unlearning", "translation": "언러닝"}]
    source = ["p.1", "Machine unlearning works.", "Unlearning methods vary.", "Other."]
    translation = ["p.1", "머신 언러닝은 작동한다.", "망각 기법은 다양하다.", "기타."]

    assert find_term_violations(source, translation, terms) == [
        "p.1 #2: unlearning → 언러닝 없음: Unlearning methods vary."
    ]


@pytest.mark.parametrize(
    "prose",
    [
        "adult learners surveyed in 2022",
        "adult learners surveyed in March 2022",
        "adult learners surveyed in Korea, 2022",
        "In 2022 adult learners rose",
        "In 2022, adult learners rose",
        "In March 2022, adult learners rose",
        "Adult learners surveyed in South Korea, 2022",
        "Adult learners surveyed on March 5, 2022",
        "adult learners, 2000 people",
    ],
)
def test_find_term_violations_keeps_survey_year_prose(prose):
    terms = [{"term": "adult learners", "translation": "성인 학습자"}]
    source = ["p.1", f"Participants ({prose}) responded."]
    translation = ["p.1", "참가자(2022년 조사)가 응답했다."]

    assert find_term_violations(source, translation, terms) == [
        f"p.1 #1: adult learners → 성인 학습자 없음: {source[1][:60]}"
    ]


@pytest.mark.parametrize(
    "citation",
    [
        "Council for Adult Learners, 2022",
        "Council for Adult Learners 2022",
        "Center for Adult Learners in Education, 2022",
        "van der Berg & Adult Learners Council, 2022",
        "see, e.g., Adult Learners Council, 2022",
        "as cited in Adult Learners Council, 2022",
        "Adult Learners Council, 2022\u20132023",
        "“Adult learners,” 2022",
        "Adult Learners Institute, ca. 2005",
        "Adult Learners Council et al 2022",
    ],
)
def test_find_term_violations_skips_author_year_variants(citation):
    terms = [{"term": "adult learners", "translation": "성인 학습자"}]
    source = ["p.1", f"See the report ({citation})."]
    assert not find_term_violations(source, ["p.1", "보고서 참조."], terms)


def test_find_term_violations_ignores_terms_inside_parenthetical_citations():
    terms = [{"term": "lifelong learning", "translation": "평생학습"}]
    source = [
        "p.1",
        "Adults return (UNESCO Institute for Lifelong Learning [UIL], 2022b).",
        "Lifelong learning matters (UIL, 2022).",
    ]
    translation = ["p.1", "성인은 돌아온다(UIL, 2022b).", "중요하다(UIL, 2022)."]

    assert find_term_violations(source, translation, terms) == [
        "p.1 #2: lifelong learning → 평생학습 없음: "
        "Lifelong learning matters (UIL, 2022)."
    ]


@pytest.mark.parametrize(
    ("term", "text"),
    [
        ("-based", "school-based study"),
        ("pre-", "pre-service"),
        ("model ", "a model used"),
    ],
)
def test_find_term_violations_keeps_affixes_and_padded_terms(term, text):
    terms = [{"term": term, "translation": "지정어"}]

    assert find_term_violations(["p.1", text], ["p.1", "누락"], terms)


def test_find_term_violations_matches_punctuation_at_term_edges():
    terms = [
        {"term": "C++", "translation": "시플러스플러스"},
        {"term": ".NET", "translation": "닷넷"},
    ]
    source = ["p.1", "Use C++ and .NET.", "Try C++17 and ASP.NET."]

    assert find_term_violations(source, ["p.1", "사용한다.", "시도한다."], terms) == [
        "p.1 #1: C++ → 시플러스플러스 없음: Use C++ and .NET.",
        "p.1 #1: .NET → 닷넷 없음: Use C++ and .NET.",
    ]


def test_find_term_violations_matches_plural_but_not_substrings():
    terms = [{"term": "model", "translation": "모델"}]
    source = ["p.1", "Two models.", "A modeling tool."]
    translation = ["p.1", "두 가지.", "도구."]

    assert find_term_violations(source, translation, terms) == [
        "p.1 #1: model → 모델 없음: Two models."
    ]


def test_load_terms_merges_existing_files_and_skips_missing(tmp_path):
    first = tmp_path / "glossary.json"
    first.write_text('[{"term": "a", "translation": "가"}]', encoding="utf-8")
    second = tmp_path / "paper_terms.json"
    second.write_text('[{"term": "b", "translation": "나"}]', encoding="utf-8")

    assert load_terms([first, tmp_path / "missing.json", second]) == [
        {"term": "a", "translation": "가"},
        {"term": "b", "translation": "나"},
    ]


def test_load_terms_keeps_first_entry_for_repeated_term(tmp_path):
    glossary = tmp_path / "glossary.json"
    glossary.write_text('[{"term": "unlearning", "translation": "언러닝"}]', "utf-8")
    paper = tmp_path / "paper_terms.json"
    paper.write_text(
        '[{"term": "Unlearning", "translation": "탈학습"},'
        ' {"term": "habit", "translation": "습관"}]',
        "utf-8",
    )

    assert load_terms([glossary, paper]) == [
        {"term": "unlearning", "translation": "언러닝"},
        {"term": "habit", "translation": "습관"},
    ]


def _shadow_files(tmp_path):
    glossary = tmp_path / "glossary.json"
    glossary.write_text(
        '[{"term": "unlearning", "translation": "언러닝"},'
        ' {"term": "habit", "translation": "습관"}]',
        "utf-8",
    )
    paper = tmp_path / "paper_terms.json"
    paper.write_text(
        '[{"term": "Unlearning", "translation": "탈학습"},'
        ' {"term": "habit", "translation": "습관"},'
        ' {"term": "routine", "translation": "일과"}]',
        "utf-8",
    )
    return glossary, paper


def test_find_term_shadows_classifies_conflict_duplicate_and_case_variant(tmp_path):
    glossary, paper = _shadow_files(tmp_path)

    assert find_term_shadows([glossary, tmp_path / "missing.json", paper]) == [
        {
            "kind": "conflict",
            "kept": {
                "file": str(glossary),
                "index": 1,
                "term": "unlearning",
                "translation": "언러닝",
            },
            "shadowed": {
                "file": str(paper),
                "index": 1,
                "term": "Unlearning",
                "translation": "탈학습",
            },
        },
        {
            "kind": "duplicate",
            "kept": {
                "file": str(glossary),
                "index": 2,
                "term": "habit",
                "translation": "습관",
            },
            "shadowed": {
                "file": str(paper),
                "index": 2,
                "term": "habit",
                "translation": "습관",
            },
        },
    ]


def test_find_term_shadows_kept_matches_load_terms(tmp_path):
    files = list(_shadow_files(tmp_path))
    merged = {e["term"].casefold(): e["translation"] for e in load_terms(files)}

    for shadow in find_term_shadows(files):
        kept = shadow["kept"]
        assert merged[str(kept["term"]).casefold()] == kept["translation"]


def test_find_term_shadows_rejects_malformed_entries(tmp_path):
    bad = tmp_path / "terms.json"
    bad.write_text('[{"term": "a"}]', encoding="utf-8")

    with pytest.raises(ValueError, match=r"terms\.json"):
        find_term_shadows([bad])


@pytest.mark.parametrize(
    "entry",
    ['{"term": "", "translation": "번역어"}', '{"term": "model", "translation": "  "}'],
)
def test_load_terms_rejects_blank_fields(tmp_path, entry):
    glossary = tmp_path / "terms.json"
    glossary.write_text(f"[{entry}]", encoding="utf-8")

    with pytest.raises(ValueError, match=r"terms\.json"):
        load_terms([glossary])


def test_load_terms_rejects_malformed_entries(tmp_path):
    bad = tmp_path / "terms.json"
    bad.write_text('[{"term": "a"}]', encoding="utf-8")

    with pytest.raises(ValueError, match=r"terms\.json"):
        load_terms([bad])


def test_interleave_pairs_source_and_translation_under_page_markers():
    source = ["Title", "p.1", "A.", "B."]
    translation = ["제목", "p.1", "가.", "나."]

    assert interleave(source, translation) == [
        ["Title", "제목"],
        ["p.1"],
        ["A.", "가."],
        ["B.", "나."],
    ]


def test_find_number_mismatches_accepts_spaced_citation_list():
    source = ["p.1", "Prior work [1,2] and [3,10,25] agrees."]
    translation = ["p.1", "선행 연구[1, 2]와 [3, 10, 25]는 일치한다."]

    assert find_number_mismatches(source, translation) == []


def test_find_term_violations_matches_uppercase_acronym_case_sensitively():
    terms = [{"term": "IT", "translation": "정보기술"}]
    source = ["p.1", "It works and its cost is low.", "IT budgets grew."]
    translation = ["p.1", "작동하며 비용이 낮다.", "예산이 늘었다."]

    assert find_term_violations(source, translation, terms) == [
        "p.1 #2: IT → 정보기술 없음: IT budgets grew."
    ]


def test_find_figure_ref_mismatches_matches_lowercase_refs():
    source = ["p.1", "As figure 2 and table 3 show.", "See fig. 4 and table IV."]
    translation = ["p.1", "그림 2와 표 3에서 보듯이.", "fig. 4와 표 IV를 보라."]

    assert find_figure_ref_mismatches(source, translation) == [
        "p.1 #2: 그림 4 없음: See fig. 4 and table IV."
    ]


def test_find_figure_ref_mismatches_ignores_lowercase_word_after_table():
    source = ["p.1", "The table civil engineers use."]
    translation = ["p.1", "토목 기술자가 쓰는 표."]

    assert find_figure_ref_mismatches(source, translation) == []


def test_padded_glossary_entry_has_one_translation_across_files(tmp_path):
    glossary = tmp_path / "glossary.json"
    glossary.write_text('[{"term":" model ","translation":" 모형 "}]', encoding="utf-8")
    paper = tmp_path / "paper_terms.json"
    paper.write_text('[{"term":"Model","translation":"모델"}]', encoding="utf-8")

    terms = load_terms([glossary, paper])
    assert find_term_violations(["p.1", "Model."], ["p.1", "모형."], terms) == []
    assert terms == [{"term": "model", "translation": "모형"}]
    assert [s["kind"] for s in find_term_shadows([glossary, paper])] == ["conflict"]
