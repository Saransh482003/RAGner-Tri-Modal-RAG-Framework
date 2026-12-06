import hashlib
import json
import os
import threading
import time as time_module
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from neo4j import GraphDatabase
from dotenv import load_dotenv

from services.graph_analytics import (
    ANCHOR_RELATION,
    best_evidence_sentence,
    build_community_rows,
    MentionMatcher,
    heuristic_extract,
    infer_anchor_edges,
    parse_json_object,
)
from services.graph_normalization import (
    canonical_relation,
    clean_name,
    find_text_aliases,
    name_aliases,
    resolve_entity_names,
)

load_dotenv()

NEO4J_URI = os.getenv("NEO4J_URI", "bolt://localhost:7687")
NEO4J_USER = os.getenv("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "password")

EXTRACTION_WORKERS = int(os.getenv("GRAPH_EXTRACTION_WORKERS", "4"))
CHECKPOINT_DIR = os.getenv("GRAPH_CHECKPOINT_DIR", ".graph_checkpoints")
FALLBACK_ONTOLOGY = ["part_of", "offers", "provides", "uses", "develops", "partners_with", "located_in",
                     "works_at", "leads", "invests_in", "reports", "improves", "includes", "causes", "related_to"]
GRAPH_SOURCE_CHUNK_TYPES = ("text", "table")
MAX_ENTITY_NAME_LEN = 120


def get_chunk_hash(text: str) -> str:
    """Creates a unique ID for a chunk based on its text."""
    return hashlib.md5(text.encode('utf-8')).hexdigest()


def make_chunk_id(project: str, source: str, text: str) -> str:
    return hashlib.md5(f"{project}\x1f{source}\x1f{text}".encode("utf-8")).hexdigest()


def get_neo4j_driver():
    """Initializes and returns a (caller-owned) Neo4j database driver."""
    try:
        print("🔄 Connecting to Neo4j Aura!!")
        driver = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))
        driver.verify_connectivity()
        print("✅ Connected to Neo4j Aura!!")
        return driver
    except Exception as e:
        print(f"Failed to connect to Neo4j. Is the database docker running? Error: {e}")
        return None


def _llm_json(llm_client, prompt: str, max_retries: int = 3, max_tokens: Optional[int] = None) -> Optional[Dict[str, Any]]:
    model = os.getenv("GRAPH_EXTRACTION_MODEL") or os.getenv("GENERATION_MODEL", "google/gemini-3.1-flash-lite")
    use_json_mode = True

    for attempt in range(max_retries):
        try:
            kwargs = dict(
                messages=[{"role": "user", "content": prompt}],
                model=model,
                temperature=0.0,
            )
            if use_json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            if max_tokens:
                kwargs["max_tokens"] = max_tokens

            response = llm_client.chat.completions.create(**kwargs)
            return parse_json_object(response.choices[0].message.content or "")
        except Exception as e:
            error_msg = str(e).lower()
            if "rate limit" in error_msg or "429" in error_msg:
                wait_time = 10 * (attempt + 1)
                print(f"[GraphRAG] Rate limit hit! Sleeping for {wait_time}s...")
                time_module.sleep(wait_time)
            elif use_json_mode and ("response_format" in error_msg or "400" in error_msg):
                print(f"[GraphRAG] Model {model} rejected json_object mode; retrying with raw JSON parsing.")
                use_json_mode = False
                continue
            elif attempt + 1 < max_retries and isinstance(e, (ValueError, json.JSONDecodeError)):
                continue
            else:
                print(f"[GraphRAG] LLM call failed: {e}")
                return None
    return None


def generate_domain_ontology(llm_client, document_summary: str) -> List[str]:
    """
    Analyzes the document summary to generate a custom relationship schema.
    This prevents the graph from shattering into millions of synonyms.
    """
    print("Generating custom relationship schema (Ontology)...")
    prompt = f"""You are an expert Ontology Architect.
Read the following document summary and define the 20 most important, distinct types of relationships (predicates) that exist between entities in this domain.

CRITICAL INSTRUCTIONS:
- Return ONLY a JSON object with a single key 'relations' containing a list of at most 20 strings.
- Relationships must be concise (1-3 words), reusable across documents, and snake_case (e.g., "owns", "competitor_of", "causes", "has_revenue").
- Cover both structural relations (part_of, offers, works_at) and quantitative ones (has_metric, reports_growth) if relevant.

Document Summary:
{document_summary[:6000]}
"""
    if llm_client is None:
        return list(FALLBACK_ONTOLOGY)
    data = _llm_json(llm_client, prompt, max_retries=2)
    relations = [canonical_relation(r) for r in (data or {}).get("relations", []) if isinstance(r, str)]
    relations = list(dict.fromkeys(r for r in relations if r))
    if not relations:
        print("Ontology generation failed, using fallback ontology.")
        return list(FALLBACK_ONTOLOGY)
    print(f"Generated Ontology: {relations[:5]}")
    return relations


