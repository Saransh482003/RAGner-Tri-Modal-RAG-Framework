"""
In-process implementation of the GraphStore interface with the same semantics as the Cypher templates in
models/graph_query_templates.py. Used by the offline test-suite/benchmarks (and parity-checked against Neo4j
by tests/test_neo4j_integration.py).
"""
import json
from collections import defaultdict, deque
from typing import Any, Dict, List

from services.graph_normalization import BM25, content_tokens


def _in_project(item_project, project):
    return project is None or item_project == project


class InMemoryGraphStore:
    backend = "memory"

    def __init__(self):
        self.entities: Dict[tuple, Dict[str, Any]] = {}
        self.rels: Dict[str, Dict[str, Any]] = {}
        self.adj: Dict[tuple, set] = defaultdict(set)
        self.chunks: Dict[str, Dict[str, Any]] = {}
        self.mentions: Dict[tuple, Dict[str, int]] = defaultdict(dict)
        self.chunk_mentions: Dict[str, set] = defaultdict(set)
        self.documents: Dict[tuple, Dict[str, Any]] = {}
        self.communities: Dict[str, Dict[str, Any]] = {}
        self.ontology: Dict[str, List[str]] = {}
        self.next_links: set = set()
        self._rid = 0
        self._chunk_index_cache: Dict[Any, Any] = {}
        self.query_log: List[str] = []

    @classmethod
    def from_snapshot(cls, snapshot) -> "InMemoryGraphStore":
        if isinstance(snapshot, str):
            with open(snapshot, encoding="utf-8") as f:
                snapshot = json.load(f)
        store = cls()
        texts = snapshot.get("texts", [])
        for n in snapshot.get("nodes", []):
            props = dict(n)
            store.entities[(props["project"], props["id"])] = props
        for r in snapshot.get("relationships", []):
            props = {k: v for k, v in r.items() if k not in ("source_project", "target_project", "text_ref")}
            if "text_ref" in r:
                props["source_text"] = texts[r["text_ref"]]
            store._add_rel(props)
        for c in snapshot.get("chunks", []):
            store.chunks[c["id"]] = dict(c)
        for m in snapshot.get("mentions", []):
            store.mentions[(m["project"], m["entity"])][m["chunk_id"]] = m.get("count", 1)
            store.chunk_mentions[m["chunk_id"]].add((m["project"], m["entity"]))
        for d in snapshot.get("documents", []):
            store.documents[(d["project"], d["id"])] = dict(d)
        for c in snapshot.get("communities", []):
            store.communities[c["id"]] = dict(c)
        return store

    def to_snapshot(self) -> Dict[str, Any]:
        rels = []
        for rid in sorted(self.rels, key=lambda x: int(x)):
            r = dict(self.rels[rid])
            r["source_project"] = r["target_project"] = r["project"]
            rels.append(r)
        mentions = [{"project": k[0], "entity": k[1], "chunk_id": cid, "count": n}
                    for k, v in self.mentions.items() for cid, n in v.items()]
        return {"format": "ragner-graph-snapshot/1", "texts": [], "nodes": list(self.entities.values()),
                "relationships": rels, "chunks": list(self.chunks.values()), "mentions": mentions,
                "documents": list(self.documents.values()), "communities": list(self.communities.values())}

    def _add_rel(self, props) -> str:
        rid = str(self._rid)
        self._rid += 1
        self.rels[rid] = props
        p = props["project"]
        self.adj[(p, props["source"])].add(rid)
        self.adj[(p, props["target"])].add(rid)
        return rid

    def _del_rel(self, rid):
        r = self.rels.pop(rid)
        self.adj[(r["project"], r["source"])].discard(rid)
        self.adj[(r["project"], r["target"])].discard(rid)

    def _entity_keys(self, ids, project):
        ids = set(ids)
        return [k for k in self.entities if k[1] in ids and _in_project(k[0], project)]

    def ensure_schema(self):
        return None

    def has_index(self, name):
        return True

    def invalidate(self, project=None):
        self._chunk_index_cache.clear()

    def run_template(self, template_id, **params):
        if template_id == "top_hubs":
            return self.top_hubs(params.get("project"))
        raise NotImplementedError(template_id)

    def project_lexicon(self, project):
        self.query_log.append("project_lexicon")
        out = []
        for (p, eid), props in self.entities.items():
            if not _in_project(p, project):
                continue
            out.append({"id": eid, "project": p, "aliases": list(props.get("aliases") or []),
                        "degree": len(self.adj.get((p, eid), ())), "mentions": len(self.mentions.get((p, eid), {}))})
        return out

    def _rel_row(self, rid, from_id=None):
        r = self.rels[rid]
        to_id = r["target"] if from_id == r["source"] else r["source"]
        return {"rid": rid, "from_id": from_id, "to_id": to_id, "source": r["source"], "target": r["target"],
                "relation": r.get("type"), "project": r["project"], "source_doc": r.get("source_doc"),
                "evidence": r.get("evidence") or "", "chunk_ids": list(r.get("chunk_ids") or []),
                "weight": float(r.get("weight") or 1.0), "inferred": bool(r.get("inferred") or False),
                "has_text": r.get("source_text") is not None}

    def neighbors(self, ids, project):
        self.query_log.append("neighbors")
        out = []
        for key in self._entity_keys(ids, project):
            for rid in sorted(self.adj.get(key, ()), key=int):
                r = self.rels[rid]
                if not _in_project(r["project"], project):
                    continue
                out.append(self._rel_row(rid, key[1]))
        return out

    def edge_texts(self, rids):
        self.query_log.append("edge_texts")
        return [{"rid": rid, "text": self.rels[rid].get("source_text"), "source_doc": self.rels[rid].get("source_doc")}
                for rid in rids if rid in self.rels]

    def chunks_for_entities(self, ids, project):
        self.query_log.append("chunks_for_entities")
        agg: Dict[str, Dict[str, Any]] = {}
        for key in self._entity_keys(ids, project):
            for cid, n in self.mentions.get(key, {}).items():
                c = self.chunks.get(cid)
                if c is None or not _in_project(c.get("project"), project):
                    continue
                row = agg.setdefault(cid, {"chunk_id": cid, "entities": [], "mentions": 0})
                if key[1] not in row["entities"]:
                    row["entities"].append(key[1])
                row["mentions"] += n or 1
        return list(agg.values())

    def chunk_texts(self, ids):
        self.query_log.append("chunk_texts")
        out = []
        for cid in ids:
            c = self.chunks.get(cid)
            if c:
                out.append({"chunk_id": cid, "text": c.get("text"), "source": c.get("source"),
                            "page_number": c.get("page_number"), "chunk_index": c.get("chunk_index"),
                            "chunk_type": c.get("chunk_type"), "project": c.get("project")})
        return out

    def next_chunks(self, ids):
        self.query_log.append("next_chunks")
        wanted = set(ids)
        return [{"chunk_id": a, "next_id": b, "text": self.chunks[b].get("text"), "source": self.chunks[b].get("source")}
                for a, b in sorted(self.next_links) if a in wanted and b in self.chunks]

    def chunk_entities(self, ids):
        self.query_log.append("chunk_entities")
        return [{"chunk_id": cid, "entities": sorted({k[1] for k in self.chunk_mentions.get(cid, ())})}
                for cid in ids if self.chunk_mentions.get(cid)]

    def search_chunks(self, query, project, limit=6):
        self.query_log.append("search_chunks")
        hit = self._chunk_index_cache.get(project)
        if hit is None:
            rows = [c for c in self.chunks.values() if _in_project(c.get("project"), project)]
            bm25 = BM25([content_tokens(c.get("text") or "") for c in rows]) if rows else None
            hit = (rows, bm25)
            self._chunk_index_cache[project] = hit
        rows, bm25 = hit
        if not rows:
            return []
        scores = bm25.scores(content_tokens(query, drop_filler=True))
        ranked = sorted(range(len(rows)), key=lambda i: -scores[i])[:limit]
        return [{"chunk_id": rows[i]["id"], "score": scores[i]} for i in ranked if scores[i] > 0]

    def shortest_paths(self, source_ids, target_ids, project, max_hops=4, limit=6):
        self.query_log.append("shortest_paths")
        results = []
        targets = set(self._entity_keys(target_ids, project))
        for src in self._entity_keys(source_ids, project):
            prev = {src: None}
            frontier = deque([(src, 0)])
            while frontier:
                node, depth = frontier.popleft()
                if depth >= max_hops:
                    continue
                for rid in sorted(self.adj.get(node, ()), key=int):
                    r = self.rels[rid]
                    if not _in_project(r["project"], project):
                        continue
                    other = (r["project"], r["target"] if r["source"] == node[1] else r["source"])
                    if other in prev:
                        continue
                    prev[other] = (node, rid)
                    frontier.append((other, depth + 1))
            for tgt in targets:
                if tgt == src or tgt not in prev:
                    continue
                nodes, rels, cur = [tgt[1]], [], tgt
                while prev[cur] is not None:
                    parent, rid = prev[cur]
                    rels.append(self._rel_row(rid, parent[1]))
                    nodes.append(parent[1])
                    cur = parent
                results.append({"nodes": nodes[::-1], "rels": rels[::-1]})
        results.sort(key=lambda p: len(p["rels"]))
        return results[:limit]

    def summaries(self, project):
        self.query_log.append("summaries")
        out = []
        for c in self.communities.values():
            if _in_project(c.get("project"), project) and c.get("summary"):
                out.append({"id": c["id"], "kind": "community", "title": c.get("title") or c["id"],
                            "summary": c["summary"], "rank": c.get("rank", 0), "project": c.get("project")})
        for (p, did), d in self.documents.items():
            if _in_project(p, project) and d.get("summary"):
                out.append({"id": did, "kind": "document", "title": did, "summary": d["summary"],
                            "rank": 0, "project": p})
        return out

    def community_members(self, ids):
        return [{"community_id": cid, "members": list(self.communities[cid].get("members", []))}
                for cid in ids if cid in self.communities]

    def legacy_texts(self, project, limit=300):
        self.query_log.append("legacy_texts")
        seen, out = set(), []
        for rid in sorted(self.rels, key=int):
            r = self.rels[rid]
            if not _in_project(r["project"], project) or r.get("source_text") is None:
                continue
            key = (r["source_text"], r.get("source_doc"))
            if key in seen:
                continue
            seen.add(key)
            out.append({"text": r["source_text"], "source_doc": r.get("source_doc")})
        return out[:limit]

    def top_hubs(self, project):
        counts = defaultdict(int)
        for (p, eid), rids in self.adj.items():
            if not _in_project(p, project) or (p, eid) not in self.entities:
                continue
            n = sum(1 for rid in rids if _in_project(self.rels[rid]["project"], project))
            if n:
                counts[eid] += n
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:15]
        return [{"important_entity": k, "degree_of_connection": v} for k, v in ranked]

    def relation_types(self, project, limit=200):
        counts = defaultdict(int)
        for r in self.rels.values():
            if _in_project(r["project"], project) and r.get("type"):
                counts[r["type"]] += 1
        return [k for k, _ in sorted(counts.items(), key=lambda kv: -kv[1])[:limit]]

    def project_stats(self, project):
        return {"entities": sum(1 for k in self.entities if _in_project(k[0], project)),
                "chunks": sum(1 for c in self.chunks.values() if _in_project(c.get("project"), project)),
                "communities": sum(1 for c in self.communities.values() if _in_project(c.get("project"), project))}

    def project_edges(self, project):
        out = []
        for rid in sorted(self.rels, key=int):
            r = self.rels[rid]
            if r["project"] != project:
                continue
            out.append({"rid": rid, "source": r["source"], "target": r["target"], "relation": r.get("type"),
                        "source_doc": r.get("source_doc"), "evidence": r.get("evidence") or "",
                        "source_text": r.get("source_text"), "chunk_ids": r.get("chunk_ids"),
                        "weight": float(r.get("weight") or 1.0), "inferred": bool(r.get("inferred") or False)})
        return out

    def get_ontology(self, project):
        return list(self.ontology.get(project, []))

    def set_ontology(self, project, relations):
        self.ontology[project] = list(relations)

    def upsert_documents(self, rows):
        for row in rows:
            d = self.documents.setdefault((row["project"], row["id"]), {"id": row["id"], "project": row["project"]})
            if row.get("summary") is not None:
                d["summary"] = row["summary"]

    def upsert_chunks(self, rows):
        for row in rows:
            c = self.chunks.setdefault(row["id"], {"id": row["id"]})
            for k in ("text", "project", "source", "page_number", "chunk_index", "chunk_type"):
                c[k] = row.get(k)
            self.documents.setdefault((row["project"], row["source"]), {"id": row["source"], "project": row["project"]})
        self._chunk_index_cache.clear()

    def link_next_chunks(self, rows):
        for row in rows:
            if row["a"] in self.chunks and row["b"] in self.chunks:
                self.next_links.add((row["a"], row["b"]))

    def upsert_entities(self, rows):
        for row in rows:
            e = self.entities.setdefault((row["project"], row["id"]), {"id": row["id"], "project": row["project"]})
            existing = [a for a in (e.get("aliases") or []) if a not in row.get("aliases", [])]
            e["aliases"] = existing + list(row.get("aliases", []))
            e["alias_text"] = "".join(" " + a for a in e["aliases"])
            if row.get("entity_type") is not None:
                e["entity_type"] = row["entity_type"]
            desc = row.get("description")
            if desc is not None and len(desc) > len(e.get("description") or ""):
                e["description"] = desc

    def upsert_mentions(self, rows):
        for row in rows:
            key = (row["project"], row["entity"])
            if key not in self.entities or row["chunk_id"] not in self.chunks:
                continue
            self.mentions[key][row["chunk_id"]] = row.get("count", 1)
            self.chunk_mentions[row["chunk_id"]].add(key)

    def _find_rel(self, project, source, target, rel_type):
        for rid in self.adj.get((project, source), ()):
            r = self.rels[rid]
            if r["source"] == source and r["target"] == target and r.get("type") == rel_type and r["project"] == project:
                return rid
        return None

    def upsert_relations(self, rows):
        for row in rows:
            p = row["project"]
            if (p, row["source"]) not in self.entities or (p, row["target"]) not in self.entities:
                continue
            rid = self._find_rel(p, row["source"], row["target"], row["relation"])
            if rid is None:
                rid = self._add_rel({"source": row["source"], "target": row["target"], "type": row["relation"],
                                     "project": p})
            r = self.rels[rid]
            chunk_ids = list(r.get("chunk_ids") or [])
            if row.get("chunk_id") is not None and row["chunk_id"] not in chunk_ids:
                chunk_ids.append(row["chunk_id"])
            r["chunk_ids"] = chunk_ids
            docs = list(r.get("source_docs") or [])
            if row["source_doc"] not in docs:
                docs.append(row["source_doc"])
            r["source_docs"] = docs
            r["source_doc"] = r.get("source_doc") or row["source_doc"]
            if not r.get("evidence"):
                r["evidence"] = row.get("evidence")
            if not r.get("source_text"):
                r["source_text"] = row.get("evidence")
            prev = r.get("inferred")
            r["inferred"] = (True if prev is None else prev) and bool(row.get("inferred"))
            r["weight"] = float(len(chunk_ids) or 1) * (0.5 if r["inferred"] else 1.0)

    def set_edge_chunks(self, rows):
        for row in rows:
            r = self.rels.get(row["rid"])
            if r is None:
                continue
            r["chunk_ids"] = list(row["chunk_ids"])
            r["weight"] = r.get("weight") or 1.0
            if not r.get("evidence"):
                r["evidence"] = row.get("evidence")

    def merge_entity(self, dup, canonical, project):
        dkey, ckey = (project, dup), (project, canonical)
        if dkey not in self.entities or ckey not in self.entities or dkey == ckey:
            return
        for rid in sorted(self.adj.get(dkey, set()), key=int):
            r = self.rels.get(rid)
            if r is None:
                continue
            outgoing = r["source"] == dup
            other = r["target"] if outgoing else r["source"]
            self._del_rel(rid)
            if other in (canonical, dup):
                continue
            src, tgt = (canonical, other) if outgoing else (other, canonical)
            nid = self._find_rel(project, src, tgt, r.get("type"))
            if nid is None:
                nid = self._add_rel({"source": src, "target": tgt, "type": r.get("type"), "project": r["project"]})
            n = self.rels[nid]
            ids = list(n.get("chunk_ids") or [])
            n["chunk_ids"] = ids + [x for x in (r.get("chunk_ids") or []) if x not in ids]
            for k in ("source_doc", "source_text", "evidence", "inferred"):
                if n.get(k) is None:
                    n[k] = r.get(k)
            n["weight"] = float(n.get("weight") or 0) + float(r.get("weight") or 1.0)
        for cid, cnt in self.mentions.pop(dkey, {}).items():
            self.mentions[ckey].setdefault(cid, cnt)
            self.chunk_mentions[cid].discard(dkey)
            self.chunk_mentions[cid].add(ckey)
        d = self.entities.pop(dkey)
        c = self.entities[ckey]
        dropped = [dup] + list(d.get("aliases") or [])
        c["aliases"] = [x for x in (c.get("aliases") or []) if x not in dropped] + [dup] + \
                       [x for x in (d.get("aliases") or []) if x != canonical]
        c["alias_text"] = "".join(" " + a for a in c["aliases"])
        self.adj.pop(dkey, None)

    def replace_communities(self, project, rows):
        for cid in [k for k, v in self.communities.items() if v.get("project") == project]:
            del self.communities[cid]
        for row in rows:
            members = [m for m in row.get("members", []) if (row["project"], m) in self.entities]
            self.communities[row["id"]] = {**row, "members": members}

    def update_entity_degree(self, project):
        for (p, eid), e in self.entities.items():
            if p == project:
                e["degree"] = len(self.adj.get((p, eid), ()))

    def delete_project(self, project, batch=5000):
        n = 0
        for key in [k for k in self.entities if k[0] == project]:
            for rid in list(self.adj.get(key, ())):
                if rid in self.rels:
                    self._del_rel(rid)
            self.entities.pop(key)
            self.mentions.pop(key, None)
            n += 1
        for cid in [k for k, v in self.chunks.items() if v.get("project") == project]:
            self.chunks.pop(cid)
            self.chunk_mentions.pop(cid, None)
            n += 1
        for key in [k for k in self.documents if k[0] == project]:
            self.documents.pop(key)
            n += 1
        for cid in [k for k, v in self.communities.items() if v.get("project") == project]:
            self.communities.pop(cid)
            n += 1
        self.ontology.pop(project, None)
        self._chunk_index_cache.clear()
        return n
