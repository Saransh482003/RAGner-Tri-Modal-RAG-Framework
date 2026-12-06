import json
import os
import re
from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from services.graph_normalization import (
    GENERIC_HEADS,
    STOPWORDS,
    anchor_heads,
    clean_name,
    content_tokens,
    is_acronym,
    name_aliases,
    normalize_entity_key,
    tokenize,
)

_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[\"'(\[]?[A-Z0-9$])|\n{2,}|\n(?=[-*\u2022#|])")
ANCHOR_RELATION = "associated_with"


def split_sentences(text: str) -> List[str]:
    parts = [p.strip() for p in _SENT_SPLIT.split(text or "") if p and p.strip()]
    return parts or ([text.strip()] if text and text.strip() else [])


def best_evidence_sentence(text: str, source: str, target: str, relation: str = "", max_len: int = 400) -> str:
    """Picks the sentence of `text` that best supports the (source, relation, target) triple."""
    s_toks, t_toks = set(content_tokens(source)), set(content_tokens(target))
    r_toks = set(content_tokens((relation or "").replace("_", " ")))
    if not s_toks and not t_toks:
        return ""
    best, best_score = "", 0.0
    for sent in split_sentences(text):
        toks = set(content_tokens(sent))
        if not toks:
            continue
        s_cov = len(s_toks & toks) / (len(s_toks) or 1)
        t_cov = len(t_toks & toks) / (len(t_toks) or 1)
        score = s_cov + t_cov + 0.25 * len(r_toks & toks) / (len(r_toks) or 1)
        if s_cov > 0 and t_cov > 0:
            score += 0.5
        if score > best_score:
            best, best_score = sent, score
    if best_score < 0.75:
        return ""
    return best if len(best) <= max_len else best[:max_len].rsplit(" ", 1)[0] + "..."


def detect_communities(nodes: Iterable[str], edges: Iterable[Tuple[str, str, float]], max_iter: int = 20) -> Dict[str, int]:
    """Deterministic weighted label propagation. Returns node -> community index (ordered by size desc)."""
    adj: Dict[str, Dict[str, float]] = defaultdict(dict)
    nodes = list(dict.fromkeys(nodes))
    for s, t, w in edges:
        if s == t:
            continue
        adj[s][t] = adj[s].get(t, 0.0) + float(w or 1.0)
        adj[t][s] = adj[t].get(s, 0.0) + float(w or 1.0)
    order = sorted(nodes, key=lambda n: (-len(adj.get(n, {})), n))
    label = {n: n for n in nodes}
    for _ in range(max_iter):
        changed = False
        for n in order:
            nbrs = adj.get(n)
            if not nbrs:
                continue
            votes: Dict[str, float] = defaultdict(float)
            for m, w in nbrs.items():
                votes[label[m]] += w
            top = max(votes.values())
            choice = min(l for l, v in votes.items() if v == top)
            if label[n] in votes and votes[label[n]] == top:
                choice = label[n]
            if choice != label[n]:
                label[n] = choice
                changed = True
        if not changed:
            break
    groups: Dict[str, List[str]] = defaultdict(list)
    for n, l in label.items():
        groups[l].append(n)
    ranked = sorted(groups.values(), key=lambda g: (-len(g), sorted(g)[0]))
    return {n: i for i, g in enumerate(ranked) for n in g}


