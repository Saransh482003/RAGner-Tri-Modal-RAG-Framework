import math
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from dotenv import load_dotenv
from rapidfuzz import fuzz, process

from services.graph_analytics import ANCHOR_RELATION, parse_json_object
from services.graph_normalization import (
    BM25,
    GLOBAL_CUES,
    PATH_CUES,
    content_tokens,
    is_acronym,
    relation_tokens,
    with_bigrams,
)

load_dotenv()


def _env_bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class GraphRetrievalConfig:
    max_hops: int = field(default_factory=lambda: int(os.getenv("GRAPH_MAX_HOPS", "2")))
    seed_limit: int = 8
    beam_width: int = 10
    per_node_edges: int = 30
    fact_limit: int = field(default_factory=lambda: int(os.getenv("GRAPH_FACT_LIMIT", "25")))
    passage_limit: int = field(default_factory=lambda: int(os.getenv("GRAPH_PASSAGE_LIMIT", "5")))
    passage_char_budget: int = field(default_factory=lambda: int(os.getenv("GRAPH_PASSAGE_CHAR_BUDGET", "7000")))
    passage_min_relative: float = 0.35
    summary_limit: int = 3
    min_link_score: float = 0.22
    decay: float = 0.7
    path_max_hops: int = 4
    use_llm_query_analysis: bool = field(default_factory=lambda: _env_bool("GRAPH_LLM_QUERY_ANALYSIS", True))
    unlinked_min_coverage: float = 0.5
    vector_min_score: float = field(default_factory=lambda: float(os.getenv("GRAPH_VECTOR_MIN_SCORE", "0.35")))


@dataclass
class LexiconIndex:
    entries: List[Dict[str, Any]]
    forms: List[List[Tuple[str, ...]]]
    tokens: List[set]
    df: Counter
    inverted: Dict[str, List[int]]
    by_id: Dict[str, List[int]]
    idf_max: float
    idf_mean: float

    @classmethod
    def build(cls, lexicon: List[Dict[str, Any]]) -> "LexiconIndex":
        forms, tokens, df, inverted, by_id = [], [], Counter(), defaultdict(list), defaultdict(list)
        for i, e in enumerate(lexicon):
            f = []
            for surface in [e["id"]] + list(e.get("aliases") or []):
                toks = tuple(content_tokens(surface))
                if toks and toks not in f:
                    f.append(toks)
            forms.append(f)
            ts = {t for toks in f for t in toks}
            tokens.append(ts)
            df.update(ts)
            for t in ts:
                inverted[t].append(i)
            by_id[e["id"]].append(i)
        n = max(1, len(lexicon))
        idfs = [math.log(1 + n / (c + 0.5)) for c in df.values()] or [1.0]
        return cls(lexicon, forms, tokens, df, dict(inverted), dict(by_id), max(idfs), sum(idfs) / len(idfs))

    def idf(self, t: str) -> float:
        c = self.df.get(t)
        if c is None:
            return self.idf_mean
        return math.log(1 + max(1, len(self.entries)) / (c + 0.5))


_INDEX_CACHE: Dict[Tuple[int, Any, int], LexiconIndex] = {}


def _lexicon_index(store, project) -> LexiconIndex:
    lexicon = store.project_lexicon(project)
    key = (id(store), project, id(lexicon))
    idx = _INDEX_CACHE.get(key)
    if idx is None or len(idx.entries) != len(lexicon):
        if len(_INDEX_CACHE) > 32:
            _INDEX_CACHE.clear()
        idx = LexiconIndex.build(lexicon)
        _INDEX_CACHE[key] = idx
    return idx


@dataclass
class QueryAnalysis:
    text: str
    tokens: List[str]
    mode: str
    llm_entities: List[str] = field(default_factory=list)
    named: set = field(default_factory=set)


def _named_tokens(query: str) -> set:
    words = re.findall(r"[A-Za-z0-9][\w.&\-']*", query)
    named = set()
    for i, w in enumerate(words):
        if (i > 0 and w[:1].isupper()) or is_acronym(w) or re.search(r"[a-z][A-Z]|\d", w):
            named.update(content_tokens(w))
    return named


