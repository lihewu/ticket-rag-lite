import pytest

from src.parsers.md_parser import parse_markdown


def test_code_retains_comments_and_compact_siblings():
    source = ("# Root\n## A\nfirst\n~~~sh\n# comment\nx\\_y\n~~~\n"
              "## B\nsecond\n# Other\n## C\nthird\n")
    doc = parse_markdown(source)
    assert doc.stats == {"headings": 5, "fences": 1}
    a, b = doc.chunks
    assert a.title_path == "Root > A / B" and b.title_path == "Other > C"
    assert "~~~sh\n# comment\nx\\_y\n~~~" in a.content
    assert "Root" not in a.content and "third" not in a.content


def test_large_fence_repeats_context_and_overlaps_whole_lines():
    rows = [f"line-{i:04d} run" for i in range(240)]
    source = "# demo\n~~~sh\nrun_check\n" + "\n".join(rows) + "\n~~~"
    chunks = parse_markdown(source).chunks
    assert len(chunks) > 2
    parts = []
    for chunk in chunks:
        assert len(chunk.content) <= 1200
        assert chunk.content.startswith("~~~sh\nrun_check\n") and chunk.content.endswith("\n~~~")
        parts.append(chunk.content.splitlines()[2:-1])
    assert set().union(*map(set, parts)) == set(rows)
    for left, right in zip(parts, parts[1:]):
        assert left[-1] in right and 4 <= len(set(left) & set(right)) <= 8


def test_single_oversized_line_and_private_key():
    source = "~~~\n" + "x" * 3500 + "\n~~~\n-----BEGIN PRIVATE KEY-----\n" + "raw" * 900
    chunks = parse_markdown(source).chunks
    assert len(chunks) >= 3
    assert all(len(c.content) <= 1200 and "raw" not in c.content for c in chunks)


def test_frontmatter_and_image_paths():
    source = "---\nproduct: AISIAM\n---\n# T\n![](pics/image%201.png)\n![](https://host/x)"
    doc = parse_markdown(source, "corpus://a/m.md")
    assert doc.metadata["product"] == "AISIAM"
    assert doc.chunks[0].images == ("corpus://a/pics/image 1.png",)
    assert doc.chunks[0].location == "L5-L6"
    with pytest.raises(ValueError):
        parse_markdown("---\nproduct: AISIAM\n")


def test_overlap_never_slices_a_line_that_fits():
    rows = [f"{i:03d}" + "z" * 315 for i in range(15)]
    chunks = parse_markdown("~~~shell\nrun_check\n" + "\n".join(rows) + "\n~~~").chunks
    pieces = [line for c in chunks for line in c.content.splitlines()[2:-1]]
    assert pieces == rows