def build_community_rows(
    project: str,
    edges: Sequence[Dict[str, Any]],
    llm_client=None,
    min_size: int = 3,
    max_communities: int = 40,
    max_llm_summaries: int = 12,
) -> List[Dict[str, Any]]:
    """Clusters the project graph and produces (:Community) rows with a title/summary per cluster."""
    nodes, triples = [], []
    for e in edges:
        nodes.extend([e["source"], e["target"]])
        triples.append((e["source"], e["target"], e.get("weight") or 1.0))
    if not nodes:
        return []
    membership = detect_communities(nodes, triples)
    degree = Counter()
    for s, t, _ in triples:
        degree[s] += 1
        degree[t] += 1
    groups: Dict[int, List[str]] = defaultdict(list)
    for n, c in membership.items():
        groups[c].append(n)
    rows = []
    for cidx, members in sorted(groups.items()):
        if len(members) < min_size or len(rows) >= max_communities:
            continue
        mset = set(members)
        internal = [e for e in edges if e["source"] in mset and e["target"] in mset]
        internal.sort(key=lambda e: (-(e.get("weight") or 1.0), -(degree[e["source"]] + degree[e["target"]])))
        top_members = sorted(members, key=lambda m: (-degree[m], m))
        title = ", ".join(top_members[:3])
        summary = None
        if llm_client is not None and len(rows) < max_llm_summaries:
            summary = summarize_community_llm(llm_client, top_members, internal)
        if not summary:
            summary = summarize_community_text(top_members, internal)
        weight = sum((e.get("weight") or 1.0) for e in internal)
        rows.append({
            "id": f"{project}::community::{cidx}",
            "project": project,
            "title": title,
            "summary": summary,
            "size": len(members),
            "rank": round(len(members) + weight, 3),
            "members": top_members[:200],
        })
    return rows


def _fact_line(e: Dict[str, Any]) -> str:
    return f"{e['source']} {str(e.get('relation') or e.get('type') or 'related_to').replace('_', ' ')} {e['target']}"


def summarize_community_text(top_members: List[str], internal: List[Dict[str, Any]], max_chars: int = 1500) -> str:
    facts = []
    seen = set()
    for e in internal:
        line = _fact_line(e)
        if line not in seen:
            seen.add(line)
            facts.append(line)
        if len(facts) >= 14:
            break
    evidence = []
    for e in internal:
        ev = (e.get("evidence") or "").strip()
        if ev and ev not in evidence and len(ev) < 400:
            evidence.append(ev)
        if len(evidence) >= 3:
            break
    text = f"Topic cluster centred on {', '.join(top_members[:5])}."
    if facts:
        text += " Key relationships: " + "; ".join(facts) + "."
    if evidence:
        text += " Supporting statements: " + " ".join(evidence)
    return text[:max_chars]


def summarize_community_llm(llm_client, top_members: List[str], internal: List[Dict[str, Any]]) -> Optional[str]:
    facts = "\n".join(f"- {_fact_line(e)}" + (f" (evidence: {e['evidence'][:200]})" if e.get("evidence") else "")
                      for e in internal[:30])
    prompt = f"""You summarise one cluster of a knowledge graph so it can answer broad/summary questions.
Entities (most central first): {', '.join(top_members[:15])}
Facts:
{facts}

Write a factual 3-5 sentence summary of what this cluster says. Keep every specific name, number and metric.
Only use the facts above. Output plain text, no lists or preamble."""
    try:
        response = llm_client.chat.completions.create(
            messages=[{"role": "user", "content": prompt}],
            model=os.getenv("GRAPH_EXTRACTION_MODEL", "google/gemini-2.5-flash"),
            temperature=0.0,
            max_tokens=350,
        )
        text = (response.choices[0].message.content or "").strip()
        return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip() or None
    except Exception as e:
        print(f"[GraphRAG] Community summary failed, using extractive summary: {e}")
        return None


_STANDALONE_WORD = re.compile(r"[A-Za-z0-9][\w.&\-]*(?:['\u2019]s?)?")


class StandaloneCounter:
    """Counts occurrences of a name that are NOT immediately followed by another capitalised word / digit."""

    def __init__(self, texts: Sequence[str]):
        self.texts = texts
        self.single: Counter = Counter()
        for t in texts:
            words = [m.group() for m in _STANDALONE_WORD.finditer(t or "")]
            for i, w in enumerate(words):
                nxt = words[i + 1] if i + 1 < len(words) else ""
                core = re.sub(r"['\u2019]s?$", "", w).rstrip(".")
                if nxt and (nxt[0].isupper() or nxt[0].isdigit() or nxt == "&") and not w.endswith(("'s", "\u2019s", "'", "\u2019")):
                    continue
                self.single[core] += 1

    def count(self, head: str) -> int:
        if " " not in head:
            return self.single.get(head, 0)
        return standalone_count(head, self.texts)


def standalone_count(head: str, texts: Sequence[str]) -> int:
    pattern = re.compile(r"(?<![\w-])" + re.escape(head) + r"(?:['\u2019]s?)?(?![\w-])(?!\s+(?:[A-Z0-9&]|and\s+[A-Z]))")
    return sum(len(pattern.findall(t or "")) for t in texts)


