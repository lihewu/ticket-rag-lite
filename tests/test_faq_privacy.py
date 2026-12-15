from scripts.import_helpdesk_faqs import redact
from src.retriever import _result
from src.sanitizer import MASK, scrub_helpdesk


def test_control_characters_and_signature():
    assert redact("pass\u2063word=demo_value") == MASK
    assert redact("样例员工李某某回归测试通过", ["样例员工"]) == MASK + "回归测试通过"
    text = MASK + "王某\u202c某协助排查"
    assert scrub_helpdesk(text) == MASK + "协助排查"
    assert scrub_helpdesk("重启后回归测试") == "重启后回归测试"


def test_old_helpdesk_output_is_scrubbed():
    row = dict(id=1, rel_path="inbox://faqs/helpdesk/AISIAM/demo.md",
               doc_type="faq", product="AISIAM", version="all", component="helpdesk",
               location="L1", images_json="[]", title_path="关\u2063键",
               content=MASK + "李某某回归测试完成")
    result = _result(row)
    assert result["content"] == MASK + "回归测试完成"
    assert result["title_path"] == "关键"
    assert _result(dict(row, rel_path="corpus://example.md"))["content"] == row["content"]
