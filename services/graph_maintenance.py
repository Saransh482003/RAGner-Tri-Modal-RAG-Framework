import hashlib
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional

from services.builder_graph import refresh_project_analytics
from services.graph_analytics import ANCHOR_RELATION, best_evidence_sentence, MentionMatcher, infer_anchor_edges
from services.graph_normalization import find_text_aliases, name_aliases, resolve_entity_names


def legacy_chunk_id(project: str, source_doc: str, text: str) -> str:
    return hashlib.md5(f"{project}\x1flegacy\x1f{source_doc}\x1f{text}".encode("utf-8")).hexdigest()


def upgrade_project(store, project: str, llm_client=None, merge_duplicates: bool = True,
                    add_anchors: bool = True) -> Dict[str, Any]:
    """
    Idempotently upgrades a project graph built by the original pipeline to the v2 model:
      * distinct CONNECTED_TO.source_text narratives become (:Chunk) nodes (deduplicated provenance),
        edges get chunk_ids + a sentence-level `evidence`, endpoints get MENTIONED_IN links
      * duplicate entities (case/plural/possessive/acronym variants) are merged safely
      * phrase-entities are re-attached to their organisation hubs (repairs the legacy substring-merge damage)
      * schema/indexes are created, entity degree and communities are (re)computed
    """
    store.ensure_schema()
    report: Dict[str, Any] = {"project": project}

    edges = store.project_edges(project)
    texts: Dict[str, Dict[str, Any]] = {}
    edge_rows = []
    for e in edges:
        text = e.get("source_text")
        if not text or e.get("chunk_ids"):
            continue
        doc = e.get("source_doc") or "unknown"
        cid = legacy_chunk_id(project, doc, text)
        texts.setdefault(cid, {"id": cid, "text": text, "project": project, "source": doc,
                               "page_number": "Summary", "chunk_type": "graph_legacy_summary"})
        evidence = e.get("evidence") or best_evidence_sentence(text, e["source"], e["target"], e.get("relation") or "")
        edge_rows.append({"rid": e["rid"], "chunk_ids": [cid], "evidence": evidence})
    per_doc = defaultdict(int)
    chunk_rows = []
    for row in texts.values():
        row["chunk_index"] = per_doc[row["source"]]
        per_doc[row["source"]] += 1
        chunk_rows.append(row)
    store.upsert_chunks(chunk_rows)
    store.set_edge_chunks(edge_rows)
    report["chunks_created"] = len(chunk_rows)
    report["edges_linked"] = len(edge_rows)

    lexicon = store.project_lexicon(project)
    names = [r["id"] for r in lexicon]
    if merge_duplicates and names:
        alias_pairs = []
        for row in chunk_rows:
            alias_pairs.extend(find_text_aliases(row["text"]))
        if not alias_pairs:
            alias_pairs = [p for e in edges if e.get("source_text") for p in find_text_aliases(e["source_text"])]
        mapping, _ = resolve_entity_names(names, existing=names, alias_pairs=alias_pairs)
        merges = [(dup, canon) for dup, canon in mapping.items() if dup != canon and dup in set(names)]
        for dup, canon in merges:
            store.merge_entity(dup, canon, project)
        report["entities_merged"] = merges
        store.invalidate(project)
        lexicon = store.project_lexicon(project)
        names = [r["id"] for r in lexicon]

    all_texts = [r["text"] for r in chunk_rows]
    if not all_texts:
        all_texts = list({r.get("source_text") or "" for r in store.project_edges(project)})
    if add_anchors and names:
        pairs = [p for t in all_texts for p in find_text_aliases(t)]
        alias_map = {r["id"]: list(r.get("aliases") or []) for r in lexicon}
        anchors, anchor_edges = infer_anchor_edges(names, all_texts, aliases=alias_map, alias_pairs=pairs)
        new_entities = [{"id": a, "project": project, "aliases": [x for x in anchors[a] if x != a] + name_aliases(a),
                         "entity_type": None, "description": None} for a in anchors]
        store.upsert_entities(new_entities)
        store.upsert_relations([{"source": a, "target": n, "relation": ANCHOR_RELATION, "project": project,
                                 "chunk_id": None, "source_doc": "inferred", "evidence": "", "inferred": True}
                                for a, n in anchor_edges])
        report["anchors"] = {a: sum(1 for x, _ in anchor_edges if x == a) for a in anchors}
        store.invalidate(project)
        lexicon = store.project_lexicon(project)

    forms = {r["id"]: [r["id"]] + list(r.get("aliases") or []) for r in lexicon}
    endpoint_mentions: Dict[str, Counter] = defaultdict(Counter)
    for e in store.project_edges(project):
        for cid in e.get("chunk_ids") or []:
            endpoint_mentions[cid][e["source"]] += 0
            endpoint_mentions[cid][e["target"]] += 0
    matcher = MentionMatcher(forms)
    mention_rows = []
    for row in chunk_rows or [{"id": cid, "text": ""} for cid in endpoint_mentions]:
        counts = Counter(matcher.find(row.get("text") or ""))
        for name in endpoint_mentions.get(row["id"], {}):
            counts[name] = max(counts.get(name, 0), 1)
        mention_rows.extend({"entity": n, "chunk_id": row["id"], "project": project, "count": int(c)}
                            for n, c in counts.items())
    store.upsert_mentions(mention_rows)
    report["mentions"] = len(mention_rows)

    report["communities"] = refresh_project_analytics(store, project, llm_client)
    stats = store.project_stats(project)
    report.update({f"final_{k}": v for k, v in stats.items()})
    return report


def upgrade_all_projects(store, projects: Optional[List[str]] = None, llm_client=None) -> List[Dict[str, Any]]:
    if projects is None:
        projects = sorted({r.get("project") for r in store.project_lexicon(None) if r.get("project")})
    return [upgrade_project(store, p, llm_client=llm_client) for p in projects]
