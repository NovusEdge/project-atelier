from app.sources import SECTION_MAX_CHARS, sections

RESULT_PARAGRAPH = "Rank 16 reaches a high score in this paragraph. " * 20
PAPER = (
    "# On rank\n\nA. Author\n\n## Abstract\n\n"
    + "We study rank. " * 40
    + "\n\n## 1. Introduction\n\n"
    + "Rank matters in several ways. " * 30
    + "\n\n## Method\n\n"
    + "We train adapters. " * 60
    + "\n\n## Results\n\n"
    + "\n\n".join(RESULT_PARAGRAPH for _ in range(12))
    + "\n\n## Conclusion\n\nShort.\n"
)


def test_a_paper_is_cut_into_sections_that_hold_every_word():
    parts = sections(PAPER)
    assert parts[0]["heading"] == "Title and abstract"
    assert "We study rank." in parts[0]["text"] and "Rank matters" not in parts[0]["text"]
    assert [p["heading"] for p in parts[1:3]] == ["1. Introduction", "Method"]
    assert parts[1]["text"].startswith("## 1. Introduction")

    results = [p for p in parts if p["heading"].startswith("Results")]
    assert len(results) > 1 and results[0]["heading"] == f"Results, part 1 of {len(results)}"
    assert all(len(p["text"]) <= SECTION_MAX_CHARS for p in results)
    assert all(
        p["text"].endswith("in this paragraph. ") or p["text"].endswith("Short.")
        for p in results[:-1]
    )

    assert parts[-1]["text"].rstrip().endswith("Short.")
    assert sum("Conclusion" in p["heading"] for p in parts) == 1
    assert "".join(p["text"] for p in parts).split() == PAPER.split()


def test_a_text_that_is_only_an_abstract_is_one_section():
    page = "# On rank\n\n## Abstract\n\nWe study rank.\n\n## Submission history\n\nv1, 2024.\n"
    assert sections(page) == [{"heading": "Title and abstract", "text": page}]
    assert sections("") == [{"heading": "Title and abstract", "text": ""}]


def test_a_long_text_with_no_headings_is_cut_by_size_and_one_long_paragraph_by_force():
    parts = sections("word " * 5000)
    assert len(parts) == 4 and all(len(p["text"]) <= SECTION_MAX_CHARS for p in parts)
    assert parts[0]["heading"] == "Title and abstract, part 1 of 4"


def test_a_hash_line_in_fenced_code_is_not_a_heading():
    for fence in ("```", "~~~"):
        code = f"{fence}bash\n# Install the adapter\npip install peft\n{fence}\n\n"
        parts = sections(PAPER.replace("## Results", code + "## Results"))
        assert all("Install the adapter" not in p["heading"] for p in parts)
        assert any("# Install the adapter" in p["text"] for p in parts if "Method" in p["heading"])


def test_a_long_paragraph_is_cut_at_whitespace_not_inside_a_word():
    parts = sections("alpha beta " * 1500)
    assert len(parts) > 1 and all(len(p["text"]) <= SECTION_MAX_CHARS for p in parts)
    assert all(p["text"].split()[-1] in ("alpha", "beta") for p in parts)
    assert " ".join(w for p in parts for w in p["text"].split()) == ("alpha beta " * 1500).strip()
