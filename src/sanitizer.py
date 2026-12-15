"""入库及查询共用的脱敏边界。日志与复核记录均不保存原文或参数值。"""
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import re
import unicodedata

from src.cleaner import read_text
from src.config import LOG_DIR, settings

MASK = "[REDACTED]"
_PRIVATE = re.compile(
    r"-----BEGIN (?:[\w-]+ )*PRIVATE KEY-----.*?"
    r"(?:-----END (?:[\w-]+ )*PRIVATE KEY-----|\Z)", re.I | re.S
)
_URL = re.compile(r"(?<![a-z0-9+.-])(?P<prefix>[a-z][a-z0-9+.-]*://)[^/\s?#]+@", re.I)
# 不跨行吞掉下一条命令。引号内允许空格、转义符及分隔符。
_QUOTED = r'''"(?:\\[^\r\n]|[^"\\\r\n])*(?:"|$)|'[^'\r\n]*(?:'|$)'''
_VALUE = rf'''(?:{_QUOTED}|\[REDACTED\]|[^\s,;&|"'<>}}]+)'''
_KEY = (r"(?:password|passwd|(?<=_)pass|pwd|secret(?:[_-]?key)?|api(?:\\?[_-])?key|token|"
        r"access[_-]?key(?:[_-]?(?:id|secret))?)")
_FIELD = re.compile(
    r"""(?P<prefix>(?<![a-z0-9_-])["']?"""
    r"(?:[a-z0-9_.-]*[_.-]|[a-z0-9]+(?=(?-i:Password|Token|Secret|ApiKey)))?"
    rf"""{_KEY}["']?[ \t]*[:=][ \t]*"""
    rf"""(?:Bearer[ \t]+)?)"""
    rf"(?P<value>{_VALUE})", re.I | re.M
)
_CONTINUATION = r"(?:\\\r?\n[ \t]*)*"
_ARGUMENT = rf"""(?:{_QUOTED}|\[REDACTED\]|[^\s;|&<>]+)"""
# 仅匹配赋值。Bash 参数展开中的 :-、:= 等操作符不是账号与密码的分隔符。
_USER_ASSIGNMENT = re.compile(
    r"(?P<prefix>(?<![\w-])[a-z_][a-z0-9_]*_user[ \t]*=[ \t]*)"
    rf"(?P<value>{_ARGUMENT})", re.I | re.M
)
_DEFAULT_OPERATOR = re.compile(r"(\$\{[a-zA-Z_]\w*):[-+=?]")
_LONG = re.compile(
    rf"(?P<prefix>--(?:{_KEY}|user)(?:[ \t]*=[ \t]*|[ \t]+))"
    rf"(?P<continuation>{_CONTINUATION})(?P<value>{_ARGUMENT})", re.I | re.M
)
_AUTH = re.compile(r"(?P<prefix>\b(?:Bearer|Basic)[ \t]+)[\w.+/=-]+", re.I)
_DATABASE = re.compile(
    r"(?P<prefix>(?:\b(?:requirepass|masterauth|auth_pass|identified[ \t]+(?:with[ \t]+\w+[ \t]+)?by)"
    r"|(?:^|[ \t])--auth)[ \t]+)"
    rf"(?:{_QUOTED}|\[REDACTED\]|[^\s;]+)", re.I | re.M
)
_REDIS = re.compile(
    r"(?P<prefix>\bredis-cli(?:[^\r\n;|]|\\\r?\n)*?[ \t]-a[ \t]+)"
    rf"{_ARGUMENT}", re.I | re.M
)
_CN_CREDENTIAL = re.compile(
    r"(?P<prefix>(?:口令|密码|密钥|账号密码|帐号密码)[ \t]*(?:为|是|[:：=])[ \t]*)"
    rf"(?:{_QUOTED}|\[REDACTED\]|[^\s，。；、,;]+)", re.M
)
# 说明文、脚本等处有未加字段名的重复凭据。
_COMPOUND = re.compile(r"(?P<prefix>)[a-zA-Z0-9_!#%-]+(?:@[a-zA-Z0-9_!#%-]+){2,}")
_OPTION = re.compile(r"(?<!\S)-[pu](?=\s|$)")
_SHORT = re.compile(
    r"(?<!\S)(?P<flag>-[pu])(?![ \t]+-[up])(?P<gap>[ \t]*(?:=[ \t]*)?)"
    rf"(?P<continuation>{_CONTINUATION})(?P<value>{_ARGUMENT})",
    re.M,
)
# 白名单仅用于明确的非凭证语义；未知命令保守处理。
_SAFE = {
    "-p": {"mkdir", "cp", "ps", "read", "netstat", "ss", "tar", "install"},
    "-u": {"set", "sort", "date", "id", "uniq", "journalctl"},
}
_PORT = {"ssh", "sftp", "redis-cli", "psql", "docker", "podman", "nc"}
_AUTH_COMMANDS = {
    "curl", "mysql", "mysqldump", "mysqladmin", "mariadb", "wget", "docker login", "podman login",
}
_KNOWN = _PORT | _SAFE["-p"] | _SAFE["-u"] | _AUTH_COMMANDS
_COMMAND = re.compile(
    r"(?<![\w.-])(" + "|".join(re.escape(s) for s in sorted(_KNOWN, key=len, reverse=True))
    + r")(?:\.exe)?(?=\s|$)", re.I
)


