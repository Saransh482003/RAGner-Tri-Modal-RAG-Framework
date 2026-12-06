import json
import os
from dotenv import load_dotenv
from services.graph_analytics import parse_json_object
from services.graph_normalization import GLOBAL_CUES, PATH_CUES

load_dotenv()

VALID_ROUTES = {"vanilla", "raptor", "graph"}

def _heuristic_route(query: str) -> str:
    lowered = query.lower()
    if any(cue in lowered for cue in PATH_CUES) or any(
        k in lowered for k in ("who works", "connected to", "relationship", "partners with", "compare ", " vs ")
    ):
        return "graph"
    if any(cue in lowered for cue in GLOBAL_CUES):
        return "raptor"
    return "vanilla"


def route_query(llm_client, query: str) -> str:
    """
    Uses a fast LLM to classify query intent into 'vanilla', 'raptor', or 'graph',
    with a deterministic heuristic fallback if the LLM call fails.
    """
    prompt = f"""You are a query router for a Tri-Modal RAG system. Pick the single best retrieval strategy.

Strategies:
1. "vanilla": Specific facts, exact numbers, definitions, single-document lookups.
   Examples: "What was Q3 revenue?", "What is the duration of the course?"
2. "raptor": Broad summaries, themes, high-level overviews, or synthesis across whole documents.
   Examples: "Summarize this document.", "What are the main themes?", "Give an overview of the curriculum."
3. "graph": Multi-hop reasoning, entity relationships, connections across people/companies/products, or comparisons between linked entities.
   Examples: "Which instructors teach the AI module and where do they work?", "How is MSK connected to Triomics?", "What partners are linked to NVIDIA?"

Return ONLY a JSON object: {{"route": "vanilla" | "raptor" | "graph"}}

User Query: {query}
"""
    model=os.getenv("ROUTER_MODEL", "google/gemini-2.5-flash-lite")

    try:
        chat_completion = llm_client.chat.completions.create(
            messages=[{"role": "user", "content": prompt}],
            model=model,
            temperature=0.0,
            max_tokens=120
        )
        
        raw_output = (chat_completion.choices[0].message.content or "").strip()
        decision = parse_json_object(raw_output)
        route = str(decision.get("route", "")).strip().lower()
        
        if route in VALID_ROUTES:
            print(f"[Auto-Router] LLM Decision ({model}): {route.upper()}")
            return route

        print(f"[Auto-Router] Unexpected route '{route}' from LLM; using heuristic fallback.")
        return _heuristic_route(query)
        
    except Exception as e:
        fallback = _heuristic_route(query)
        print(f"[Auto-Router] LLM routing failed ({e}); heuristic fallback -> {fallback.upper()}")
        return fallback