def analyze_query(query: str, llm_client=None, use_llm: bool = False) -> QueryAnalysis:
    lowered = query.lower()
    tokens = content_tokens(query, drop_filler=True) or content_tokens(query)
    mode = "local"
    if any(cue in lowered for cue in GLOBAL_CUES):
        mode = "global"
    elif any(cue in lowered for cue in PATH_CUES):
        mode = "path"
    analysis = QueryAnalysis(query, tokens, mode, named=_named_tokens(query))
    if use_llm and llm_client is not None:
        prompt = f"""Analyse this question for a knowledge-graph lookup.
Return JSON: {{"entities": [specific names/terms mentioned or implied], "mode": "local" | "global" | "path"}}
local = facts about specific entities; global = summary/overview/themes; path = how two entities are connected.
Question: {query}"""
        try:
            response = llm_client.chat.completions.create(
                messages=[{"role": "user", "content": prompt}],
                model=os.getenv("ROUTER_MODEL") or os.getenv("GRAPH_EXTRACTION_MODEL") or os.getenv("GENERATION_MODEL", "google/gemini-2.5-flash-lite"),
                temperature=0.0, 
                max_tokens=200,
            )
            data = parse_json_object(response.choices[0].message.content or "")
            ents = [e for e in data.get("entities", []) if isinstance(e, str)][:8]
            analysis.llm_entities = ents
            for e in ents:
                for t in content_tokens(e):
                    analysis.named.add(t)
                    if t not in analysis.tokens:
                        analysis.tokens.append(t)
            if data.get("mode") in ("global", "path"):
                analysis.mode = data["mode"]
        except Exception as e:
            print(f"[Graph Retrieval] LLM query analysis skipped: {e}")
    return analysis


def _entity_named_tokens(name: str) -> set:
    out = set()
    for w in re.findall(r"[A-Za-z0-9][\w.&\-']*", name):
        if w[:1].isupper() or w[:1].isdigit() or is_acronym(w):
            out.update(content_tokens(w))
    return out


def _fuzzy_token_map(tokens: Sequence[str], index: LexiconIndex) -> Dict[str, List[str]]:
    vocab = list(index.df.keys())
    out = {}
    for t in tokens:
        if t in index.df:
            out[t] = [t]
        elif len(t) >= 5 and vocab:
            hits = [m for m, score, _ in process.extract(t, vocab, scorer=fuzz.ratio, limit=3) if score >= 88]
            out[t] = hits
        else:
            out[t] = []
    return out


def link_entities(analysis: QueryAnalysis, index: LexiconIndex) -> List[Dict[str, Any]]:
    """Scores lexicon entities against the query (idf-weighted coverage, phrase/acronym bonuses)."""
    qmap = _fuzzy_token_map(analysis.tokens, index)
    known_q = [t for t, m in qmap.items() if m]
    if not known_q:
        return []
    q_w = sum(index.idf(qmap[t][0]) for t in known_q)
    q_w_all = q_w + sum(0.8 * index.idf_max for t, m in qmap.items() if not m)
    expanded = {}
    for t in known_q:
        for m in qmap[t]:
            expanded[m] = max(expanded.get(m, 0.0), 1.0 if m == t else 0.8)
    q_seq = " " + " ".join(analysis.tokens) + " "
    candidates = set()
    for m in expanded:
        candidates.update(index.inverted.get(m, ()))
    results = []
    for i in candidates:
        ets = index.tokens[i]
        matched = {t for t in ets if t in expanded}
        if not matched:
            continue
        m_w = sum(index.idf(t) * expanded[t] for t in matched)
        e_w = sum(index.idf(t) for t in ets) or 1.0
        cov_e = m_w / e_w
        cov_q = min(1.0, m_w / q_w)
        spec = min(1.0, m_w / (0.6 * index.idf_max))
        score = (0.55 * cov_e + 0.45 * cov_q) * (0.5 + 0.5 * spec)
        bonus = 0.0
        for form in index.forms[i]:
            if len(form) >= 2 and (" " + " ".join(form) + " ") in q_seq:
                bonus = max(bonus, 0.2)
            elif len(form) == 1 and form[0] in expanded and (is_acronym(index.entries[i]["id"]) or
                                                             index.idf(form[0]) >= 0.7 * index.idf_max):
                bonus = max(bonus, 0.1)
        entry = index.entries[i]
        cov_all = m_w / q_w_all if q_w_all else 0.0
        named_match = bool(matched & analysis.named & _entity_named_tokens(entry["id"]))
        strong = bonus > 0 or named_match or cov_all >= 0.45 or len(matched) >= 2
        degree = entry.get("degree") or 0
        name = re.sub(r"^(the|a|an|this|that|these|our|its)\s+", "", entry["id"], flags=re.I)
        if name == name.lower() and not any(c.isdigit() for c in name):
            score *= 0.7 if len(index.forms[i][0]) == 1 else 0.85
        score = score + bonus + 0.03 * math.log1p(degree)
        results.append({"id": entry["id"], "project": entry.get("project"), "score": score,
                        "matched": matched, "degree": degree, "strong": strong})
    results.sort(key=lambda r: (-r["score"], -r["degree"], r["id"]))
    return results


