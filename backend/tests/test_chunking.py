from app.services.chunking import chunk_markdown, strip_link_targets


def test_strip_keeps_link_text_drops_target() -> None:
    # the real offender: course-module lists with giant base64 AJAX targets
    markdown = (
        "- [Mandarin 1](https://www.gre.ac.uk/ug/content/ajax/courses-ajax-call/"
        "?sq_content_src=%2BdXJsPWh0dHBzJTNBJTJGJTJGbmVsc29u%3D) (30 credits)\n"
        "- [Forensic Linguistics](https://x.ac.uk/mod/1046) (15 credits)"
    )

    assert strip_link_targets(markdown) == (
        "- Mandarin 1 (30 credits)\n- Forensic Linguistics (15 credits)"
    )


def test_strip_handles_images_autolinks_and_reference_defs() -> None:
    markdown = (
        "![Campus photo](https://x.ac.uk/img/campus.jpg)\n"
        "Visit <https://x.ac.uk/fees> for details.\n"
        "[1]: https://x.ac.uk/ref-target\n"
        "See [our fees page][1] too."
    )

    stripped = strip_link_targets(markdown)

    assert "Campus photo" in stripped
    assert "img/campus.jpg" not in stripped
    assert "Visit https://x.ac.uk/fees for details." in stripped  # autolink text IS the url
    assert "ref-target" not in stripped
    assert "See our fees page" not in stripped  # reference-style *usage* left as-is
    assert "[our fees page][1]" in stripped


def test_strip_handles_parentheses_inside_targets_and_text_around() -> None:
    markdown = "Fees are [here](https://x.ac.uk/fees_(international)) and unchanged (per year)."

    assert strip_link_targets(markdown) == "Fees are here and unchanged (per year)."


def test_strip_leaves_plain_text_untouched() -> None:
    text = "Tuition is 15,000 GBP per year (2026 intake). Costs [may vary]."
    assert strip_link_targets(text) == text


def test_chunk_markdown_strips_link_targets_before_chunking() -> None:
    # 40 list items whose URLs dominate the raw text: stripped, they fit one chunk
    items = "\n".join(
        f"- [Module {i}](https://x.ac.uk/{'z' * 200}/{i}) (15 credits)" for i in range(40)
    )

    chunks = chunk_markdown(items, max_chars=2000)

    assert len(chunks) == 1
    assert "Module 39 (15 credits)" in chunks[0]
    assert "https://" not in chunks[0]


def test_short_text_is_one_chunk() -> None:
    assert chunk_markdown("Tuition is 15,000 GBP per year.") == ["Tuition is 15,000 GBP per year."]


def test_empty_text_yields_no_chunks() -> None:
    assert chunk_markdown("") == []
    assert chunk_markdown("\n\n \n\n") == []


def test_splits_on_paragraph_boundaries() -> None:
    paragraphs = [f"Paragraph {i} " + "x" * 900 for i in range(4)]
    chunks = chunk_markdown("\n\n".join(paragraphs), max_chars=2000)

    assert len(chunks) == 2
    # no paragraph is torn across chunks
    assert chunks[0].count("Paragraph") == 2
    assert chunks[1].count("Paragraph") == 2


def test_oversized_paragraph_is_hard_split() -> None:
    chunks = chunk_markdown("y" * 4500, max_chars=2000)

    assert [len(c) for c in chunks] == [2000, 2000, 500]


def test_every_chunk_respects_the_limit() -> None:
    text = "\n\n".join("z" * n for n in (500, 1800, 3000, 100, 100))
    assert all(len(chunk) <= 2000 for chunk in chunk_markdown(text, max_chars=2000))


def test_short_trailing_fragment_merges_into_previous_chunk() -> None:
    # the real offender: a heading-only "Apply" fragment flushed as its own chunk
    text = "x" * 1998 + "\n\nApply"

    chunks = chunk_markdown(text, max_chars=2000)

    assert len(chunks) == 1
    assert chunks[0].endswith("\n\nApply")


def test_short_leading_fragment_merges_into_next_chunk() -> None:
    text = "Apply\n\n" + "x" * 1998

    chunks = chunk_markdown(text, max_chars=2000)

    assert len(chunks) == 1
    assert chunks[0].startswith("Apply\n\n")


def test_document_below_minimum_is_dropped_entirely() -> None:
    assert chunk_markdown("Apply") == []  # 5 chars, no neighbor to merge into


def test_minimum_length_is_configurable() -> None:
    assert chunk_markdown("Apply", min_chars=3) == ["Apply"]


def test_hard_split_extends_to_the_nearest_sentence_end() -> None:
    # the real bug (chunk_id 1759, ai_recom_dev): a 2000-char hard cut landed
    # mid-sentence ("...as a direct entrant\") with the rest of the thought
    # lost at the boundary. A real period 10 chars past max_chars should now
    # be extended to, not cut before.
    text = "a" * 2000 + "bcdefghij. " + "z" * 500
    chunks = chunk_markdown(text, max_chars=2000)

    assert chunks[0].endswith("bcdefghij.")
    assert chunks[1].startswith("z")


def test_sentence_extension_is_capped() -> None:
    # the nearest period is 300 chars past max_chars -- beyond the default
    # 250-char budget, so this must fall back to the plain hard cut rather
    # than growing the chunk unboundedly looking for one.
    text = "a" * 2000 + "b" * 300 + ". " + "z" * 500

    chunks = chunk_markdown(text, max_chars=2000)

    assert len(chunks[0]) == 2000
    assert chunks[0] == "a" * 2000


def test_max_extension_is_configurable() -> None:
    text = "a" * 2000 + "bcdefghij. " + "z" * 500

    chunks = chunk_markdown(text, max_chars=2000, max_extension=0)

    assert len(chunks[0]) == 2000  # extension disabled -- same as the old hard cut


def test_no_content_is_lost() -> None:
    paragraphs = [f"p{i} " + "a" * 300 for i in range(10)]
    chunks = chunk_markdown("\n\n".join(paragraphs), max_chars=1000)

    joined = "\n\n".join(chunks)
    for paragraph in paragraphs:
        assert paragraph in joined
