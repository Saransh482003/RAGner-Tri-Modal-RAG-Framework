import os
import requests
from typing import Optional, Dict, Any, List

class APIGenerator:
    def __init__(self, model="google/gemini-2.5-flash"):
        self.api_key = os.getenv("OPEN_ROUTER_API_KEY")
        self.model = os.getenv("GENERATION_MODEL", model)
        self.url = "https://openrouter.ai/api/v1/chat/completions"

    def generate(
        self, 
        prompt: str, 
        temperature: float = 0.0, 
        max_tokens: int = 1024,
        is_json: bool = False
    ) -> str:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        # Only enforce JSON structure when explicitly requested (e.g. graph triplets)
        if is_json:
            payload["response_format"] = {"type": "json_object"}

        try:
            response = requests.post(self.url, headers=headers, json=payload, timeout=30)
            
            if response.status_code != 200:
                print(f"[APIGenerator Error] Status: {response.status_code} | Detail: {response.text}")
                return ""

            data = response.json()
            raw_content = data.get("choices", [{}])[0].get("message", {}).get("content")
            return raw_content.strip() if raw_content else ""

        except Exception as e:
            print(f"[APIGenerator Exception] Failed to execute request: {e}")
            return ""

class APIEmbedder:
    def __init__(self, model="openai/text-embedding-3-small", batch_size=64):
        self.api_key = os.getenv("OPEN_ROUTER_API_KEY")
        self.model = os.getenv("EMBEDDING_MODEL", model)
        self.batch_size = batch_size
        self.url = "https://openrouter.ai/api/v1/embeddings"

    def embed_query(self, text: str) -> list:
        return self.embed_documents([text])[0]

    def embed_documents(self, texts: list) -> list:
        if not texts:
            return []
        if not self.api_key:
            raise RuntimeError("OPEN_ROUTER_API_KEY is not set.")
        
        headers = {
            "Authorization": f"Bearer {self.api_key}", 
            "Content-Type": "application/json"
        }
        all_embeddings: List[List[float]] = []

        for i in range(0, len(texts), self.batch_size):
            batch = texts[i : i + self.batch_size]
            payload = {"model": self.model, "input": batch}
            response = requests.post(self.url, headers=headers, json=payload, timeout=30)
            if response.status_code != 200:
                raise RuntimeError(
                    f"[APIEmbedder Error] Status {response.status_code}: {response.text[:300]}"
                )
            data = sorted(response.json().get("data", []), key=lambda x: x.get("index", 0))
            if len(data) != len(batch):
                raise RuntimeError(
                    f"[APIEmbedder Error] Expected {len(batch)} embeddings, got {len(data)}"
                )
            all_embeddings.extend(item["embedding"] for item in data)

        return all_embeddings

class APIReranker:
    def __init__(self, model="cohere/rerank-4-fast"):
        self.api_key = os.getenv("OPEN_ROUTER_API_KEY")
        self.model = os.getenv("RERANKER_MODEL", model)
        self.url = "https://openrouter.ai/api/v1/rerank"

    def predict(self, pairs: list) -> list:
        if not pairs:
            return []
        if not self.api_key:
            print("[APIReranker Warning] COHERE_API_KEY not set; skipping cross-encoder reranking.")
            return None
    
        query = pairs[0][0]
        documents = [p[1] for p in pairs]
        headers = {
            "Authorization": f"Bearer {self.api_key}", 
            "Content-Type": "application/json"
        }
        payload = {
            "model": self.model, 
            "query": query, 
            "documents": documents, 
            "top_n": len(documents)
        }
        
        try:
            response = requests.post(self.url, headers=headers, json=payload, timeout=20)
            if response.status_code != 200:
                print(f"[APIReranker Error] Status {response.status_code}: {response.text[:300]}")
                return None

            results = response.json().get("results", [])
            scores = [0.0] * len(pairs)
            for rank_data in results:
                scores[rank_data["index"]] = float(rank_data["relevance_score"])
            return scores
        except Exception as e:
            print(f"[APIReranker Exception] {e}")
            return None