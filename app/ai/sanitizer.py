"""Build a local query from approved technical phrases only. Never copy free text."""
import re
import unicodedata


def analyze(subject, book):
    text = unicodedata.normalize("NFKC", subject).casefold()
    text = re.sub(r"https?://\S+|\S+@\S+|(?:\d+\.){3}\d+|(?:密码|口令|令牌|token|password|secret|key)\s*[:=]?\s*\S+", " ", text)
    tokens = []
    module = "其他咨询"
    for name, rule in book.items():
        hits = [word for word in rule["keywords"] if word.casefold() in text]
        if hits and not tokens:
            module = name
        tokens.extend(hits)
    return module, " ".join(dict.fromkeys(tokens))