EXTRACTION_PROMPT = """You are a knowledge-graph extraction engine for a question-answering system.
Document: {document}
Known entities in this project (reuse these EXACT names when the text refers to the same thing): {known}
Preferred relation types (use one when it fits; otherwise use a short snake_case verb phrase): {ontology}

Extract from the text below:
1. "entities": every specific thing a user could ask about: organisations, people, products, platforms, programs,
   modules, technologies, metrics, amounts, dates, locations, events, roles.
   Fields: "name" (short canonical noun phrase, max 6 words, no possessives, no pronouns, prefer the full name and put
   abbreviations in "aliases"), "type" (Organization|Person|Product|Program|Technology|Metric|Concept|Location|Event|Other),
   "description" (one sentence with the key facts about it from the text, keep numbers), "aliases" (list of strings).
2. "relations": atomic factual statements between two extracted entities.
   Fields: "source", "relation", "target", "evidence" (the exact sentence or clause from the text that states it).
   Keep quantities in the target or evidence, e.g. {{"source": "Triomics", "relation": "raised", "target": "$22 million Series B"}}.

RULES: relation endpoints must be names from "entities". Never output pronouns. Prefer many precise relations over
vague ones. If nothing is extractable return {{"entities": [], "relations": []}}.
Return ONLY JSON: {{"entities": [...], "relations": [...]}}

Text:
\"\"\"{text}\"\"\"
"""


def extract_graph_elements(llm_client, text: str, ontology: List[str], known_entities: Optional[List[str]] = None,
                           document: str = "unknown", max_retries: int = 3) -> Optional[Dict[str, Any]]:
    """LLM extraction of entities + evidence-backed relations. Returns None when the LLM is unavailable/fails."""
    if llm_client is None:
        return None
    prompt = EXTRACTION_PROMPT.format(
        document=document,
        known=", ".join((known_entities or [])[:60]) or "none yet",
        ontology=", ".join(ontology),
        text=text[:8000],
    )
    data = _llm_json(llm_client, prompt, max_retries=max_retries)
    if data is None:
        return None
    entities = data.get("entities") or []
    relations = data.get("relations") or data.get("triplets") or []
    out_entities, out_relations = [], []
    for e in entities:
        if isinstance(e, str):
            e = {"name": e}
        if not isinstance(e, dict):
            continue
        name = clean_name(e.get("name") or e.get("id") or "")
        if name and len(name) <= MAX_ENTITY_NAME_LEN:
            aliases = [clean_name(a) for a in (e.get("aliases") or []) if isinstance(a, str) and clean_name(a)]
            out_entities.append({"name": name, "type": e.get("type"), "description": e.get("description"),
                                 "aliases": aliases})
    for r in relations:
        if not isinstance(r, dict):
            continue
        src = clean_name(r.get("source") or r.get("subject") or "")
        tgt = clean_name(r.get("target") or r.get("object") or "")
        rel = r.get("relation") or r.get("relationship") or r.get("predicate") or "related_to"
        if src and tgt and len(src) <= MAX_ENTITY_NAME_LEN and len(tgt) <= MAX_ENTITY_NAME_LEN:
            out_relations.append({"source": src, "relation": str(rel), "target": tgt,
                                  "evidence": clean_name(r.get("evidence") or "")[:500], "inferred": False})
    return {"entities": out_entities, "relations": out_relations}


def extract_triplets(llm_client, text: str, ontology: List[str], max_retries: int = 3) -> List[Dict[str, str]]:
    """Backward-compatible wrapper returning [{"source", "relation", "target"}] triplets."""
    result = extract_graph_elements(llm_client, text, ontology, max_retries=max_retries)
    if result is None:
        return []
    return [{"source": r["source"], "relation": canonical_relation(r["relation"], ontology), "target": r["target"]}
            for r in result["relations"]]


