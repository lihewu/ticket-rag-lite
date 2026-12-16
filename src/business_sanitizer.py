"""服务台和工单共用的本地业务脱敏规则。"""
import html
import re
import unicodedata

from src.sanitizer import MASK, embedding_text, sanitize, scrub_helpdesk

REGIONS = re.compile(
    r"(?:黑龙江|内蒙古|新疆|西藏|宁夏|广西|北京|天津|上海|重庆|河北|山西|辽宁|吉林|江苏|浙江|安徽|"
    r"福建|江西|山东|河南|湖北|湖南|广东|海南|四川|贵州|云南|陕西|甘肃|青海|台湾|香港|澳门)"
    r"(?:省|市|壮族自治区|维吾尔自治区|回族自治区|自治区|特别行政区)?")
CUSTOMERS = re.compile(
    r"(?:客户(?:名称|名)?|局点|省份|现场名称)\s*(?:是|为|[:=])\s*[^\s,。;、]+"
    r"|[\u4e00-\u9fffA-Za-z0-9]{0,16}(?:有限公司|分公司|集团|省公司|电信|移动|联通|广电|"
    r"铁塔|银行|人寿|保险|能源|电网|烟草|石油|石化|运营商|研究院|分行|营业厅|公司|客户)"
    r"|(?:联系人|负责人|对接人|联系|咨询|请找)\s*[:=]?\s*[\u4e00-\u9fffA-Za-z]{2,12}")
IDENTIFIERS = re.compile(
    r"(?:主?账[户号]|帐号|用户名|登录名|口令|密码|密钥|工号|姓名)\s*(?:是|为|[:=])?\s*"
    r"(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s,。;、]+)"
    r"|(?<![a-z])(?:user(?:name)?|account|login|uid|pass|pwd|secret|token|password)"
    r"""['"]?\s*[:=]\s*(?:"[^"\n]*"|'[^'\n]*'|[^\s,;。]+)"""
    r"|(?:[a-f0-9]{0,4}:){2,7}[a-f0-9]{0,4}|(?<!\d)\d{7,}(?!\d)"
    r"|(?:[a-z0-9-]+\.)+(?:com|cn|net|org|local|internal|corp|io)(?![a-z])"
    r"|(?<![a-z0-9_])(?:root|admin|administrator)(?![a-z0-9_])"
    r"|(?<![a-z0-9_])[a-z0-9_.-]+:[a-z0-9_!@$%#.-]{4,}(?![a-z0-9_])"
    r"|(?:\d+\.){3}\d+|(?:\w+\s+)?(?:老师|同事)(?:\s|$)", re.I)


def normalize(text):
    text = unicodedata.normalize("NFKC", html.unescape(text))
    return scrub_helpdesk(text)


def redact(text, names=()):
    text = normalize(text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</?[a-zA-Z][^>\n]*>", "", text)
    for name in names:
        text = re.sub(re.escape(name), MASK, text, flags=re.I)
    # 先整体处理含 @ 的复合凭据，防止局部遮盖后余下密码片段。
    text = sanitize(text)
    text = re.sub(r"(?i)(?:[a-z][\w+.-]*://)[^\s，。<>\"']+", MASK, text)
    text = re.sub(r"(?i)(?:客户(?:名(?:称)?)?|局点|省份)\s*[:=]?\s*[a-z0-9_-]+", MASK, text)
    text = embedding_text(text)
    for rule in REGIONS, CUSTOMERS, IDENTIFIERS:
        text = rule.sub(MASK, text)
    # 不能让富文本构造 Markdown 图片、标题、代码围栏或 Frontmatter。
    text = re.sub(r"!\[.*?\]\(.*?\)", MASK, text)
    text = re.sub(r"(?m)^\s*(?:#+|\x60{3,}|~{3,}|---+)", "", text)
    return scrub_helpdesk(sanitize(text)).strip()
