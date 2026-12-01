"""知识库：文本切块 + SQLite FTS5 检索（无 fts5 时退回 LIKE）。"""
from __future__ import annotations

import re
import time
from typing import Any

from ..config import load_config
from ..db import connect, execute, fetch_all, fetch_one
from . import kb_embed

CHUNK = 420
CHUNK_MIN, CHUNK_MAX = 160, 1200


def chunk_size(cfg: dict[str, Any] | None = None) -> int:
    """当前切块目标字数：读运行配置，夹在 160–1200 之间，避免切太碎或太大。"""
    cfg = cfg if cfg is not None else load_config()
    try:
        size = int(cfg.get("kb_chunk_size") or CHUNK)
    except (TypeError, ValueError):
        size = CHUNK
    return max(CHUNK_MIN, min(CHUNK_MAX, size))
_TAG_SPLIT = re.compile(r"[,，;；、#\n]+")


def clean_folder(value: str | None) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:80]


def clean_tags(value: str | list[str] | None) -> str:
    if isinstance(value, list):
        raw = ",".join(str(x) for x in value)
    else:
        raw = str(value or "")
    out: list[str] = []
    seen: set[str] = set()
    for item in _TAG_SPLIT.split(raw):
        tag = re.sub(r"\s+", " ", item).strip(" #")[:24]
        key = tag.casefold()
        if not tag or key in seen:
            continue
        seen.add(key)
        out.append(tag)
        if len(out) >= 12:
            break
    return ",".join(out)


def tags_of(value: str | None) -> list[str]:
    return [x for x in str(value or "").split(",") if x]

# 中文问题里的口语停用词。去掉它们后，剩下的词更适合做检索；
# 不引入分词库，用双字片段兼顾“退款流程”“多久到账”这类连续中文。
_ZH_STOP = (
    "请问", "帮我", "麻烦", "一下", "怎么", "如何", "什么", "为什么", "哪里", "哪个",
    "多少", "几天", "多久", "可以", "能否", "是否", "需要", "应该", "以及", "然后",
    "还有", "这个", "那个", "我们", "你们", "他们", "现在", "具体", "相关",
    "的", "了", "吗", "呢", "啊", "呀", "吧", "和", "与", "及", "或", "要", "有",
    "是", "在", "我", "你", "他", "它", "会", "能", "就", "都", "也", "很", "请",
)


def _query_terms(query: str) -> list[str]:
    """把自然语言问题拆成 FTS 能命中的词，避免整句中文被当成一个 token。"""
    terms: list[str] = []
    for seg in re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fa5]+", query or ""):
        if re.fullmatch(r"[A-Za-z0-9_]+", seg):
            if len(seg) >= 2:
                terms.append(seg.lower())
            continue
        cleaned = seg
        for w in _ZH_STOP:
            cleaned = cleaned.replace(w, "")
        if len(cleaned) < 2:
            continue
        terms.append(cleaned)
        # 连续中文再加双字片段，命中率明显高于整段短语。
        if len(cleaned) > 2:
            terms.extend(cleaned[i:i + 2] for i in range(len(cleaned) - 1))
    out: list[str] = []
    for t in terms:
        t = t.strip()
        if len(t) >= 2 and t not in out:
            out.append(t)
    return out[:12]


def split_text(text: str, size: int = CHUNK) -> list[str]:
    text = re.sub(r"\r\n?", "\n", text or "").strip()
    if not text:
        return []
    blocks = [b.strip() for b in re.split(r"\n{2,}", text) if b.strip()]
    chunks, buf = [], ""
    for b in blocks:
        if len(b) > size * 2:
            for i in range(0, len(b), size):
                piece = b[i:i + size]
                if buf:
                    chunks.append(buf)
                    buf = ""
                chunks.append(piece)
            continue
        if len(buf) + len(b) + 1 <= size:
            buf = f"{buf}\n{b}" if buf else b
        else:
            if buf:
                chunks.append(buf)
            buf = b
    if buf:
        chunks.append(buf)
    return chunks