@dataclass(frozen=True)
class Review:
    line: int
    flag: str
    command: str
    category: str


def _classify(context: str, flag: str) -> tuple[str, str]:
    # 只看最近一条命令，避免把上一条命令的端口规则用于下一条密码。
    command_line = re.split(r"[;|&()\n]", context.replace("\\\n", " "))[-1]
    # ssh / docker exec 可嵌套数据库客户端，认证命令优先于外层端口选项。
    commands = [m[1].lower() for m in _COMMAND.finditer(command_line)]
    command = next((c for c in commands if c in _AUTH_COMMANDS),
                   commands[0] if commands else "unknown")
    if command in _SAFE[flag]:
        return command, "普通选项"
    if flag == "-p" and command in _PORT:
        return command, "端口"
    if flag == "-u":
        return command, "用户或认证信息"
    return command, "密码或待确认"


def review_options(text: str) -> list[Review]:
    """按封版口径统计独立选项，包含无参数的 set -u 等。"""
    return [
        Review(text.count("\n", 0, m.start()) + 1, m[0], *_classify(text[:m.start()], m[0]))
        for m in _OPTION.finditer(text)
    ]


def _short(match: re.Match) -> str:
    _, category = _classify(match.string[:match.start()], match["flag"])
    if category in {"普通选项", "端口"}:
        return match[0]
    return match["flag"] + match["gap"] + match["continuation"] + MASK


def sanitize(text: str, *, on_hit: Callable[[int, str], None] | None = None) -> str:
    """整篇文档须在切分前处理，以免跨块私钥泄漏。查询同样在向量化前调用。"""
    def replace(match: re.Match) -> str:
        if rule is _USER_ASSIGNMENT:
            value = _DEFAULT_OPERATOR.sub(r"\1", match["value"].strip("\"'"))
            user, _, password = value.partition(":")
            if not user or not password:
                return match[0]
            result = match["prefix"] + MASK
        elif rule is _SHORT:
            result = _short(match)
        elif rule is _PRIVATE:
            # 保留行数便于日志、标题与行号回溯。
            result = MASK + "\n" * match[0].count("\n")
        else:
            continuation = match["continuation"] if rule is _LONG else ""
            result = match["prefix"] + continuation + MASK + ("@" if rule is _URL else "")
        if on_hit and result != match[0]:
            on_hit(match.string.count("\n", 0, match.start()) + 1, kind)
        return result

    for kind, rule in (("private_key", _PRIVATE), ("url", _URL),
                       ("user_assignment", _USER_ASSIGNMENT), ("argument", _LONG),
                       ("option", _SHORT), ("field", _FIELD), ("auth", _AUTH),
                       ("database", _DATABASE), ("redis", _REDIS),
                       ("cn_credential", _CN_CREDENTIAL), ("compound", _COMPOUND)):
        text = rule.sub(replace, text)
    return text


