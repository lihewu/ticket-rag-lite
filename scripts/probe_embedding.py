from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PROJECT_ROOT))

"""显式联网探测。只使用合成文本，不读取原始资料和本地知识库。"""
from time import perf_counter

from src.config import settings
from src.embedder import Embedder, EmbeddingUnavailable


def main():
    if not settings.embedding_api_key:
        sys.exit("请先在工程 .env 填写 EMBEDDING_API_KEY")
    client = Embedder()
    cases = [
        ("single", ["模拟部署手册中的启动检查"]),
        ("batch", [f"模拟工单编号 {i}" for i in range(settings.embedding_batch_size)]),
        ("long", [("模拟测试文本" * 5000)[:26817]]),
    ]
    failed = False
    for name, texts in cases:
        start = perf_counter()
        try:
            matrix = client.request(texts)
            print(name, "batch", len(texts), "length", len(texts[0]), "dim", matrix.shape[1],
                  "seconds", round(perf_counter() - start, 3))
        except EmbeddingUnavailable as exc:
            failed = True
            print(name, str(exc))
    print("长文本请求成功不能证明服务未截断。未进行限流压测。")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
