"""Post full-text and embedding search, retaining SQL visibility/filter constraints."""

import hashlib
import math
from typing import Any

import httpx
from sqlalchemy import any_, bindparam, cast, func, literal, select
from sqlalchemy.dialects.postgresql import ARRAY, REGCONFIG, UUID, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.err import BizError, CommonErr
from app.modules.posts.models import Post, PostEmbedding
from app.secrets import reveal


def embedding_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=30)


async def embed(texts: list[str]) -> list[list[float]]:
    try:
        headers = (
            {"Authorization": "Bearer " + reveal(settings.semantic_embedding_api_key)}
            if reveal(settings.semantic_embedding_api_key)
            else {}
        )
        async with embedding_client() as http:
            response = await http.post(
                settings.semantic_embedding_url,
                headers=headers,
                json={"model": settings.semantic_embedding_model, "input": texts},
            )
            response.raise_for_status()
            data = sorted(response.json()["data"], key=lambda row: row["index"])
        vectors = [[float(x) for x in row["embedding"]] for row in data]
        if (
            len(vectors) != len(texts)
            or not vectors
            or not vectors[0]
            or any(
                len(v) != len(vectors[0])
                or any(not math.isfinite(x) for x in v)
                or not any(v)
                for v in vectors
            )
        ):
            raise ValueError("invalid embeddings")
        return vectors
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        raise BizError(CommonErr.UNAVAILABLE, "语义检索服务不可用") from None


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        raise BizError(
            CommonErr.UNAVAILABLE, "语义模型向量维度发生变化，请更新模型配置"
        )
    return sum(x * y for x, y in zip(a, b, strict=True)) / (
        math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(x * x for x in b))
    )


async def apply_search(
    db: AsyncSession, stmt: Any, query: str, engine: str | None
) -> tuple[Any, Any]:
    if len(query) > 2000:
        raise BizError(CommonErr.INVALID_INPUT, "检索词最多 2000 字符")
    if engine in (None, "default", "fulltext"):
        document = func.to_tsvector(
            cast(literal("simple"), REGCONFIG),
            func.concat_ws(" ", Post.title, Post.description, Post.content),
        )
        terms = func.websearch_to_tsquery(cast(literal("simple"), REGCONFIG), query)
        # simple dictionaries retain CJK strings as lexemes; substring also matches CJK subwords.
        predicate = document.op("@@")(terms)
        if any("\u3400" <= c <= "\u9fff" for c in query):
            predicate = predicate | func.concat_ws(
                " ", Post.title, Post.description, Post.content
            ).ilike(
                "%" + query.replace("%", "\\%").replace("_", "\\_") + "%", escape="\\"
            )
        return stmt.where(predicate), func.ts_rank_cd(document, terms).desc()
    if engine != "semantic":
        raise BizError(CommonErr.INVALID_INPUT, "未知搜索引擎")
    if not settings.semantic_embedding_url or not settings.semantic_embedding_model:
        raise BizError(CommonErr.UNAVAILABLE, "语义检索尚未配置")
    rows = (await db.scalars(stmt)).all()
    if not rows:
        return stmt, Post.created_at.desc()
    model_key = hashlib.sha256(
        (
            "chunk-mean-v1|"
            + settings.semantic_embedding_url
            + "|"
            + settings.semantic_embedding_model
        ).encode()
    ).hexdigest()
    cached = {}
    for start in range(0, len(rows), 500):
        batch_ids = [r.id for r in rows[start : start + 500]]
        for cached_row in (
            await db.scalars(
                select(PostEmbedding).where(
                    PostEmbedding.model_key == model_key,
                    PostEmbedding.post_id.in_(batch_ids),
                )
            )
        ).all():
            cached[cached_row.post_id] = cached_row
    vectors = {}
    missing = []
    for row in rows:
        text = "\n".join([row.title or "", row.description or "", row.content or ""])
        digest = hashlib.sha256(text.encode()).hexdigest()
        old = cached.get(row.id)
        if old and old.content_hash == digest:
            vectors[row.id] = old.vector
        else:
            missing.append((row.id, text, digest))
    query_vector = (await embed([query]))[0]
    chunks = [
        (uid, text[start : start + 2000])
        for uid, text, _ in missing
        for start in range(0, max(1, len(text)), 2000)
    ]
    parts: dict[Any, list[list[float]]] = {}
    for start in range(0, len(chunks), 32):
        batch = chunks[start : start + 32]
        for (uid, _), vector in zip(
            batch, await embed([c[1] for c in batch]), strict=True
        ):
            parts.setdefault(uid, []).append(vector)
    for uid, _, digest in missing:
        values = parts[uid]
        if any(len(v) != len(query_vector) for v in values):
            raise BizError(CommonErr.UNAVAILABLE, "语义模型向量维度不一致")
        vector = [
            sum(v[i] for v in values) / len(values) for i in range(len(query_vector))
        ]
        if not any(vector):
            raise BizError(CommonErr.UNAVAILABLE, "语义模型生成了零向量")
        vectors[uid] = vector
        await db.execute(
            insert(PostEmbedding)
            .values(
                post_id=uid, model_key=model_key, content_hash=digest, vector=vector
            )
            .on_conflict_do_update(
                index_elements=["post_id", "model_key"],
                set_={"content_hash": digest, "vector": vector},
            )
        )
    scores = {uid: cosine(query_vector, vector) for uid, vector in vectors.items()}
    scores = {
        uid: score
        for uid, score in scores.items()
        if score >= settings.semantic_similarity_threshold
    }
    if not scores:
        return stmt.where(False), Post.created_at.desc()
    ordered = sorted(scores, key=lambda uid: (-scores[uid], str(uid)))
    ranked_ids = bindparam(
        "semantic_ranked_ids", ordered, type_=ARRAY(UUID(as_uuid=True))
    )
    return stmt.where(Post.id == any_(ranked_ids)), func.array_position(
        ranked_ids, Post.id
    ).asc()