def select_seeds(linked: List[Dict[str, Any]], cfg: GraphRetrievalConfig) -> List[Dict[str, Any]]:
    if not linked:
        return []
    best = linked[0]["score"]
    threshold = max(cfg.min_link_score, 0.35 * best)
    pool = [r for r in linked if r["score"] >= threshold and r.get("strong", True)][:60]
    picked, covered = [], set()
    while pool and len(picked) < cfg.seed_limit:
        def adjusted(r):
            fresh = r["matched"] - covered
            return r["score"] * (1.0 if fresh else 0.6)
        pool.sort(key=lambda r: (-adjusted(r), r["id"]))
        top = pool.pop(0)
        if adjusted(top) < threshold * 0.6:
            break
        picked.append(dict(top, score=adjusted(top)))
        covered |= top["matched"]
    return picked


def _edge_relevance(row: Dict[str, Any], qset: set, index: LexiconIndex, q_w: float) -> float:
    toks = set(relation_tokens(row.get("relation") or "")) | set(content_tokens(row.get("to_id") or ""))
    ev = row.get("evidence") or ""
    if ev:
        toks |= set(content_tokens(ev[:400]))
    hit = toks & qset
    if not hit or q_w <= 0:
        return 0.0
    return min(1.0, sum(index.idf(t) for t in hit) / q_w)


def expand(store, project, seeds, analysis, index, link_lookup, cfg) -> Tuple[Dict[str, float], Dict[str, Dict[str, Any]], Dict[str, str]]:
    """Beam-search expansion over CONNECTED_TO up to cfg.max_hops; returns node scores, scored edges, parent edges."""
    node_score = {s["id"]: s["score"] for s in seeds}
    parent: Dict[str, str] = {}
    edges: Dict[str, Dict[str, Any]] = {}
    qset = set(analysis.tokens)
    q_w = sum(index.idf(t) for t in qset) or 1.0
    frontier = list(node_score)
    expanded = set()
    for hop in range(1, cfg.max_hops + 1):
        if not frontier:
            break
        expanded.update(frontier)
        rows = store.neighbors(frontier, project)
        by_from = defaultdict(list)
        for r in rows:
            by_from[r["from_id"]].append(r)
        nxt: Dict[str, float] = {}
        for from_id, rs in by_from.items():
            base = node_score.get(from_id, 0.0) * (cfg.decay ** (hop - 1))
            scored = []
            for r in rs:
                rel = max(_edge_relevance(r, qset, index, q_w), link_lookup.get(r["to_id"], 0.0))
                weight = float(r.get("weight") or 1.0)
                s = base * (0.3 + 0.7 * min(1.0, rel)) * (0.6 if r.get("inferred") else 1.0)
                s *= 1.0 + 0.15 * math.log1p(max(0.0, weight - 1.0))
                scored.append((s, r))
            scored.sort(key=lambda x: (-x[0], x[1]["rid"]))
            for s, r in scored[:cfg.per_node_edges]:
                prev = edges.get(r["rid"])
                if prev is None or s > prev["score"]:
                    edges[r["rid"]] = dict(r, score=s, hop=hop)
                other = r["to_id"]
                cand = s * 0.9
                if other not in node_score or cand > node_score[other]:
                    if other not in node_score or other not in expanded:
                        node_score[other] = max(node_score.get(other, 0.0), cand)
                        parent.setdefault(other, r["rid"])
                if other not in expanded:
                    nxt[other] = max(nxt.get(other, 0.0), cand)
        frontier = [n for n, sc in sorted(nxt.items(), key=lambda kv: (-kv[1], kv[0])) if sc >= 0.05][:cfg.beam_width]
    return node_score, edges, parent