async def add_document(user_id: int, title: str, source: str, text: str,
                       scope: str = "global", module: str = "kb",
                       folder: str = "", tags: str = "") -> dict[str, Any]:
    chunks = split_text(text, chunk_size())
    if not chunks:
        raise ValueError("内容为空")
    scope = "personal" if scope == "personal" else "global"
    module = "library" if module == "library" else "kb"
    folder = clean_folder(folder) if module == "library" else ""
    tags = clean_tags(tags) if module == "library" else ""
    doc_id = await execute(
        "INSERT INTO kb_docs(user_id,scope,module,title,source,chars,created_at,folder,tags) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (user_id, scope, module, title[:200], source[:400], len(text), time.time(), folder, tags))
    await insert_chunks(doc_id, title, chunks)
    return {"id": doc_id, "title": title, "chunks": len(chunks), "chars": len(text),
            "scope": scope, "module": module, "folder": folder, "tags": tags}


async def insert_chunks(doc_id: int, title: str, chunks: list[str]) -> int:
    """写入一篇文档的分块；重新切块时也走这里。"""
    if not chunks:
        return 0
    db = await connect()
    try:
        try:
            await db.executemany(
                "INSERT INTO kb_fts(doc_id,title,content) VALUES(?,?,?)",
                [(doc_id, title, c) for c in chunks])
        except Exception:
            pass
        await db.commit()
    finally:
        await db.close()
    return len(chunks)


def _coverage(row: dict[str, Any], terms: list[str]) -> float:
    title = str(row.get("title") or "")
    content = str(row.get("content") or "")
    score = 0.0
    for term in terms:
        weight = 2.0 if len(term) >= 4 else 1.0
        if term in title:
            score += weight * 3
        elif term in content:
            score += weight
    return score


def _pre_rank(rows: list[dict[str, Any]], terms: list[str], limit: int) -> list[dict[str, Any]]:
    """先按关键词覆盖度收窄候选，避免把整库都送去做向量重排。"""
    return sorted(rows, key=lambda row: (-_coverage(row, terms), float(row.get("score") or 0)))[:limit]


def _rank_rows(rows: list[dict[str, Any]], terms: list[str], top_k: int,
               sims: dict[int, float] | None = None) -> list[dict[str, Any]]:
    """按关键词覆盖度排序；有向量相似度时，用语义分做主要排序、覆盖度做微调。"""
    ranked = []
    coverages = [_coverage(row, terms) for row in rows]
    max_cov = max(coverages) if coverages else 0.0
    for row, coverage in zip(rows, coverages):
        try:
            doc_id = int(row.get("doc_id"))
        except Exception:
            doc_id = 0
        sim = float((sims or {}).get(doc_id, 0.0))
        if sims:
            final = sim + 0.3 * (coverage / max_cov if max_cov else 0.0)
        else:
            final = coverage
        ranked.append((final, sim, float(row.get("score") or 0), coverage, row))
    if sims:
        ranked.sort(key=lambda x: (-x[0], -x[1], x[2], -x[3]))
    else:
        ranked.sort(key=lambda x: (-x[0], x[2]))
    unique, seen = [], set()
    for _, _, _, _, row in ranked:
        doc_id = row["doc_id"]
        if doc_id in seen:
            continue
        seen.add(doc_id)
        unique.append({
            "doc_id": doc_id,
            "title": row["title"],
            "snippet": row.get("snippet") or str(row.get("content") or "")[:160],
            "scope": row.get("scope") or "global",
            "user_id": row.get("user_id"),
            "username": row.get("username") or "",
            "folder": row.get("folder") or "",
            "tags": row.get("tags") or "",
        })
        if len(unique) >= top_k:
            break
    return unique


# ---------------------------------------------------------------- 块级混合检索
RRF_K = 60          # RRF 平滑常数，检索融合的常用取值
SNIPPET_WIDTH = 200


def _chunk_key(row: dict[str, Any]) -> int:
    """候选的唯一键：优先块 rowid，退回到 doc_id（老调用/测试里没有块号）。"""
    for key in ("chunk_id", "rowid", "doc_id"):
        value = row.get(key)
        if value in (None, ""):
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return 0


def _hit_snippet(content: str, terms: list[str], width: int = SNIPPET_WIDTH) -> str:
    """以第一个命中词为中心截取原文，避免只给开头一句、看不出为什么命中。"""
    text = re.sub(r"\s+", " ", str(content or "")).strip()
    if not text:
        return ""
    pos = -1
    for term in terms:
        idx = text.find(term)
        if idx >= 0 and (pos < 0 or idx < pos):
            pos = idx
    if pos < 0:
        return text[:width]
    start = max(0, pos - width // 3)
    end = min(len(text), start + width)
    head = "…" if start > 0 else ""
    tail = "…" if end < len(text) else ""
    return head + text[start:end] + tail


async def _fts_candidates(fts_query: str, scope_sql: str, scope_params: tuple,
                          limit: int) -> list[dict[str, Any]]:
    rows = await fetch_all(
        "SELECT kb_fts.rowid AS chunk_id, kb_fts.doc_id, kb_fts.title, kb_fts.content, "
        "bm25(kb_fts) AS score, d.scope, d.user_id, d.folder, d.tags, u.username "
        "FROM kb_fts JOIN kb_docs d ON d.id=kb_fts.doc_id "
        "LEFT JOIN users u ON u.id=d.user_id "
        "WHERE kb_fts MATCH ?" + scope_sql + " ORDER BY score LIMIT ?",
        (fts_query, *scope_params, limit))
    return rows or []


async def _like_candidates(terms: list[str], scope_sql: str, scope_params: tuple,
                           limit: int) -> list[dict[str, Any]]:
    """逐词 LIKE 兜底：中文长句常被 FTS 当成整段 token，MATCH 会一个都不中。"""
    merged: dict[int, dict[str, Any]] = {}
    for term in terms:
        try:
            rows = await fetch_all(
                "SELECT kb_fts.rowid AS chunk_id, kb_fts.doc_id, kb_fts.title, kb_fts.content, "
                "d.scope, d.user_id, d.folder, d.tags, u.username "
                "FROM kb_fts JOIN kb_docs d ON d.id=kb_fts.doc_id "
                "LEFT JOIN users u ON u.id=d.user_id "
                "WHERE (kb_fts.content LIKE ? OR kb_fts.title LIKE ? "
                "OR d.folder LIKE ? OR d.tags LIKE ?)" + scope_sql +
                " ORDER BY kb_fts.rowid DESC LIMIT ?",
                ("%" + term + "%", "%" + term + "%", "%" + term + "%", "%" + term + "%",
                 *scope_params, limit))
        except Exception:
            continue
        for row in rows or []:
            key = _chunk_key(row)
            item = merged.get(key)
            if item is None:
                item = dict(row)
                item["like_hits"] = 0
                merged[key] = item
            item["like_hits"] += 1
    return sorted(merged.values(), key=lambda r: (-int(r.get("like_hits") or 0), r["doc_id"]))


def _fuse(fts_rows: list[dict[str, Any]], like_rows: list[dict[str, Any]],
          terms: list[str]) -> list[dict[str, Any]]:
    """RRF 融合两路召回：FTS 用 bm25 名次，LIKE 用命中词数名次。"""
    merged: dict[int, dict[str, Any]] = {}
    for rank, row in enumerate(fts_rows):
        key = _chunk_key(row)
        item = merged.setdefault(key, {"row": row, "fts_rank": None, "like_rank": None,
                                       "hits": 0})
        item["fts_rank"] = rank
    for rank, row in enumerate(like_rows):
        key = _chunk_key(row)
        item = merged.setdefault(key, {"row": row, "fts_rank": None, "like_rank": None,
                                       "hits": 0})
        item["like_rank"] = rank
        item["hits"] = int(row.get("like_hits") or 0)
    out: list[dict[str, Any]] = []
    for key, item in merged.items():
        fts_rank, like_rank = item["fts_rank"], item["like_rank"]
        rrf = 0.0
        if fts_rank is not None:
            rrf += 1.0 / (RRF_K + fts_rank)
        if like_rank is not None:
            rrf += 1.0 / (RRF_K + like_rank)
        row = item["row"]
        out.append({"key": key, "row": row, "rrf": rrf,
                    "cov": _coverage(row, terms), "fts": fts_rank is not None,
                    "like": like_rank is not None, "hits": item["hits"]})
    return out


def _pick_chunks(candidates: list[dict[str, Any]], terms: list[str],
                 top_k: int, sims: dict[int, float] | None = None) -> list[dict[str, Any]]:
    """同一篇文档只留最像的那一块，避免 3 条结果全是同一篇的开头。"""
    if not candidates:
        return []
    max_cov = max(c["cov"] for c in candidates) or 1.0
    max_rrf = max(c["rrf"] for c in candidates) or 1.0
    scored = []
    for cand in candidates:
        sim = float((sims or {}).get(cand["key"], 0.0))
        base = 0.6 * (cand["rrf"] / max_rrf) + 0.4 * (cand["cov"] / max_cov)
        final = (0.65 * sim + 0.35 * base) if sims else base
        scored.append((final, sim, cand["cov"], cand["hits"], cand))
    scored.sort(key=lambda x: (-x[0], -x[1], -x[2], -x[3]))
    out, seen_docs = [], set()
    for final, sim, cov, hits, cand in scored:
        row = cand["row"]
        doc_id = row.get("doc_id")
        if doc_id in seen_docs:
            continue
        seen_docs.add(doc_id)
        if sims and sim > 0:
            match = "语义+关键词" if (cand["fts"] or cand["like"]) else "语义"
        elif cand["fts"] and cand["like"]:
            match = "混合命中"
        elif cand["like"]:
            match = "字面命中"
        else:
            match = "关键词"
        out.append({
            "doc_id": doc_id,
            "chunk_id": cand["key"] if (cand["fts"] or cand["like"]) else None,
            "title": row.get("title") or "未命名",
            "snippet": _hit_snippet(str(row.get("content") or ""), terms),
            "scope": row.get("scope") or "global",
            "user_id": row.get("user_id"),
            "username": row.get("username") or "",
            "folder": row.get("folder") or "",
            "tags": row.get("tags") or "",
            "terms": terms[:6],
            "match": match,
            "score": round(float(final), 4),
        })
        if len(out) >= top_k:
            break
    return out


async def _chunk_positions(doc_ids: list[int]) -> dict[int, dict[str, Any]]:
    """算出命中块在某篇文档里是第几段 / 共几段，供前端显示“第 2 段，共 9 段”。"""
    out: dict[int, dict[str, Any]] = {}
    for doc_id in {int(x) for x in doc_ids if x}:
        try:
            rows = await fetch_all(
                "SELECT rowid FROM kb_fts WHERE doc_id=? ORDER BY rowid", (doc_id,))
        except Exception:
            rows = []
        ids = []
        for row in rows or []:
            try:
                ids.append(int(row.get("rowid")))
            except (TypeError, ValueError):
                continue
        out[doc_id] = {"ids": ids, "total": len(ids)}
    return out



def _scope_filter(user_id: int | None, include_global: bool,
                  include_personal: bool) -> tuple[str, tuple]:
    """生成按库范围过滤的 SQL 片段。

    管理员查公共库时 user_id 传 None；用户查自己的库必须带 user_id，
    过滤放在服务端，不能只靠前端隐藏。
    """
    if user_id is None:
        if include_global and include_personal:
            return "", ()
        if include_personal:
            return " AND d.scope='personal'", ()
        return " AND d.scope='global'", ()
    parts: list[str] = []
    params: list[Any] = []
    if include_global:
        parts.append("d.scope='global'")
    if include_personal:
        parts.append("(d.scope='personal' AND d.user_id=?)")
        params.append(user_id)
    if not parts:
        return None, ()
    return " AND (" + " OR ".join(parts) + ")", tuple(params)


PARENT_WINDOW = 1        # 命中块前后各带 1 段
PARENT_MAX_CHARS = 900   # 父上下文上限，避免一次检索把上下文吃掉


async def _attach_parent_context(items: list[dict[str, Any]],
                                 positions: dict[int, dict[str, Any]]) -> None:
    """父子块检索：命中子块后，把同文档相邻块一起带出来。

    小块负责“找得到”（切得细，命中准），父上下文负责“答得全”（前后段落一起给
    模型，避免半句话被切断）。这里只补文本，不改排序和 snippet。
    """
    cache: dict[int, dict[int, str]] = {}
    for item in items:
        try:
            doc_id = int(item.get("doc_id") or 0)
            idx = int(item.get("chunk_index") or 0)
        except (TypeError, ValueError):
            continue
        if not doc_id or idx <= 0 or int(item.get("chunk_total") or 0) <= 1:
            continue
        ids = (positions.get(doc_id) or {}).get("ids") or []
        if len(ids) <= 1:
            continue
        pos = idx - 1
        start, end = max(0, pos - PARENT_WINDOW), min(len(ids), pos + PARENT_WINDOW + 1)
        if start == 0 and end >= len(ids):
            continue  # 只有一段，没有可补的邻居
        if doc_id not in cache:
            try:
                rows = await fetch_all(
                    "SELECT rowid,content FROM kb_fts WHERE doc_id=? ORDER BY rowid", (doc_id,))
            except Exception:
                rows = []
            cache[doc_id] = {int(r["rowid"]): str(r.get("content") or "") for r in rows or []}
        text = "\n".join(cache[doc_id].get(int(ids[i]), "") for i in range(start, end)).strip()
        if text and text != str(item.get("snippet") or ""):
            item["parent"] = text[:PARENT_MAX_CHARS]
            item["parent_from"] = start + 1
            item["parent_to"] = end


async def search(query: str, top_k: int = 3, user_id: int | None = None,
                 include_global: bool = True, include_personal: bool = False,
                 module: str = "kb") -> list[dict[str, Any]]:
    query = (query or "").strip()
    if not query:
        return []
    terms = _query_terms(query)
    if not terms:
        return []
    cfg = load_config()
    use_vector = bool(cfg.get("kb_vector_rerank"))
    module = "library" if module == "library" else "kb"
    scope_sql, scope_params = _scope_filter(user_id, include_global, include_personal)
    if scope_sql is None:
        return []
    scope_sql = " AND d.module=? " + scope_sql
    scope_params = (module, *scope_params)
    fts_query = " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)
    # 开向量重排时多取一些候选，让语义分有机会把“字面不完全一样但意思接近”的资料提上来。
    limit = max(top_k * 8, 30) if use_vector else max(top_k * 6, 18)

    # 两路召回同时跑再融合：FTS 负责精确词，LIKE 兜住中文长句被当成整段 token 的情况。
    # 之前只要 FTS 命中一条就直接返回，中文问题经常因此漏掉更好的块。
    fts_rows: list[dict[str, Any]] = []
    like_rows: list[dict[str, Any]] = []
    try:
        fts_rows = await _fts_candidates(fts_query, scope_sql, scope_params, limit)
    except Exception:
        fts_rows = []
    like_rows = await _like_candidates(terms, scope_sql, scope_params, max(top_k * 10, 20))
    fused = _fuse(fts_rows, like_rows, terms)
    if not fused:
        return []
    max_rrf = max(c["rrf"] for c in fused) or 1.0
    max_cov = max(c["cov"] for c in fused) or 1.0
    picked = sorted(fused, key=lambda c: -(3 * (c["rrf"] / max_rrf) + (c["cov"] / max_cov)))
    picked = picked[:kb_embed.MAX_CANDIDATES if use_vector else len(picked)]
    sims = await kb_embed.rerank(query, [c["row"] for c in picked], cfg) if use_vector else None
    chosen = _pick_chunks(picked, terms, top_k, sims)
    if not chosen:
        return []
    positions = await _chunk_positions([c["doc_id"] for c in chosen])
    for item in chosen:
        info = positions.get(int(item["doc_id"])) or {"ids": [], "total": 0}
        chunk_id = item.get("chunk_id")
        try:
            item["chunk_index"] = info["ids"].index(int(chunk_id)) + 1 if chunk_id else 0
        except (TypeError, ValueError):
            item["chunk_index"] = 0
        item["chunk_total"] = int(info["total"]) or 0
    if bool(cfg.get("kb_parent_context", True)):
        try:
            await _attach_parent_context(chosen, positions)
        except Exception:
            pass  # 补上下文失败不影响检索本身
    return chosen




async def stats(scope: str = "global", user_id: int | None = None, q: str = "",
                module: str = "kb", folder: str = "", tag: str = "") -> dict[str, Any]:
    scope = scope if scope in ("global", "personal", "all") else "global"
    module = "library" if module == "library" else "kb"
    where: list[str] = ["d.module=?"]
    params: list[Any] = [module]
    if scope != "all":
        where.append("d.scope=?")
        params.append(scope)
    if user_id is not None:
        where.append("d.user_id=?")
        params.append(user_id)
    folder = clean_folder(folder) if module == "library" else ""
    if folder:
        where.append("d.folder=?")
        params.append(folder)
    tag = clean_tags(tag) if module == "library" else ""
    if tag:
        where.append("(','||d.tags||',') LIKE ?")
        params.append(f"%,{tag},%")
    q = (q or "").strip()
    if q:
        where.append("(d.title LIKE ? OR d.source LIKE ? OR d.folder LIKE ? "
                     "OR d.tags LIKE ? OR u.username LIKE ?)")
        params.extend(["%" + q + "%"] * 5)
    sql = ("SELECT d.id,d.user_id,d.scope,d.module,d.title,d.source,d.chars,d.created_at,"
           "d.uses,d.last_used_at,d.folder,d.tags,u.username "
           "FROM kb_docs d LEFT JOIN users u ON u.id=d.user_id ")
    sql += "WHERE " + " AND ".join(where) + " "
    limit = 500 if scope == "all" else 300
    sql += "ORDER BY d.id DESC LIMIT ?"
    docs = await fetch_all(sql, (*params, limit))

    count_sql = ("SELECT COUNT(*) c, COALESCE(SUM(d.chars),0) s, "
                 "COALESCE(SUM(d.uses),0) used FROM kb_docs d "
                 "LEFT JOIN users u ON u.id=d.user_id ")
    count_sql += "WHERE " + " AND ".join(where) + " "
    total = await fetch_one(count_sql, tuple(params))
    return {"docs": docs, "count": (total or {}).get("c", 0),
            "chars": (total or {}).get("s", 0), "uses": (total or {}).get("used", 0),
            "scope": scope, "module": module}


async def totals(module: str = "kb") -> dict[str, int]:
    module = "library" if module == "library" else "kb"
    rows = await fetch_all(
        "SELECT scope, COUNT(*) c, COALESCE(SUM(chars),0) s, COALESCE(SUM(uses),0) used "
        "FROM kb_docs WHERE module=? GROUP BY scope", (module,))
    global_row = next((r for r in rows if r["scope"] == "global"), {})
    personal_row = next((r for r in rows if r["scope"] == "personal"), {})
    users = await fetch_one(
        "SELECT COUNT(DISTINCT user_id) c FROM kb_docs "
        "WHERE module=? AND scope='personal' AND user_id IS NOT NULL", (module,))
    return {
        "all_count": int(global_row.get("c", 0)) + int(personal_row.get("c", 0)),
        "all_chars": int(global_row.get("s", 0)) + int(personal_row.get("s", 0)),
        "global_count": int(global_row.get("c", 0)),
        "global_chars": int(global_row.get("s", 0)),
        "personal_count": int(personal_row.get("c", 0)),
        "personal_chars": int(personal_row.get("s", 0)),
        "personal_users": int((users or {}).get("c", 0)),
        "uses": int(global_row.get("used", 0)) + int(personal_row.get("used", 0)),
    }



async def get_document(doc_id: int, module: str = "kb") -> dict[str, Any] | None:
    """管理员查看单篇文档正文；个人文档同时返回归属账号。"""
    module = "library" if module == "library" else "kb"
    row = await fetch_one(
        "SELECT d.id,d.user_id,d.scope,d.module,d.title,d.source,d.chars,d.created_at,"
        "d.uses,d.last_used_at,d.folder,d.tags,u.username "
        "FROM kb_docs d LEFT JOIN users u ON u.id=d.user_id "
        "WHERE d.id=? AND d.module=?", (doc_id, module))
    if not row:
        return None
    parts = await fetch_all(
        "SELECT content FROM kb_fts WHERE doc_id=? ORDER BY rowid", (doc_id,))
    doc = dict(row)
    doc["content"] = "".join(str(p.get("content") or "") for p in parts)
    return doc


async def chunk_view(chunk_id: int, user_id: int | None = None,
                     allow_all: bool = False, module: str = "kb") -> dict[str, Any] | None:
    """回答里点“引用”看到的那一段：原文 + 文档信息 + 前后段跳转。"""
    module = "library" if module == "library" else "kb"
    hit = await fetch_one(
        "SELECT rowid AS chunk_id, doc_id, content FROM kb_fts WHERE rowid=?", (chunk_id,))
    if not hit:
        return None
    doc = await fetch_one(
        "SELECT d.id,d.user_id,d.scope,d.module,d.title,d.source,d.folder,d.tags,d.created_at,"
        "u.username "
        "FROM kb_docs d LEFT JOIN users u ON u.id=d.user_id WHERE d.id=?", (hit["doc_id"],))
    if not doc or (doc.get("module") or module) != module:
        return None
    # 个人库只给本人看；管理员看管理面时 allow_all=True
    if not allow_all:
        if doc.get("scope") != "global" and int(doc.get("user_id") or 0) != int(user_id or 0):
            return None
    try:
        rows = await fetch_all(
            "SELECT rowid, content FROM kb_fts WHERE doc_id=? ORDER BY rowid", (doc["id"],))
    except Exception:
        rows = []
    ids = [int(r["rowid"]) for r in rows or []]
    try:
        pos = ids.index(int(chunk_id))
    except ValueError:
        pos = -1
    return {
        "chunk_id": int(chunk_id),
        "doc_id": int(doc["id"]),
        "title": doc.get("title") or "未命名",
        "source": doc.get("source") or "",
        "scope": doc.get("scope") or "global",
        "module": doc.get("module") or module,
        "folder": doc.get("folder") or "",
        "tags": doc.get("tags") or "",
        "username": doc.get("username") or "",
        "created_at": float(doc.get("created_at") or 0),
        "content": str(hit.get("content") or ""),
        "index": pos + 1 if pos >= 0 else 0,
        "total": len(ids),
        "prev_chunk_id": ids[pos - 1] if pos > 0 else None,
        "next_chunk_id": ids[pos + 1] if 0 <= pos < len(ids) - 1 else None,
    }


async def mark_used(doc_ids: list[int]) -> None:
    ids = [int(x) for x in doc_ids if str(x).isdigit()]
    if not ids:
        return
    now = time.time()
    placeholders = ",".join("?" for _ in ids)
    await execute(
        f"UPDATE kb_docs SET uses=uses+1,last_used_at=? WHERE id IN ({placeholders})",
        (now, *ids))


async def full_texts(doc_ids: list[int]) -> list[dict[str, Any]]:
    ids = [int(x) for x in doc_ids if str(x).isdigit()]
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    rows = await fetch_all(
        f"SELECT d.id,d.user_id,d.scope,d.module,d.title,d.source,d.chars,d.created_at,"
        f"d.folder,d.tags,u.username "
        f"FROM kb_docs d LEFT JOIN users u ON u.id=d.user_id "
        f"WHERE d.id IN ({placeholders}) ORDER BY d.id", ids)
    out: list[dict[str, Any]] = []
    for row in rows:
        parts = await fetch_all(
            "SELECT content FROM kb_fts WHERE doc_id=? ORDER BY rowid", (row["id"],))
        item = dict(row)
        item["content"] = "".join(str(p.get("content") or "") for p in parts)
        out.append(item)
    return out


async def delete_document(doc_id: int) -> None:
    await execute("DELETE FROM kb_docs WHERE id=?", (doc_id,))
    try:
        await execute("DELETE FROM kb_fts WHERE doc_id=?", (doc_id,))
    except Exception:
        pass


async def rename_document(doc_id: int, title: str) -> None:
    await execute("UPDATE kb_docs SET title=? WHERE id=?", (title[:200], doc_id))
    try:
        await execute("UPDATE kb_fts SET title=? WHERE doc_id=?", (title[:200], doc_id))
    except Exception:
        pass


async def update_metadata(doc_id: int, title: str | None = None,
                          folder: str | None = None, tags: str | None = None) -> None:
    sets: list[str] = []
    params: list[Any] = []
    if title is not None:
        title = title.strip()[:200] or "未命名"
        sets.append("title=?")
        params.append(title)
    if folder is not None:
        sets.append("folder=?")
        params.append(clean_folder(folder))
    if tags is not None:
        sets.append("tags=?")
        params.append(clean_tags(tags))
    if not sets:
        return
    params.append(doc_id)
    await execute("UPDATE kb_docs SET " + ",".join(sets) + " WHERE id=?", tuple(params))
    if title is not None:
        try:
            await execute("UPDATE kb_fts SET title=? WHERE doc_id=?", (title, doc_id))
        except Exception:
            pass


async def facets(scope: str = "personal", user_id: int | None = None,
                 module: str = "library") -> dict[str, list[dict[str, Any]]]:
    """返回文件夹和标签计数，供筛选项使用。"""
    scope = scope if scope in ("global", "personal", "all") else "personal"
    module = "library" if module == "library" else "kb"
    where: list[str] = ["module=?"]
    params: list[Any] = [module]
    if scope != "all":
        where.append("scope=?")
        params.append(scope)
    if user_id is not None:
        where.append("user_id=?")
        params.append(user_id)
    base = "SELECT folder,tags FROM kb_docs WHERE " + " AND ".join(where)
    rows = await fetch_all(base, tuple(params))
    folders: dict[str, int] = {}
    tags: dict[str, int] = {}
    for row in rows:
        folder = str(row.get("folder") or "")
        if folder:
            folders[folder] = folders.get(folder, 0) + 1
        for tag in tags_of(row.get("tags")):
            tags[tag] = tags.get(tag, 0) + 1
    return {
        "folders": [{"name": k, "count": v} for k, v in sorted(folders.items())],
        "tags": [{"name": k, "count": v} for k, v in sorted(tags.items())],
    }


async def export_documents(scope: str = "global", user_id: int | None = None,
                           module: str = "kb") -> list[dict[str, Any]]:
    """导出指定范围的文档；正文由 FTS 片段按 rowid 顺序拼回。"""
    scope = scope if scope in ("global", "personal", "all") else "global"
    module = "library" if module == "library" else "kb"
    where: list[str] = ["d.module=?"]
    params: list[Any] = [module]
    if scope != "all":
        where.append("d.scope=?")
        params.append(scope)
    if user_id is not None:
        where.append("d.user_id=?")
        params.append(user_id)
    sql = ("SELECT d.id,d.user_id,d.scope,d.module,d.title,d.source,d.chars,d.created_at,"
           "d.folder,d.tags,u.username "
           "FROM kb_docs d LEFT JOIN users u ON u.id=d.user_id ")
    sql += "WHERE " + " AND ".join(where) + " "
    sql += "ORDER BY d.id"
    docs = await fetch_all(sql, tuple(params))
    chunks = await fetch_all("SELECT rowid,doc_id,content FROM kb_fts ORDER BY rowid")
    grouped: dict[int, list[str]] = {}
    for row in chunks:
        grouped.setdefault(int(row["doc_id"]), []).append(str(row.get("content") or ""))
    out = []
    for doc in docs:
        out.append({
            "title": doc.get("title") or "未命名",
            "source": doc.get("source") or "restore",
            "chars": int(doc.get("chars") or 0),
            "created_at": doc.get("created_at") or 0,
            "scope": doc.get("scope") or "global",
            "module": doc.get("module") or module,
            "user_id": doc.get("user_id"),
            "username": doc.get("username") or "",
            "folder": doc.get("folder") or "",
            "tags": doc.get("tags") or "",
            "content": "\n\n".join(grouped.get(int(doc["id"]), [])),
        })
    return out
