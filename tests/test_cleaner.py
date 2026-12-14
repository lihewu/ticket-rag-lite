from pathlib import Path

import pytest

from src.cleaner import clean_markdown, read_text


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-8", "gb18030"])
def test_reader(tmp_path, encoding):
    path = tmp_path / "sample.md"
    path.write_bytes("手册\r\n第二行\r结束".encode(encoding))
    assert read_text(path) == "手册\n第二行\n结束"


def test_feishu_fixture():
    source = read_text(Path(__file__).parent / "fixtures" / "feishu.md")
    clean = clean_markdown(source)
    assert clean.startswith("## V6.0.11 iam_imc utf-8 & + *\n\n")
    assert r"`aisiam\` 与 ``a\_b ` c``" in clean
    assert r"echo iam\_imc ****" in clean
    assert "\n\n\n# code" in clean
    assert clean.endswith("还原 a-b\n")


@pytest.mark.parametrize("delimiter", ["````", "~~~"])
def test_fence_length_and_kind(delimiter):
    code = delimiter + "sh\n```\n\\. ****\n\n\n" + delimiter
    assert clean_markdown(code + "\n\\.") == code + "\n."
    assert clean_markdown(code + "\n" + delimiter + "\n\\.").endswith("\\.")


def test_inline_across_lines():
    assert clean_markdown("a\\_b `a\\_b\n****` \\+") == "a_b `a\\_b\n****` +"
    assert clean_markdown("`a\n****\nb`") == "`a\n****\nb`"