def _fmt_rel(rel: str) -> str:
    return (rel or "related_to").replace("_", " ")


def _fact_line(e: Dict[str, Any], with_evidence: bool) -> str:
    line = f"{e['source']} -[{_fmt_rel(e.get('relation'))}]-> {e['target']}"
    if e.get("source_doc"):
        line += f" (source: {e['source_doc']})"
    ev = (e.get("evidence") or "").strip()
    if with_evidence and ev and len(ev) <= 300:
        line += f' | evidence: "{ev}"'
    return line


def _norm(values: Dict[Any, float]) -> Dict[Any, float]:
    if not values:
        return {}
    top = max(values.values())
    return {k: (v / top if top > 0 else 0.0) for k, v in values.items()}


def gather_passages(store, project, analysis, edges, node_score, chunk_hits, cfg, reranker=None,
                    document_source=None, limit=None, extra_passages=None) -> List[Dict[str, Any]]:
    """Ranks supporting text (chunks for v2 graphs, distinct edge narratives for legacy graphs)."""
    limit = limit or cfg.passage_limit
    prelim: Dict[str, float] = defaultdict(float)
    meta: Dict[str, Dict[str, Any]] = {}
    top_edges = sorted(edges.values(), key=lambda e: -e["score"])[:80]
    for e in top_edges:
        for cid in e.get("chunk_ids") or []:
            prelim[("c", cid)] += e["score"]
    top_nodes = [n for n, _ in sorted(node_score.items(), key=lambda kv: -kv[1])[:12]]
    for row in store.chunks_for_entities(top_nodes, project):
        prelim[("c", row["chunk_id"])] += 0.5 * sum(node_score.get(e, 0.0) for e in row["entities"])
    seed_best = max(node_score.values()) if node_score else 0.5
    for h in chunk_hits or []:
        prelim[("c", h["chunk_id"])] += max(0.3, seed_best) * h.get("norm", 1.0)
    legacy_rids = [e["rid"] for e in top_edges if e.get("has_text") and not e.get("chunk_ids")]
    texts: Dict[Any, Dict[str, Any]] = {}
    for p in extra_passages or []:
        key = ("v", p["text"])
        prelim[key] += 0.8 * max(0.3, seed_best) * p.get("norm", 1.0)
        texts[key] = {"text": p["text"], "source": p.get("source"), "page_number": p.get("page_number")}
    if legacy_rids:
        for row in store.edge_texts(legacy_rids):
            if not row.get("text"):
                continue
            key = ("t", row["text"])
            prelim[key] += edges[row["rid"]]["score"]
            texts[key] = {"text": row["text"], "source": row.get("source_doc"), "page_number": "Knowledge Graph"}
    if not prelim:
        return []
    shortlist = [k for k, _ in sorted(prelim.items(), key=lambda kv: -kv[1])[:24]]
    for h in chunk_hits or []:
        if ("c", h["chunk_id"]) not in shortlist:
            shortlist.append(("c", h["chunk_id"]))
    for p in extra_passages or []:
        if ("v", p["text"]) not in shortlist:
            shortlist.append(("v", p["text"]))
    chunk_ids = [k[1] for k in shortlist if k[0] == "c"]
    for row in store.chunk_texts(chunk_ids):
        texts[("c", row["chunk_id"])] = {"text": row["text"], "source": row.get("source"),
                                         "page_number": row.get("page_number"), "chunk_type": row.get("chunk_type")}
    shortlist = [k for k in shortlist if k in texts and texts[k]["text"]]
    if document_source:
        scoped = [k for k in shortlist if texts[k].get("source") == document_source]
        shortlist = scoped or shortlist
    if not shortlist:
        return []
    bm = BM25([with_bigrams(content_tokens(texts[k]["text"])) for k in shortlist])
    q_terms = with_bigrams(content_tokens(analysis.text, drop_filler=True))
    bm_norm = _norm({k: bm.score(q_terms, i) for i, k in enumerate(shortlist)})
    lex = {k: 0.5 * bm_norm[k] + 0.5 * bm.coverage(q_terms, i) for i, k in enumerate(shortlist)}
    pn, ln = _norm({k: prelim[k] for k in shortlist}), _norm(lex)
    final = {k: 0.45 * pn[k] + 0.55 * ln[k] for k in shortlist}
    if reranker is not None:
        try:
            scores = reranker.predict([[analysis.text, texts[k]["text"]] for k in shortlist])
            if scores and max(scores) > 0:
                rn = _norm({k: float(s) for k, s in zip(shortlist, scores)})
                final = {k: 0.35 * final[k] + 0.65 * rn[k] for k in shortlist}
        except Exception as e:
            print(f"[Graph Retrieval] Reranker unavailable, using graph+lexical scores: {e}")
    ranked = sorted(shortlist, key=lambda k: -final[k])
    best = final[ranked[0]]
    head = [k[1] for k in ranked[:2] if k[0] == "c" and final[k] >= 0.6 * best]
    if head and hasattr(store, "next_chunks"):
        for row in store.next_chunks(head):
            key = ("c", row["chunk_id"])
            if row.get("text") and ("c", row["next_id"]) not in ranked[:cfg.passage_limit]:
                overlap = _overlap_len(texts[key]["text"], row["text"])
                texts[key] = dict(texts[key], text=texts[key]["text"] + "\n" + row["text"][overlap:])
    out, seen, used = [], set(), 0
    for k in ranked:
        t = texts[k]
        sig = t["text"].strip()[:500]
        if sig in seen or final[k] < cfg.passage_min_relative * best:
            continue
        if out and used + len(t["text"]) > cfg.passage_char_budget:
            continue
        seen.add(sig)
        used += len(t["text"])
        page = t.get("page_number")
        out.append({
            "text": t["text"],
            "metadata": {"source": t.get("source") or "Knowledge Graph", "page_number": page if page not in (None, "") else "Knowledge Graph",
                         "chunk_type": "graph_evidence", "project_name": project},
            "cross_encoder_score": round(float(final[k]), 4),
        })
        if len(out) >= limit:
            break
    return out