def resolve_entities(triplets: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """
    Canonicalises entity names inside triplets with the safe resolver (exact-normalised, alias/acronym and
    high-threshold fuzzy merges with identical numbers; no substring merging).
    """
    print("Running Entity Canonicalization...")
    names = []
    for t in triplets:
        names.extend([t.get("source", ""), t.get("target", "")])
    mapping, _ = resolve_entity_names(names)
    normalized_triplets = []
    for t in triplets:
        src = clean_name(t.get("source", ""))
        rel = t.get("relation", t.get("relationship", "related_to"))
        trg = clean_name(t.get("target", ""))
        if not src or not trg or not str(rel).strip():
            continue
        normalized_triplet = t.copy()
        normalized_triplet["source"] = mapping.get(src, src)
        normalized_triplet["relation"] = canonical_relation(rel)
        normalized_triplet["target"] = mapping.get(trg, trg)
        if normalized_triplet["source"] != normalized_triplet["target"]:
            normalized_triplets.append(normalized_triplet)
    return normalized_triplets


class _Checkpoint:
    """Resumable cache of LLM extractions (keyed by chunk id), flushed every `flush_every` updates."""

    def __init__(self, project: str, document: str, flush_every: int = 10):
        os.makedirs(CHECKPOINT_DIR, exist_ok=True)
        key = hashlib.md5(f"{project}|{document}".encode("utf-8")).hexdigest()
        self.path = os.path.join(CHECKPOINT_DIR, f"graph_checkpoint_{key}.json")
        self.lock = threading.Lock()
        self.flush_every = flush_every
        self.pending = 0
        self.data: Dict[str, Any] = {}
        if os.path.exists(self.path):
            try:
                with open(self.path, "r") as f:
                    self.data = json.load(f)
                print(f"[Checkpoint] Resuming with {len(self.data)} previously extracted chunks.")
            except Exception:
                self.data = {}

    def get(self, key):
        return self.data.get(key)

    def put(self, key, value):
        with self.lock:
            self.data[key] = value
            self.pending += 1
            if self.pending >= self.flush_every:
                self._flush()

    def _flush(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f)
        os.replace(tmp, self.path)
        self.pending = 0

    def flush(self):
        with self.lock:
            if self.pending:
                self._flush()

    def clear(self):
        if os.path.exists(self.path):
            os.remove(self.path)


def ensure_project_ontology(store, llm_client, project: str, seed_text: str) -> List[str]:
    """One ontology per project (persisted in Neo4j) so all documents share the same predicate vocabulary."""
    ontology = store.get_ontology(project)
    if ontology:
        return ontology
    ontology = generate_domain_ontology(llm_client, seed_text) if seed_text else list(FALLBACK_ONTOLOGY)
    store.set_ontology(project, ontology)
    return ontology


def _chunk_type(c: Dict[str, Any]) -> str:
    return (c.get("metadata") or {}).get("chunk_type") or "text"


def refresh_project_analytics(store, project: str, llm_client=None):
    """Recomputes entity degree and the community layer used for global/summary questions."""
    edges = store.project_edges(project)
    rows = build_community_rows(project, edges, llm_client=llm_client)
    store.replace_communities(project, rows)
    store.update_entity_degree(project)
    store.invalidate(project)
    return len(rows)


def build_knowledge_graph(chunks: List[Dict[str, Any]], llm_client, document_name: Optional[str] = None,
                          project_name: str = "default_project", store=None, use_llm: bool = True,
                          refresh_analytics: bool = True) -> Optional[Dict[str, int]]:
    """
    Graph ingestion pipeline (v2):
      1. every base chunk (text/table) + RAPTOR summaries become (:Chunk) nodes linked to their (:Document)
      2. entities and evidence-backed relations are extracted per chunk (LLM, heuristic fallback), in parallel
      3. names are resolved project-wide against the existing graph (safe merges + alias/acronym detection)
      4. orphan phrase-entities are anchored to their organisation/product hub
      5. everything is written with batched UNWIND queries; communities are refreshed for global questions
    """
    if store is None:
        from services.graph_store import get_graph_store
        store = get_graph_store()
    if store is None:
        print("[GraphRAG] Neo4j unavailable, skipping graph build.")
        return None
    if not chunks:
        return None
    store.ensure_schema()
    llm = llm_client if use_llm else None

    base = [c for c in chunks if _chunk_type(c) in GRAPH_SOURCE_CHUNK_TYPES and (c.get("text") or "").strip()]
    summaries = [c for c in chunks if "summary" in _chunk_type(c) and (c.get("text") or "").strip()]
    sources = base + summaries if base else summaries
    if not sources:
        sources = [c for c in chunks if (c.get("text") or "").strip()]

    roots = [c["text"] for c in summaries if _chunk_type(c) == "raptor_root_summary"]
    seed_text = roots[0] if roots else " ".join(c["text"] for c in sources[:4])
    ontology = ensure_project_ontology(store, llm, project_name, seed_text)

    lexicon = store.project_lexicon(project_name)
    existing_names = [row["id"] for row in lexicon]
    known_for_prompt = [row["id"] for row in sorted(lexicon, key=lambda r: -(r.get("degree") or 0))[:60]]

    chunk_rows, per_doc_index = [], defaultdict(int)
    for c in sources:
        meta = c.get("metadata") or {}
        source = meta.get("source") or document_name or "unknown"
        cid = make_chunk_id(project_name, source, c["text"])
        chunk_rows.append({"id": cid, "text": c["text"], "project": project_name, "source": source,
                           "page_number": str(meta.get("page_number", "")), "chunk_index": per_doc_index[source],
                           "chunk_type": _chunk_type(c)})
        per_doc_index[source] += 1
    chunk_rows = list({r["id"]: r for r in chunk_rows}.values())

    checkpoint = _Checkpoint(project_name, document_name or "global")

    def work(row):
        cached = checkpoint.get(row["id"])
        if cached is not None:
            return row["id"], cached
        result = extract_graph_elements(llm, row["text"], ontology, known_for_prompt, document=row["source"])
        if result is None:
            result = heuristic_extract(row["text"])
            result["mode"] = "heuristic"
        else:
            result["mode"] = "llm"
            checkpoint.put(row["id"], result)
        return row["id"], result

    print(f"[GraphRAG] Extracting from {len(chunk_rows)} chunks (workers={EXTRACTION_WORKERS}, llm={'on' if llm else 'off'})...")
    with ThreadPoolExecutor(max_workers=max(1, EXTRACTION_WORKERS if llm else 1)) as pool:
        extracted = dict(pool.map(work, chunk_rows))
    checkpoint.flush()

    raw_names, alias_pairs, types, descriptions = [], [], {}, {}
    for row in chunk_rows:
        res = extracted.get(row["id"]) or {}
        alias_pairs.extend(find_text_aliases(row["text"]))
        for e in res.get("entities", []):
            raw_names.append(e["name"])
            for a in e.get("aliases") or []:
                alias_pairs.append((e["name"], a))
            if e.get("type"):
                types.setdefault(e["name"], e["type"])
            if e.get("description"):
                if len(e["description"]) > len(descriptions.get(e["name"], "")):
                    descriptions[e["name"]] = e["description"]
        for r in res.get("relations", []):
            raw_names.extend([r["source"], r["target"]])

    mapping, aliases = resolve_entity_names(raw_names, existing=existing_names, alias_pairs=alias_pairs)
    canonical_new = sorted({mapping[clean_name(n)] for n in raw_names if clean_name(n)} - set(existing_names))
    all_names = sorted(set(existing_names) | set(canonical_new))

    known_aliases = {row["id"]: list(row.get("aliases") or []) for row in lexicon}
    for canon, als in aliases.items():
        known_aliases.setdefault(canon, []).extend(als)
    anchors, anchor_edges = infer_anchor_edges(all_names, [r["text"] for r in chunk_rows], aliases=known_aliases,
                                               alias_pairs=alias_pairs)
    for anchor in anchors:
        if anchor not in all_names:
            all_names.append(anchor)
            canonical_new.append(anchor)

    reverse = defaultdict(list)
    for raw, canon in mapping.items():
        reverse[canon].append(raw)
    entity_rows = {}
    for name in set(canonical_new) | {mapping[clean_name(n)] for n in raw_names if clean_name(n)}:
        als = list(dict.fromkeys(aliases.get(name, []) + anchors.get(name, []) + name_aliases(name)))
        src_names = reverse.get(name, [name])
        etype = next((types[n] for n in src_names if n in types), None)
        desc = max((descriptions.get(n, "") for n in src_names), key=len, default="") or None
        entity_rows[name] = {"id": name, "project": project_name, "aliases": [a for a in als if a != name],
                             "entity_type": etype, "description": desc}

    lexicon_forms = {name: [name] + entity_rows.get(name, {}).get("aliases", []) for name in all_names}
    for row in lexicon:
        lexicon_forms.setdefault(row["id"], [row["id"]] + list(row.get("aliases") or []))

    matcher = MentionMatcher(lexicon_forms)
    mention_rows, relation_rows = [], []
    for row in chunk_rows:
        res = extracted.get(row["id"]) or {}
        counts = Counter(matcher.find(row["text"]))
        for e in res.get("entities", []):
            canon = mapping.get(clean_name(e["name"]))
            if canon:
                counts[canon] = max(counts.get(canon, 0), 1)
        for r in res.get("relations", []):
            s = mapping.get(clean_name(r["source"]))
            t = mapping.get(clean_name(r["target"]))
            if not s or not t or s == t:
                continue
            counts[s] = max(counts.get(s, 0), 1)
            counts[t] = max(counts.get(t, 0), 1)
            rel = canonical_relation(r["relation"], ontology)
            evidence = r.get("evidence") or best_evidence_sentence(row["text"], s, t, rel)
            relation_rows.append({"source": s, "target": t, "relation": rel, "project": project_name,
                                  "chunk_id": row["id"], "source_doc": row["source"], "evidence": evidence or "",
                                  "inferred": bool(r.get("inferred"))})
        for name, n in counts.items():
            mention_rows.append({"entity": name, "chunk_id": row["id"], "project": project_name, "count": int(n)})

    for anchor, name in anchor_edges:
        if anchor == name:
            continue
        relation_rows.append({"source": anchor, "target": name, "relation": ANCHOR_RELATION, "project": project_name,
                              "chunk_id": None, "source_doc": document_name or "inferred", "evidence": "",
                              "inferred": True})

    doc_rows = {}
    for row in chunk_rows:
        doc_rows.setdefault(row["source"], {"id": row["source"], "project": project_name, "summary": None})
    for c in summaries:
        if _chunk_type(c) == "raptor_root_summary":
            src = (c.get("metadata") or {}).get("source") or document_name or "unknown"
            doc_rows.setdefault(src, {"id": src, "project": project_name, "summary": None})["summary"] = c["text"]

    next_rows = []
    ordered = sorted((r for r in chunk_rows if r["chunk_type"] in GRAPH_SOURCE_CHUNK_TYPES),
                     key=lambda r: (r["source"], r["chunk_index"]))
    for a, b in zip(ordered, ordered[1:]):
        if a["source"] == b["source"]:
            next_rows.append({"a": a["id"], "b": b["id"]})

    print(f"[GraphRAG] Writing {len(entity_rows)} entities, {len(relation_rows)} relations, {len(chunk_rows)} chunks, "
          f"{len(mention_rows)} mentions for project '{project_name}'...")
    store.upsert_documents(list(doc_rows.values()))
    store.upsert_chunks(chunk_rows)
    store.link_next_chunks(next_rows)
    store.upsert_entities(list(entity_rows.values()))
    store.upsert_mentions(mention_rows)
    store.upsert_relations(relation_rows)
    store.invalidate(project_name)

    communities = refresh_project_analytics(store, project_name, llm) if refresh_analytics else 0
    checkpoint.clear()
    stats = {"chunks": len(chunk_rows), "entities": len(entity_rows), "relations": len(relation_rows),
             "mentions": len(mention_rows), "communities": communities,
             "llm_chunks": sum(1 for v in extracted.values() if v.get("mode") == "llm")}
    
    heuristic_chunks = len(chunk_rows) - stats["llm_chunks"]
    if heuristic_chunks > 0:
        print(f"[GraphRAG WARNING] {heuristic_chunks}/{len(chunk_rows)} chunks fell back to heuristic extraction!")
    print(f"Graph successfully built in Neo4j! {stats}")
    return stats
