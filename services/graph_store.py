import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Sequence

from dotenv import load_dotenv

from models.graph_query_templates import GRAPH_QUERIES, GRAPH_TEMPLATES, SCHEMA_STATEMENTS
from services.graph_normalization import BM25, content_tokens

load_dotenv()

_LUCENE_SPECIAL = re.compile(r'([+\-!(){}\[\]^"~*?:\\/]|&&|\|\|)')
LEXICON_TTL_SECONDS = float(os.getenv("GRAPH_LEXICON_TTL", "300"))
WRITE_BATCH_SIZE = int(os.getenv("GRAPH_WRITE_BATCH", "500"))

_driver_lock = threading.Lock()
_shared_driver = None


def get_shared_driver():
    """Process-wide Neo4j driver (connection pool). Created lazily, re-created if it was closed."""
    global _shared_driver
    with _driver_lock:
        if _shared_driver is not None:
            return _shared_driver
        from neo4j import GraphDatabase
        uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
        user = os.getenv("NEO4J_USER", "neo4j")
        password = os.getenv("NEO4J_PASSWORD", "password")
        try:
            driver = GraphDatabase.driver(uri, auth=(user, password), max_connection_lifetime=1800)
            driver.verify_connectivity()
            _shared_driver = driver
            return driver
        except Exception as e:
            print(f"[GraphStore] Failed to connect to Neo4j at {uri}: {e}")
            return None


def close_shared_driver():
    global _shared_driver
    with _driver_lock:
        if _shared_driver is not None:
            try:
                _shared_driver.close()
            finally:
                _shared_driver = None


def lucene_query(text: str, max_terms: int = 24) -> str:
    terms = []
    for tok in content_tokens(text, drop_filler=True):
        tok = re.sub(r"[^a-z0-9]", "", tok)
        if len(tok) >= 2 and tok not in terms:
            terms.append(tok)
    terms = terms[:max_terms]
    return " OR ".join(_LUCENE_SPECIAL.sub(r"\\\1", t) for t in terms)