def _overlap_len(a: str, b: str, max_check: int = 600) -> int:
    """Length of the longest suffix of `a` that is a prefix of `b` (chunks are produced with overlap)."""
    a_tail = a[-max_check:]
    for size in range(min(len(a_tail), len(b)), 20, -1):
        if a_tail.endswith(b[:size]):
            return size
    return 0


def gather_summaries(store, project, analysis, node_score, cfg) -> List[Dict[str, Any]]:
    rows = store.summaries(project)
    if not rows:
        return []
    bm = BM25([content_tokens(f"{r.get('title', '')} {r['summary']}") for r in rows])
    lex = _norm({i: bm.score(analysis.tokens, i) for i in range(len(rows))})
    rank = _norm({i: float(r.get("rank") or 0) for i, r in enumerate(rows)})
    top_nodes = set(n for n, _ in sorted(node_score.items(), key=lambda kv: -kv[1])[:10])
    ent = {}
    for i, r in enumerate(rows):
        text = f"{r.get('title', '')} {r['summary']}"
        ent[i] = sum(1 for n in top_nodes if n and n in text)
    entn = _norm(ent)
    final = {i: 0.55 * lex.get(i, 0) + 0.25 * entn.get(i, 0) + 0.2 * rank.get(i, 0) for i in range(len(rows))}
    ranked = sorted(final, key=lambda i: -final[i])[:cfg.summary_limit]
    out = []
    for i in ranked:
        r = rows[i]
        kind = r.get("kind")
        out.append({
            "text": r["summary"] if kind == "document" else f"{r.get('title')}: {r['summary']}",
            "metadata": {"source": r["id"] if kind == "document" else "Knowledge Graph community",
                         "page_number": "Document summary" if kind == "document" else "Community summary",
                         "chunk_type": "graph_summary", "project_name": project},
            "cross_encoder_score": round(float(final[i]), 4),
        })
    return out


