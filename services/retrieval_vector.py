import os
from typing import List, Dict, Any, Optional
from qdrant_client import QdrantClient
from qdrant_client.models import Filter, FieldCondition, MatchAny, MatchValue
from dotenv import load_dotenv

load_dotenv()

def retrieve_vector_context(client: QdrantClient, collection_name: str, query: str, embedder, reranker, 
                            strategy: str = "vanilla", document_source: Optional[str] = None, project_name=None,
                            bi_encoder_top_k: int = 15, cross_encoder_top_k: int = 3) -> List[Dict[str, Any]]:
    """
    Takes a user query, embeds it, searches Qdrant for a broad set of matches,
    and then uses a Cross-Encoder to strictly rerank them.
    """
    query_embedding = embedder.embed_query(query)

    # If Vanilla is selected, filter is set only for text and table chunks.
    filter_conditions = []
    if project_name:
        filter_conditions.append(
            FieldCondition(
                key="project_name",
                match=MatchValue(value=project_name)
            )
        )
    if strategy == "vanilla":
        filter_conditions.append(
            FieldCondition(
                key="chunk_type",
                match=MatchAny(any=["text", "table"])
            )
        )

    if document_source:
        filter_conditions.append(
            FieldCondition(
                key="source",
                match=MatchValue(value=document_source)
            )
        )

    query_filter = Filter(must=filter_conditions) if filter_conditions else None

    search_results = client.query_points(
        collection_name=collection_name,
        query=query_embedding,
        query_filter=query_filter,
        limit=bi_encoder_top_k,
        with_payload=True,
    )
    if not search_results.points:
        return []

    # Cross-encoder reranking
    pairs = []
    for hit in search_results.points:
        chunk_text = hit.payload.get("text", "")
        pairs.append([query, chunk_text])

    scores = reranker.predict(pairs) if reranker is not None else None
    has_rerank = bool(scores) and any(s > 0 for s in scores)

    scored_results = []
    for i, hit in enumerate(search_results.points):
        payload = hit.payload
        scored_results.append({
            "bi_encoder_score": float(hit.score),
            "cross_encoder_score": float(scores[i]) if has_rerank else float(hit.score),
            "text": payload.get("text"),
            "metadata": {
                "page_number": payload.get("page_number"),
                "source": payload.get("source"),
                "chunk_type": payload.get("chunk_type"),
                "project_name": payload.get("project_name"),
            },
        })

    scored_results.sort(
        key=lambda x: x["cross_encoder_score"] if has_rerank else x["bi_encoder_score"],
        reverse=True,
    )
    return scored_results[:cross_encoder_top_k]


def fetch_seed_passages(client: QdrantClient, collection_name: str, query: str, embedder,
                        project_name: Optional[str] = None, document_source: Optional[str] = None,
                        limit: int = 8) -> List[Dict[str, Any]]:
    """Bi-encoder-only lookup of base chunks, used as entry points for Graph-RAG (no reranking, no side effects)."""
    query_embedding = embedder.embed_query(query)
    if not any(query_embedding):
        return []
    conditions = [FieldCondition(key="chunk_type", match=MatchAny(any=["text", "table"]))]
    if project_name:
        conditions.append(FieldCondition(key="project_name", match=MatchValue(value=project_name)))
    if document_source:
        conditions.append(FieldCondition(key="source", match=MatchValue(value=document_source)))
    results = client.query_points(collection_name=collection_name, query=query_embedding,
                                  query_filter=Filter(must=conditions), limit=limit, with_payload=True)
    return [{"text": p.payload.get("text", ""), "source": p.payload.get("source"),
             "page_number": p.payload.get("page_number"), "project_name": p.payload.get("project_name"),
             "score": float(p.score)} for p in results.points if p.payload.get("text")]