_ATTRIBUTION = re.compile(
    re.escape(MASK) + r"[ \t]*[\u4e00-\u9fff]{2,3}(?=回归测试|负责跟进|协助排查|老师反馈|同事反馈)"
)


def scrub_helpdesk(text: str) -> str:
    """清除富文本格式控制符，以及脱敏标记之后残留的人员署名。"""
    clean = "".join(ch for ch in text if ch != "\x00" and unicodedata.category(ch) != "Cf")
    return _ATTRIBUTION.sub(MASK, clean)


def sanitize_query(query: str) -> str:
    return sanitize(query)


# 本地定位地址保留在知识库。向量接口额外隐藏网络地址、登录名和长随机串。
_REMOTE_ID = re.compile(
    r"(?:[a-z][\w+.-]*://)[^\s，。<>\"']+"
    r"|(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)"
    r"|(?<!\d)1[3-9]\d{9}(?!\d)"
    r"|[a-z0-9_.%+-]*@[a-z0-9_.@+-]*"
    r"|(?:[a-z0-9-]+\.)+(?:com|cn|net|org|local|internal|corp|io)\b"
    r"|(?:sk-|AKIA)[a-z0-9_-]{12,}|[a-z0-9+/]{28,}={0,2}", re.I
)
_REMOTE_MIXED = re.compile(
    r"(?<![A-Za-z0-9!@#$%])(?=[A-Za-z0-9!@#$%]{8,})(?=[A-Za-z0-9!@#$%]*\d)"
    r"(?=[A-Za-z0-9!@#$%]*[A-Za-z])"
    r"(?:(?=[A-Za-z0-9!@#$%]*[!@#$%])|(?=[A-Za-z0-9]*[A-Z])(?=[A-Za-z0-9]*[a-z])"
    r"(?=[A-Za-z0-9]{10,}))[A-Za-z0-9!@#$%]+"
)
_REMOTE_ACCOUNT = re.compile(
    r"""(?P<prefix>(?:user(?:name)?|账户|账号|帐号|用户名)"""
    rf"""["']?[ \t]*[:：=][ \t]*){_VALUE}""", re.I | re.M
)
_REMOTE_SECRET = re.compile(
    r"""(?i)(?P<prefix>[a-z0-9_.-]*(?:passw(?:or)?d|secret|token|accesskey|api_key|pwd)"""
    r"""[a-z0-9_.-]*["']?[ \t]*[:=][ \t]*)[^\s,;]+"""
)


def embedding_text(text: str) -> str:
    """正文与查询共用最后一道出网检查，避免向服务发送定位信息。"""
    safe = sanitize(text)
    for rule in (_REMOTE_ACCOUNT, _REMOTE_SECRET):
        safe = rule.sub(r"\g<prefix>" + MASK, safe)
    return _REMOTE_MIXED.sub(MASK, _REMOTE_ID.sub(MASK, safe))


def write_review() -> Path:
    """只读扫描脚本，生成本地复核表，不覆盖已手工勾选的清单。"""
    rows = ["# Shell 参数复核", "", "仅记录定位和分类，逐条对照原文件后勾选。", ""]
    if not settings.corpus_root.is_dir():
        raise FileNotFoundError("请检查 CORPUS_ROOT 目录")
    for path in sorted(settings.corpus_root.rglob("*.sh")):
        relative = path.relative_to(settings.corpus_root)
        if settings.is_ignored(relative):
            continue
        for item in review_options(read_text(path)):
            rows.append(f"- [ ] {relative.as_posix()} L{item.line} "
                        f"`{item.command} {item.flag}` {item.category}")
    LOG_DIR.mkdir(exist_ok=True)
    report = LOG_DIR / "shell_option_review.md"
    with report.open("x", encoding="utf-8") as stream:
        stream.write("\n".join(rows) + "\n")
    return report


if __name__ == "__main__":
    print(write_review())