class Neo4jGraphStore:
    """Executes the parameterised Cypher templates. All methods return plain dicts/lists."""

    backend = "neo4j"

    def __init__(self, driver=None, database: Optional[str] = None):
        self.driver = driver or get_shared_driver()
        if self.driver is None:
            raise ConnectionError("Could not connect to Neo4j.")
        self.database = database or os.getenv("NEO4J_DATABASE") or None
        self._lexicon_cache: Dict[Any, Any] = {}
        self._chunk_cache: Dict[Any, Any] = {}
        self._indexes: Optional[Dict[str, str]] = None
        self._lock = threading.Lock()

    def run(self, cypher: str, **params) -> List[Dict[str, Any]]:
        records, _, _ = self.driver.execute_query(cypher, parameters_=params, database_=self.database)
        return [r.data() for r in records]

    def q(self, key: str, **params) -> List[Dict[str, Any]]:
        return self.run(GRAPH_QUERIES[key], **params)

    def run_template(self, template_id: str, **params) -> List[Dict[str, Any]]:
        spec = GRAPH_TEMPLATES[template_id]
        missing = [p for p in spec["required_params"] if not params.get(p)]
        if missing:
            raise ValueError(f"Template '{template_id}' missing params: {missing}")
        params.setdefault("project", None)
        return self.run(spec["cypher"], **params)

    def ensure_schema(self):
        for stmt in SCHEMA_STATEMENTS:
            try:
                self.run(stmt)
            except Exception as e:
                print(f"[GraphStore] Schema statement skipped ({stmt[:60]}...): {e}")
        self._indexes = None

    def online_indexes(self) -> Dict[str, str]:
        if self._indexes is None:
            try:
                self._indexes = {r["name"]: r["state"] for r in self.q("list_indexes")}
            except Exception:
                self._indexes = {}
        return self._indexes

    def has_index(self, name: str) -> bool:
        return self.online_indexes().get(name) == "ONLINE"

    def invalidate(self, project: Optional[str] = None):
        with self._lock:
            for cache in (self._lexicon_cache, self._chunk_cache):
                for key in list(cache):
                    if project is None or key == project or key is None:
                        cache.pop(key, None)
            self._indexes = None

    def project_lexicon(self, project: Optional[str]) -> List[Dict[str, Any]]:
        now = time.time()
        hit = self._lexicon_cache.get(project)
        if hit and now - hit[0] < LEXICON_TTL_SECONDS:
            return hit[1]
        rows = self.q("project_lexicon", project=project)
        with self._lock:
            self._lexicon_cache[project] = (now, rows)
        return rows

    def neighbors(self, ids: Sequence[str], project: Optional[str]) -> List[Dict[str, Any]]:
        if not ids:
            return []
        return self.q("neighbors", ids=list(ids), project=project)

    def edge_texts(self, rids: Sequence[str]) -> List[Dict[str, Any]]:
        return self.q("edge_texts", rids=list(rids)) if rids else []

    def chunks_for_entities(self, ids: Sequence[str], project: Optional[str]) -> List[Dict[str, Any]]:
        return self.q("chunks_for_entities", ids=list(ids), project=project) if ids else []

    def chunk_texts(self, ids: Sequence[str]) -> List[Dict[str, Any]]:
        return self.q("chunk_texts", ids=list(ids)) if ids else []

    def next_chunks(self, ids: Sequence[str]) -> List[Dict[str, Any]]:
        return self.q("next_chunks", ids=list(ids)) if ids else []

    def chunk_entities(self, ids: Sequence[str]) -> List[Dict[str, Any]]:
        return self.q("chunk_entities", ids=list(ids)) if ids else []

    def search_chunks(self, query: str, project: Optional[str], limit: int = 6) -> List[Dict[str, Any]]:
        lq = lucene_query(query)
        if not lq:
            return []
        if self.has_index("chunk_search"):
            try:
                return self.q("chunk_fulltext", query=lq, project=project, limit=limit)
            except Exception as e:
                print(f"[GraphStore] Fulltext search failed, using in-process BM25: {e}")
        now = time.time()
        hit = self._chunk_cache.get(project)
        if not hit or now - hit[0] >= LEXICON_TTL_SECONDS:
            rows = self.q("project_chunks", project=project)
            bm25 = BM25([content_tokens(r["text"] or "") for r in rows]) if rows else None
            hit = (now, rows, bm25)
            with self._lock:
                self._chunk_cache[project] = hit
        _, rows, bm25 = hit
        if not rows:
            return []
        scores = bm25.scores(content_tokens(query, drop_filler=True))
        ranked = sorted(range(len(rows)), key=lambda i: -scores[i])[:limit]
        return [{"chunk_id": rows[i]["chunk_id"], "score": scores[i]} for i in ranked if scores[i] > 0]

    def shortest_paths(self, source_ids, target_ids, project, max_hops: int = 4, limit: int = 6):
        if not source_ids or not target_ids:
            return []
        hops = max(1, min(int(max_hops), 6))
        return self.run(GRAPH_QUERIES["shortest_paths"].format(max_hops=hops), source_ids=list(source_ids),
                        target_ids=list(target_ids), project=project, limit=limit)

    def summaries(self, project: Optional[str]) -> List[Dict[str, Any]]:
        return self.q("summaries", project=project)

    def community_members(self, ids: Sequence[str]) -> List[Dict[str, Any]]:
        return self.q("community_members", ids=list(ids)) if ids else []

    def legacy_texts(self, project: Optional[str], limit: int = 300) -> List[Dict[str, Any]]:
        return self.q("legacy_texts", project=project, limit=limit)

    def top_hubs(self, project: Optional[str]) -> List[Dict[str, Any]]:
        return self.run_template("top_hubs", project=project)

    def relation_types(self, project: Optional[str], limit: int = 200) -> List[str]:
        return [r["relation"] for r in self.q("relation_types", project=project, limit=limit) if r["relation"]]

    def project_stats(self, project: Optional[str]) -> Dict[str, int]:
        rows = self.q("project_stats", project=project)
        return rows[0] if rows else {"entities": 0, "chunks": 0, "communities": 0}

    def project_edges(self, project: str) -> List[Dict[str, Any]]:
        return self.q("project_edges", project=project)

    def get_ontology(self, project: str) -> List[str]:
        rows = self.q("get_ontology", project=project)
        return list(rows[0]["relations"] or []) if rows else []

    def set_ontology(self, project: str, relations: Sequence[str]):
        self.q("set_ontology", project=project, relations=list(relations))

    def _batched(self, key: str, rows: List[Dict[str, Any]]):
        for i in range(0, len(rows), WRITE_BATCH_SIZE):
            self.q(key, rows=rows[i:i + WRITE_BATCH_SIZE])

    def upsert_documents(self, rows):
        self._batched("upsert_documents", rows)

    def upsert_chunks(self, rows):
        self._batched("upsert_chunks", rows)

    def link_next_chunks(self, rows):
        self._batched("link_next_chunks", rows)

    def upsert_entities(self, rows):
        self._batched("upsert_entities", rows)

    def upsert_mentions(self, rows):
        self._batched("upsert_mentions", rows)

    def upsert_relations(self, rows):
        self._batched("upsert_relations", rows)

    def set_edge_chunks(self, rows):
        self._batched("set_edge_chunks", rows)

    def merge_entity(self, dup: str, canonical: str, project: str):
        for key in ("merge_entity_out", "merge_entity_in", "merge_entity_finish"):
            self.q(key, dup=dup, canonical=canonical, project=project)

    def replace_communities(self, project: str, rows: List[Dict[str, Any]]):
        self.q("delete_communities", project=project)
        self._batched("create_communities", rows)

    def update_entity_degree(self, project: str):
        self.q("update_entity_degree", project=project)

    def delete_project(self, project: str, batch: int = 5000) -> int:
        total = 0
        while True:
            rows = self.q("delete_project_batch", project=project, batch=batch)
            deleted = rows[0]["deleted"] if rows else 0
            total += deleted
            if deleted < batch:
                break
        self.invalidate(project)
        return total


_store_lock = threading.Lock()
_store: Optional[Neo4jGraphStore] = None


def get_graph_store() -> Optional[Neo4jGraphStore]:
    """Returns the shared Neo4j-backed store or None when Neo4j is unreachable."""
    global _store
    with _store_lock:
        if _store is not None:
            return _store
        driver = get_shared_driver()
        if driver is None:
            return None
        _store = Neo4jGraphStore(driver)
        return _store


def invalidate_project_cache(project: Optional[str] = None):
    """Drops cached lexicons/chunk indexes of the shared store (no-op if it was never created)."""
    if _store is not None:
        _store.invalidate(project)


def reset_graph_store():
    global _store
    with _store_lock:
        _store = None
    close_shared_driver()


__all__ = ["Neo4jGraphStore", "get_graph_store", "get_shared_driver", "close_shared_driver", "reset_graph_store",
           "invalidate_project_cache", "lucene_query"]
