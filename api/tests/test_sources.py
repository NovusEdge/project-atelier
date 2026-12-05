from app.sources import fulltext_urls, quote_in, read_depth

BODY = "x " * 5000


def test_arxiv_abstract_and_pdf_resolve_to_html_first():
    assert fulltext_urls("https://arxiv.org/abs/2106.09685") == [
        "https://arxiv.org/html/2106.09685",
        "https://arxiv.org/pdf/2106.09685",
    ]
    assert fulltext_urls("https://arxiv.org/pdf/2106.09685v2") == [
        "https://arxiv.org/html/2106.09685v2",
        "https://arxiv.org/pdf/2106.09685v2",
    ]


def test_other_urls_are_fetched_as_given():
    assert fulltext_urls("https://example.com/post") == ["https://example.com/post"]


def test_full_paper_has_method_or_results_and_length():
    text = f"# Abstract\nshort\n## 3 Method\n{BODY}\n## 4. Results\nnumbers\n## Limitations\nsome"
    sections, depth = read_depth(text)
    assert depth == "full"
    assert {"Abstract", "Method", "Results", "Limitations"} <= set(sections)


def test_abstract_page_is_abstract_depth():
    sections, depth = read_depth("Abstract: We show that LoRA works. Comments: 12 pages.")
    assert depth == "abstract"


def test_long_text_without_body_sections_is_abstract_depth():
    assert read_depth(BODY)[1] == "abstract"


def test_quote_matches_after_whitespace_normalisation():
    text = "We find that rank\n  4 suffices   for most tasks."
    assert quote_in("rank 4 suffices for most tasks", text)
    assert not quote_in("rank 8 suffices", text)
    assert not quote_in("", text)


def test_long_paper_with_unusual_headings_is_full_depth():
    assert read_depth("## 3 Rethinking the threshold\n" + "y " * 10000)[1] == "full"
