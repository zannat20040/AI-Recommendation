from app.services.chunking import chunk_markdown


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


def test_no_content_is_lost() -> None:
    paragraphs = [f"p{i} " + "a" * 300 for i in range(10)]
    chunks = chunk_markdown("\n\n".join(paragraphs), max_chars=1000)

    joined = "\n\n".join(chunks)
    for paragraph in paragraphs:
        assert paragraph in joined