def infer_anchor_edges(
    entity_names: Sequence[str],
    texts: Sequence[str],
    aliases: Optional[Dict[str, Sequence[str]]] = None,
    alias_pairs: Sequence[Tuple[str, str]] = (),
) -> Tuple[Dict[str, List[str]], List[Tuple[str, str]]]:
    """
    Re-attaches descriptive phrase-entities ("Straive's AI-powered omnichannel CX solutions") to the organisation /
    product they belong to ("Straive"). Heads that are known aliases ("MSK", "FDE") resolve to the existing entity.
    Returns ({anchor: [surface forms]}, [(anchor, entity), ...]).
    """
    by_key = {normalize_entity_key(n): n for n in entity_names}
    for name in entity_names:
        for form in name_aliases(name) + list((aliases or {}).get(name, [])):
            by_key.setdefault(normalize_entity_key(form), name)
    for long_form, short in alias_pairs:
        target = by_key.get(normalize_entity_key(long_form))
        if target:
            by_key.setdefault(normalize_entity_key(short), target)
    heads: Dict[str, List[Tuple[str, str, str]]] = defaultdict(list)
    for name in entity_names:
        for h, kind in anchor_heads(name, with_kind=True):
            heads[normalize_entity_key(h)].append((h, kind, name))
    anchors: Dict[str, List[str]] = {}
    edges: List[Tuple[str, str]] = []
    counter = None
    for key, items in heads.items():
        if not key or key in GENERIC_HEADS:
            continue
        surface = Counter(h for h, _, _ in items).most_common(1)[0][0]
        existing = by_key.get(key)
        if not existing:
            if len(surface) < 3 or surface.lower() in STOPWORDS:
                continue
            n_names = len({n for _, _, n in items})
            possessive = any(k == "possessive" for _, k, _ in items)
            if not (possessive or n_names >= 3 or is_acronym(surface)):
                continue
            if counter is None:
                counter = StandaloneCounter(texts)
            standalone = counter.count(surface)
            accepted = (possessive and standalone >= 1) or (n_names >= 3 and standalone >= 2) or \
                       (is_acronym(surface) and standalone >= 2)
            if not accepted:
                continue
        anchor = existing or surface
        anchors[anchor] = sorted({h for h, _, _ in items if h != anchor})
        for _, _, name in items:
            if name != anchor:
                edges.append((anchor, name))
    return anchors, sorted(set(edges))


_CONNECTORS = {"of", "and", "&", "for", "the", "de", "in", "on", "to"}
_COMMON_STARTERS = {
    "this", "the", "our", "we", "it", "these", "those", "in", "for", "with", "by", "as", "at", "an", "a", "its", "their",
    "when", "while", "if", "after", "before", "today", "through", "how", "what", "why", "who", "where", "learn", "read",
    "click", "contact", "get", "see", "explore", "discover", "page", "figure", "table", "source", "note", "all", "each",
    "every", "both", "more", "most", "new", "key", "also", "such", "here", "there", "from", "into", "about", "over",
}
_WORD_RE = re.compile(r"[A-Za-z0-9][\w&.\-'\u2019]*")
_VERBISH = re.compile(r"^[a-z]+(?:s|ed|es|ing)$")


def _is_cap_word(w: str) -> bool:
    core = w.strip(".'\u2019-")
    if not core:
        return False
    if is_acronym(core) or (core[0].isupper() and len(core) > 1):
        return True
    return bool(re.match(r"^[a-z]+[A-Z]", core)) or bool(re.match(r"^[A-Z]\d", core))