def _chains(edges: Dict[str, Dict[str, Any]], parent: Dict[str, str], limit: int = 6) -> List[str]:
    lines, seen = [], set()
    for e in sorted((e for e in edges.values() if e.get("hop", 1) >= 2), key=lambda e: -e["score"]):
        prev = edges.get(parent.get(e["from_id"], ""))
        if prev is None:
            continue
        chain = f"{prev['from_id']} -[{_fmt_rel(prev['relation'])}]- {prev['to_id']} -[{_fmt_rel(e['relation'])}]- {e['to_id']}"
        if chain in seen or prev["from_id"] == e["to_id"]:
            continue
        seen.add(chain)
        lines.append(chain)
        if len(lines) >= limit:
            break
    return lines


def _query_coverage(analysis: QueryAnalysis, index: LexiconIndex, text: str) -> float:
    q = set(analysis.tokens)
    total = sum(index.idf(t) for t in q)
    if not total:
        return 0.0
    toks = set(content_tokens(text or ""))
    return sum(index.idf(t) for t in q if t in toks) / total


def _gate_unlinked(store, analysis, index, chunk_hits, extra_passages, cfg):
    """Without any linked entity, keep only passages that clearly match the question (prevents unrelated context)."""
    kept_hits = []
    if chunk_hits:
        texts = {r["chunk_id"]: r["text"] for r in store.chunk_texts([h["chunk_id"] for h in chunk_hits])}
        kept_hits = [h for h in chunk_hits
                     if _query_coverage(analysis, index, texts.get(h["chunk_id"], "")) >= cfg.unlinked_min_coverage]
    kept_extra = [p for p in extra_passages or []
                  if float(p.get("score") or 0.0) >= cfg.vector_min_score
                  or _query_coverage(analysis, index, p.get("text", "")) >= cfg.unlinked_min_coverage]
    return kept_hits, kept_extra


def _merge_seed_passages(store, project, seed_passages, chunk_hits):
    """Maps vector-search passages onto graph (:Chunk) nodes (deterministic ids); unmatched ones stay as raw text."""
    from services.builder_graph import make_chunk_id
    extra = []
    if not seed_passages:
        return chunk_hits, extra
    best = max(float(p.get("score") or 0.0) for p in seed_passages) or 1.0
    ids = [make_chunk_id(project or p.get("project_name") or "", p.get("source") or "unknown", p.get("text") or "")
           for p in seed_passages]
    known = {r["chunk_id"] for r in store.chunk_texts(ids)}
    have = {h["chunk_id"] for h in chunk_hits}
    for p, cid in zip(seed_passages, ids):
        norm = float(p.get("score") or 0.0) / best
        if cid in known:
            if cid in have:
                for h in chunk_hits:
                    if h["chunk_id"] == cid:
                        h["norm"] = max(h.get("norm", 0.0), norm)
            else:
                chunk_hits.append({"chunk_id": cid, "score": norm, "norm": norm})
                have.add(cid)
        elif p.get("text"):
            extra.append(dict(p, norm=norm))
    return chunk_hits, extra


