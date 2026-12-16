from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PROJECT_ROOT))

from collections import Counter
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
import uvicorn

from src.config import DB_PATH, settings
from src.feedback_api import install_feedback
from src.embedder import EmbeddingUnavailable
from src.retriever import get_retriever

app = FastAPI(title="Yaxinwork_KB", docs_url=None, redoc_url=None)


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doc_type: str | list[str] | None = None
    product: str | list[str] | None = None
    version: str | list[str] | None = None
    component: str | list[str] | None = None


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1)
    top_k: int = Field(default=5, gt=0)
    mode: Literal["hybrid", "vector", "bm25"] = "hybrid"
    filters: Filters | None = None
    scenario: dict[str, str] | None = None


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    # 不向响应或日志回显未脱敏输入。
    return JSONResponse({"detail": "检索请求参数无效"}, status_code=422)


def engine():
    try:
        return get_retriever()
    except FileNotFoundError:
        raise HTTPException(503, "知识库尚未初始化") from None


@app.post("/v1/search")
def search(req: SearchRequest):
    filters = req.filters.model_dump() if req.filters else None
    try:
        return engine().search(req.query, req.top_k, req.mode, filters, scenario=req.scenario)
    except ValueError:
        raise HTTPException(503, "请检查索引和向量模型配置") from None


@app.get("/v1/sources")
def sources():
    rows = engine().sources()
    return {"sources": rows, "distribution": {
        k: Counter(row[k] for row in rows) for k in ("doc_type", "product", "version")}}


@app.get("/v1/health")
def health(probe: bool = False):
    service = engine()
    rows = service.sources()
    meta = dict(service.conn.execute("SELECT key,value FROM meta"))
    state = "not_configured" if not settings.embedding_api_key else "unchecked"
    if probe and settings.embedding_api_key:
        try:
            service.embedder.request(["health check"])
            state = "reachable"
        except EmbeddingUnavailable:
            state = "unreachable"
    return {"status": "ok", "db_path": str(DB_PATH), "documents": len(rows),
            "chunks": sum(r["chunks"] for r in rows), "embedding_model": settings.embedding_model,
            "indexed_model": meta.get("embedding_model"), "embedding_api": state}


install_feedback(app, engine)


if __name__ == "__main__":
    uvicorn.run(app, host=settings.api_host, port=settings.api_port, access_log=False)