def heuristic_mentions(sentence: str) -> List[Tuple[int, str]]:
    words = [(m.start(), m.group()) for m in _WORD_RE.finditer(sentence)]
    out, i = [], 0
    while i < len(words):
        pos, w = words[i]
        if not _is_cap_word(w):
            i += 1
            continue
        run = [w]
        j = i + 1
        while j < len(words):
            gap = sentence[words[j - 1][0] + len(words[j - 1][1]):words[j][0]]
            if gap.strip():
                break
            nw = words[j][1]
            if _is_cap_word(nw) or re.match(r"^\d[\w.]*$", nw) or re.match(r"^[A-Z]$", nw):
                run.append(nw)
                j += 1
            elif nw.lower() in _CONNECTORS and j + 1 < len(words) and _is_cap_word(words[j + 1][1]):
                run.extend([nw, words[j + 1][1]])
                j += 2
            else:
                break
        while run and run[-1].lower() in _CONNECTORS:
            run.pop()
        if not run:
            i = max(j, i + 1)
            continue
        while len(run) > 1 and (run[0].lower() in _COMMON_STARTERS or run[0].lower() in STOPWORDS):
            run.pop(0)
            pos = sentence.find(run[0], pos)
        name = clean_name(" ".join(run[:7]))
        name = re.sub(r"['\u2019]s?$", "", name).strip()
        first_lower = run[0].lower().strip(".")
        single = len(run) == 1
        bad_start = single and (first_lower in _COMMON_STARTERS or first_lower in STOPWORDS)
        generic = single and (first_lower in GENERIC_HEADS)
        plain_sentence_start = i == 0 and single and not is_acronym(name) and not re.search(r"[A-Z].*[A-Z]|\d", name)
        if name and len(name) >= 2 and not bad_start and not generic and not name.isdigit() and not plain_sentence_start:
            out.append((pos, name))
        i = max(j, i + 1)
    return out


def heuristic_extract(text: str, max_pairs_per_sentence: int = 6) -> Dict[str, List[Dict[str, Any]]]:
    """LLM-free extraction: proper-noun/acronym mentions + verb-labelled co-occurrence relations (marked inferred)."""
    entities: Dict[str, Dict[str, Any]] = {}
    relations = []
    for sent in split_sentences(text):
        if len(sent) > 1200:
            sent = sent[:1200]
        mentions = heuristic_mentions(sent)
        seen = []
        for pos, name in mentions:
            if name not in entities:
                entities[name] = {"name": name, "type": None, "description": None}
            if name not in [n for _, n in seen]:
                seen.append((pos, name))
        pairs = []
        for k in range(len(seen) - 1):
            pairs.append((seen[k], seen[k + 1]))
        for k in range(2, len(seen)):
            pairs.append((seen[0], seen[k]))
        for (p1, a), (p2, b) in pairs[:max_pairs_per_sentence]:
            between = sent[p1 + len(a):p2]
            verb = None
            for w in tokenize(between):
                if w in STOPWORDS:
                    continue
                if _VERBISH.match(w) and len(w) > 3:
                    verb = w
                    break
            relations.append({"source": a, "relation": verb or "mentioned_with", "target": b,
                              "evidence": sent[:400], "inferred": True})
    return {"entities": list(entities.values()), "relations": relations}


class MentionMatcher:
    """Token-sequence matcher for known entity names/aliases, indexed by first token for fast chunk scanning."""

    def __init__(self, lexicon: Dict[str, List[str]]):
        self.by_first: Dict[str, List[Tuple[Tuple[str, ...], str]]] = defaultdict(list)
        for canonical, forms in lexicon.items():
            for form in forms:
                ft = tuple(tokenize(form))
                if not ft:
                    continue
                if len(ft) == 1 and ((len(ft[0]) < 4 and not is_acronym(form)) or ft[0] in GENERIC_HEADS):
                    continue
                self.by_first[ft[0]].append((ft, canonical))

    def find(self, text: str, max_hits: int = 60) -> Counter:
        toks = tokenize(text)
        hits = Counter()
        for i, t in enumerate(toks):
            for ft, canonical in self.by_first.get(t, ()):
                if tuple(toks[i:i + len(ft)]) == ft:
                    hits[canonical] += 1
                    if len(hits) >= max_hits:
                        return hits
        return hits


def find_known_mentions(text: str, lexicon: Dict[str, List[str]], max_hits: int = 60) -> Counter:
    """Counts occurrences of known entity names/aliases (token-sequence match) inside `text`."""
    return MentionMatcher(lexicon).find(text, max_hits)


def parse_json_object(raw: str) -> Dict[str, Any]:
    raw = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.DOTALL).strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
    try:
        return json.loads(raw)
    except Exception:
        m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        if m:
            return json.loads(m.group())
        raise