def retrieve_graph_context_with_debug(query: str, llm_client=None, project_name: Optional[str] = "default_project",
                                      store=None, reranker=None, document_source: Optional[str] = None,
                                      config: Optional[GraphRetrievalConfig] = None, seed_passages=None):
    cfg = config or GraphRetrievalConfig()
    started = time.perf_counter()
    if store is None:
        from services.graph_store import get_graph_store
        store = get_graph_store()
        if store is None:
            raise ConnectionError("Could not connect to Neo4j. Please ensure the database is running and the connection parameters are correct.")
    project = project_name or None
    analysis = analyze_query(query, llm_client, cfg.use_llm_query_analysis)
    index = _lexicon_index(store, project)
    debug: Dict[str, Any] = {"mode": analysis.mode, "tokens": analysis.tokens}
    if not index.entries:
        debug["reason"] = "empty_graph"
        return [], debug

    linked = link_entities(analysis, index)
    seeds = select_seeds(linked, cfg)
    link_lookup = {r["id"]: min(1.0, r["score"]) for r in linked[:200]}

    chunk_hits = store.search_chunks(query, project, limit=8)
    if chunk_hits:
        best_hit = max(h["score"] for h in chunk_hits) or 1.0
        for h in chunk_hits:
            h["norm"] = h["score"] / best_hit
    chunk_hits, extra_passages = _merge_seed_passages(store, project, seed_passages, chunk_hits)
    if not seeds and (chunk_hits or extra_passages):
        chunk_hits, extra_passages = _gate_unlinked(store, analysis, index, chunk_hits, extra_passages, cfg)
    if chunk_hits:
        top_hits = sorted(chunk_hits, key=lambda h: -h["norm"])[:4]
        best = max(h["norm"] for h in top_hits) or 1.0
        seed_ids = {s["id"] for s in seeds}
        for row in store.chunk_entities([h["chunk_id"] for h in top_hits]):
            weight = next(h["norm"] for h in top_hits if h["chunk_id"] == row["chunk_id"]) / best
            for eid in row["entities"]:
                if eid not in seed_ids and len(seeds) < cfg.seed_limit + 4:
                    # Allow entities from top vector/fulltext chunks even if not lexically in the query
                    base_link = link_lookup.get(eid, 0.55)
                    seeds.append({
                        "id": eid,
                        "score": 0.65 * weight * base_link,
                        "matched": set(content_tokens(eid)[:2]),
                        "degree": 0,
                    })
                    seed_ids.add(eid)

    if not seeds and analysis.mode == "global":
        hubs = store.top_hubs(project)[:5]
        seeds = [{"id": h["important_entity"], "score": 0.4, "matched": set(), "degree": h["degree_of_connection"]}
                for h in hubs]

    debug["seeds"] = [(s["id"], round(s["score"], 3)) for s in seeds]
    if not seeds and not chunk_hits and not extra_passages:
        debug["reason"] = "no_relevant_entities"
        return [], debug

    node_score, edges, parent = expand(store, project, seeds, analysis, index, link_lookup, cfg) if seeds else ({}, {}, {})

    paths_text = []
    if analysis.mode == "path" or len(seeds) >= 2:
        groups = []
        for s in seeds:
            toks = s["matched"] or set(content_tokens(s["id"])[:2])
            if not toks:
                continue
            for g in groups:
                if toks & g["tokens"]:
                    g["ids"].append(s["id"])
                    g["tokens"] |= toks
                    break
            else:
                groups.append({"ids": [s["id"]], "tokens": set(toks), "score": s["score"]})

        # Check shortest paths across the top distinct entity groups (handles 2+ entities)
        for i in range(min(len(groups), 3)):
            for j in range(i + 1, min(len(groups), 3)):
                a, b = groups[i], groups[j]
                for p in store.shortest_paths(a["ids"][:3], b["ids"][:3], project, cfg.path_max_hops, limit=3):
                    parts = [p["nodes"][0]]
                    for r, nxt in zip(p["rels"], p["nodes"][1:]):
                        arrow = f"-[{_fmt_rel(r['relation'])}]->" if r["source"] != nxt else f"<-[{_fmt_rel(r['relation'])}]-"
                        parts.append(f"{arrow} {nxt}")
                        score = 0.9 * min(a["score"], b["score"])
                        if r["rid"] not in edges or edges[r["rid"]]["score"] < score:
                            edges[r["rid"]] = dict(r, from_id=r["source"], to_id=r["target"], score=score, hop=1)
                    path_str = " ".join(parts)
                    if path_str not in paths_text:
                        paths_text.append(path_str)

    facts, seen, per_node = [], set(), Counter()
    for e in sorted(edges.values(), key=lambda e: (-e["score"], e["rid"])):
        key = (e["source"], e.get("relation"), e["target"])
        if key in seen or per_node[e["from_id"]] >= 10 or e["source"] == e["target"]:
            continue
        if e.get("relation") == ANCHOR_RELATION and e["score"] < 0.5 * (facts[0]["score"] if facts else 1):
            continue
        seen.add(key)
        per_node[e["from_id"]] += 1
        facts.append(e)
        if len(facts) >= cfg.fact_limit:
            break

    results: List[Dict[str, Any]] = []
    if analysis.mode == "global":
        results.extend(gather_summaries(store, project, analysis, node_score, cfg))

    if facts or paths_text:
        top_entities = [n for n, _ in sorted(node_score.items(), key=lambda kv: -kv[1])[:6]]
        lines = [f"Knowledge-graph facts linked to: {', '.join(top_entities)}"]
        if paths_text:
            lines.append("Connection paths:")
            lines.extend(f"  {p}" for p in paths_text)
        lines.append("Facts (subject -[relation]-> object):")
        lines.extend(f"{i}. {_fact_line(e, with_evidence=i <= 12)}" for i, e in enumerate(facts, 1))
        chains = _chains(edges, parent)
        if chains:
            lines.append("Multi-hop chains:")
            lines.extend(f"  {c}" for c in chains)
        results.append({
            "text": "\n".join(lines),
            "metadata": {"source": "Knowledge Graph (Neo4j)", "page_number": "Graph facts", "chunk_type": "graph_facts",
                         "project_name": project},
            "cross_encoder_score": round(float(max((s["score"] for s in seeds), default=0.0)), 4),
        })

    passage_limit = cfg.passage_limit + (1 if analysis.mode == "global" else 0)
    passages = gather_passages(store, project, analysis, edges, node_score, chunk_hits, cfg, reranker,
                               document_source, limit=passage_limit, extra_passages=extra_passages)
    if analysis.mode == "global" and not any(r["metadata"]["chunk_type"] == "graph_summary" for r in results):
        legacy = store.legacy_texts(project, limit=300)
        if legacy:
            bm = BM25([content_tokens(r["text"]) for r in legacy])
            scores = bm.scores(analysis.tokens)
            hubs = [n for n, _ in sorted(node_score.items(), key=lambda kv: -kv[1])[:10]]
            cover = [sum(1 for h in hubs if h in r["text"]) for r in legacy]
            order = sorted(range(len(legacy)), key=lambda i: -(scores[i] + 0.5 * cover[i]))
            have = {p["text"] for p in passages}
            for i in order[:cfg.summary_limit]:
                if legacy[i]["text"] in have:
                    continue
                results.append({"text": legacy[i]["text"],
                                "metadata": {"source": legacy[i].get("source_doc") or "Knowledge Graph",
                                             "page_number": "Summary", "chunk_type": "graph_summary",
                                             "project_name": project},
                                "cross_encoder_score": round(float(scores[i]), 4)})
    results.extend(passages)

    debug.update({"facts": len(facts), "edges": len(edges), "passages": len(passages), "paths": paths_text,
                  "elapsed_ms": round((time.perf_counter() - started) * 1000, 1)})
    facts_item = next((r for r in results if r["metadata"]["chunk_type"] == "graph_facts"), None)
    if facts_item is not None:
        facts_item["metadata"]["graph_stats"] = {k: debug[k] for k in ("mode", "facts", "edges", "elapsed_ms")}
    return results, debug


def retrieve_graph_context(query: str, llm_client=None, project_name: Optional[str] = "default_project",
                           max_retries: int = 2, store=None, reranker=None,
                           document_source: Optional[str] = None,
                           config: Optional[GraphRetrievalConfig] = None,
                           seed_passages: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """
    Multi-hop Graph-RAG retrieval:
      query analysis -> entity linking against the project lexicon (+ chunk fulltext seeds) -> beam-search expansion
      (up to GRAPH_MAX_HOPS) -> optional shortest paths between distinct entities -> ranked facts + evidence passages
      (+ community/document summaries for global questions). Returns [] when nothing relevant is found so the caller
      can fall back to vector retrieval instead of passing unrelated context to the generator.
    """
    results, debug = retrieve_graph_context_with_debug(query, llm_client, project_name, store=store, reranker=reranker,
                                                       document_source=document_source, config=config,
                                                       seed_passages=seed_passages)
    print(f"[Graph Retrieval] mode={debug.get('mode')} seeds={debug.get('seeds', [])[:5]} facts={debug.get('facts', 0)} "
          f"passages={debug.get('passages', 0)} ({debug.get('elapsed_ms', 0)} ms)")
    return results
