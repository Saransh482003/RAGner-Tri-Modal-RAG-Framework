import hashlib
import hmac
import json
import os
import sqlite3
from typing import List, Optional
from fastapi import APIRouter, UploadFile, File, HTTPException, Request, Form, BackgroundTasks, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from dotenv import load_dotenv

from utils.validators import (
    DB_PATH,
    validate_and_save_uploads,
    cleanup_temp_files,
    check_sandbox_limits,
    get_sandbox_usage,
)
from utils.auth import resolve_user_id
from db.users import (
    sync_or_create_user,
    record_user_activity,
    upgrade_user_tier,
    get_user_workspaces,
    add_user_workspace,
    remove_user_workspace,
    get_user_tier_info,
    is_admin_id,
)
from services.pipeline import execute_pipeline_stages, get_existing_chunks_from_qdrant
from services.ingesting import parse_pdf_document
from services.chunking import advanced_chunking
from services.retrieval_vector import retrieve_vector_context, fetch_seed_passages
from services.retrieval_graph import retrieve_graph_context
from services.exporter import build_export_zip
from db.qdrant_embedder import (
    get_qdrant_client,
    init_collection,
    upsert_chunks,
    delete_project_chunks_neo4j,
    delete_project_chunks_qdrant,
)
from services.generation import initialize_llm_client, generate_answer
from services.query_router import route_query

load_dotenv()

router = APIRouter()
q_client = get_qdrant_client()
llm_client = initialize_llm_client()
MODEL_NAME = os.getenv("GENERATION_MODEL", "google/gemini-3.5-flash-lite")
MASTER_COLLECTION_NAME = "ragner_master_collection"
GRAPH_VECTOR_SEEDS = os.getenv("GRAPH_VECTOR_SEEDS", "true").strip().lower() in ("1", "true", "yes", "on")

PROTECTED_PROJECTS = {
    "scaler-bot",
    "big-corp-financial",
    "triomics",
    "neuralix",
    "straive",
    "binocs",
    "global-master",
    "master",
}


def run_graph_retrieval(query: str, project_name: Optional[str], document_name: Optional[str], embedder, reranker):
    """Graph-RAG with optional vector entry points. Never raises: returns [] so the caller can fall back."""
    seeds = []
    if GRAPH_VECTOR_SEEDS:
        try:
            seeds = fetch_seed_passages(
                q_client,
                MASTER_COLLECTION_NAME,
                query,
                embedder,
                project_name=project_name,
                document_source=document_name,
            )
        except Exception as e:
            print(f"[Graph Retrieval] Vector seeding unavailable: {e}")
    try:
        return retrieve_graph_context(
            query,
            llm_client,
            project_name=project_name,
            reranker=reranker,
            document_source=document_name,
            seed_passages=seeds,
        )
    except Exception as e:
        print(f"[Graph Retrieval] Failed, falling back to vector retrieval: {e}")
        return []


class QueryRequest(BaseModel):
    query: str
    strategy: str = "auto"
    document_name: Optional[str] = None
    project_name: Optional[str] = None
    user_id: Optional[str] = None


class UserSyncRequest(BaseModel):
    user_id: str
    email: str
    name: Optional[str] = None
    provider: str = "google"


class RebuildRequest(BaseModel):
    project_name: Optional[str] = None
    document_name: Optional[str] = None
    build_raptor: bool = False
    build_graph: bool = True
    user_id: Optional[str] = None


def get_client_ip(request: Request) -> str:
    cf_ip = request.headers.get("CF-Connecting-IP")
    if cf_ip:
        return cf_ip.strip()
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


@router.post("/upload")
async def upload_document(
    request: Request,
    background_tasks: BackgroundTasks,
    files: List[UploadFile] = File(...),
    build_raptor: bool = Form(True),
    build_graph: bool = Form(True),
    project_name: str = Form("default_project"),
    user_id: Optional[str] = Form(None),
):
    verified_uid = resolve_user_id(request, user_id)

    if project_name in PROTECTED_PROJECTS and not is_admin_id(verified_uid):
        raise HTTPException(
            status_code=403,
            detail=f"Project '{project_name}' is a protected public demo bot.",
        )

    embedder = request.app.state.embedder
    init_collection(q_client, MASTER_COLLECTION_NAME, vector_size=1536)

    # Local validation (size, PDF integrity, encryption, per-file & total page caps) BEFORE Unstructured API
    client_ip = get_client_ip(request)
    saved_temp_files, total_pages = validate_and_save_uploads(
        files, project_name, client_ip, user_id=verified_uid
    )

    if verified_uid:
        allowed, message = record_user_activity(
            verified_uid, new_pages=total_pages, new_workspace=project_name
        )
        if not allowed:
            cleanup_temp_files(saved_temp_files)
            raise HTTPException(status_code=403, detail=message)

    tier_info = get_user_tier_info(verified_uid)
    parse_strategy = (
        "hi_res"
        if tier_info["tier"] in ("starter", "pro", "admin_unrestricted")
        else os.getenv("FREE_INGEST_STRATEGY", "fast")
    )

    total_base_chunks = 0
    doc_chunks_map = {}

    try:
        for filename, temp_file_path in saved_temp_files:
            elements = parse_pdf_document(temp_file_path, strategy=parse_strategy)
            for el in elements:
                if "metadata" in el:
                    el["metadata"]["filename"] = filename

            base_chunks = advanced_chunking(elements)
            if base_chunks:
                upsert_chunks(q_client, MASTER_COLLECTION_NAME, project_name, base_chunks, embedder)
                total_base_chunks += len(base_chunks)
                doc_chunks_map[filename] = base_chunks

        if verified_uid:
            add_user_workspace(verified_uid, project_name)
    finally:
        cleanup_temp_files(saved_temp_files)

    if (build_raptor or build_graph) and doc_chunks_map:
        background_tasks.add_task(
            execute_pipeline_stages,
            doc_chunks_map,
            embedder,
            llm_client,
            q_client,
            MASTER_COLLECTION_NAME,
            project_name,
            build_raptor,
            build_graph,
        )

    return {
        "message": f"Processed {len(files)} document(s) ({total_pages} pages). Base chunks stored under project '{project_name}'.",
        "stages_queued": {"raptor": build_raptor, "graph": build_graph},
        "total_pages": total_pages,
        "total_base_chunks": total_base_chunks,
        "documents": list(doc_chunks_map.keys()),
    }


@router.post("/pipeline/rebuild")
async def rebuild_pipeline_stage(request: Request, background_tasks: BackgroundTasks, body: RebuildRequest):
    verified_uid = resolve_user_id(request, body.user_id)
    if body.project_name in PROTECTED_PROJECTS and not is_admin_id(verified_uid):
        raise HTTPException(
            status_code=403,
            detail=f"Project '{body.project_name}' is a protected public demo bot.",
        )

    embedder = request.app.state.embedder
    base_chunks = get_existing_chunks_from_qdrant(
        q_client, MASTER_COLLECTION_NAME, body.project_name, body.document_name, ["text", "table"]
    )

    if not base_chunks:
        raise HTTPException(
            status_code=404,
            detail=f"No base chunks found for project '{body.project_name}'.",
        )

    doc_chunks_map = {}
    for c in base_chunks:
        src = c["metadata"].get("source", body.document_name or "document")
        doc_chunks_map.setdefault(src, []).append(c)

    background_tasks.add_task(
        execute_pipeline_stages,
        doc_chunks_map,
        embedder,
        llm_client,
        q_client,
        MASTER_COLLECTION_NAME,
        body.project_name,
        body.build_raptor,
        body.build_graph,
    )
    return {"status": "Rebuild task initiated in background."}


@router.post("/auth/sync-user")
async def sync_user_endpoint(request: Request, body: UserSyncRequest):
    """
    Syncs Clerk Google/GitHub authenticated users into SQLite users table.
    Admin emails automatically receive unrestricted privileges.
    """
    verified_uid = resolve_user_id(request, body.user_id)
    if not verified_uid:
        raise HTTPException(status_code=401, detail="Authentication required.")

    user_record = sync_or_create_user(
        user_id=verified_uid,
        email=body.email,
        name=body.name,
        provider=body.provider,
    )
    return {
        "status": "success",
        "user": user_record,
    }


@router.get("/usage")
async def get_anonymous_usage(request: Request):
    """Returns the server-side quota consumed by the current anonymous client."""
    pages_processed, queries_made = get_sandbox_usage(get_client_ip(request))
    return {
        "pages_processed": pages_processed,
        "queries_made": queries_made,
    }


@router.get("/auth/user/{user_id}")
async def get_user_status(request: Request, user_id: str):
    """Retrieves user profile and tier limits from database by Clerk ID."""
    verified_uid = resolve_user_id(request, user_id)
    if not verified_uid:
        raise HTTPException(status_code=401, detail="Authentication required.")

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE id = ?", (verified_uid,))
        row = c.fetchone()

        if not row:
            raise HTTPException(status_code=404, detail="User not found")

        data = dict(row)
        try:
            data["workspaces"] = json.loads(data.get("workspaces") or "[]")
        except Exception:
            data["workspaces"] = []

        data["is_admin"] = data.get("role") == "admin"
        return data


@router.post("/auth/webhook/lemonsqueezy")
async def lemonsqueezy_webhook(request: Request):
    """
    Webhook endpoint for Lemon Squeezy to automatically upgrade user tiers.
    Handles 'order_created' and 'subscription_created' events.
    """
    raw_body = await request.body()
    signature = request.headers.get("X-Signature")
    secret = os.getenv("LEMON_SQUEEZY_WEBHOOK_SECRET")

    if not signature or not secret:
        raise HTTPException(status_code=401, detail="Missing signature or secret")

    expected_signature = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_signature, signature):
        raise HTTPException(status_code=401, detail="Invalid signature")

    payload = await request.json()
    is_test_mode = payload.get("meta", {}).get("test_mode", False)
    if is_test_mode and os.getenv("ENVIRONMENT") == "production":
        return {"status": "ignored", "reason": "Test mode webhook ignored in production."}

    event_name = payload.get("meta", {}).get("event_name", "")
    custom_data = payload.get("meta", {}).get("custom_data", {})
    user_id = custom_data.get("user_id")

    if not user_id:
        return {"status": "ignored", "reason": "No Clerk user_id found in custom_data"}

    product_name = payload.get("data", {}).get("attributes", {}).get("product_name", "").lower()

    try:
        if event_name in ["subscription_created", "subscription_updated"]:
            new_tier = "pro" if "pro" in product_name else "starter"
            upgrade_user_tier(user_id=user_id, tier=new_tier)
            print(f"✅ Upgraded Clerk ID {user_id} to {new_tier.upper()}")

        elif event_name in ["subscription_cancelled", "subscription_expired"]:
            upgrade_user_tier(user_id=user_id, tier="sandbox")
            print(f"❌ Downgraded Clerk ID {user_id} to SANDBOX")

        elif event_name == "order_created" and "export" in product_name:
            upgrade_user_tier(user_id=user_id, tier="", unlock_export=True)
            print(f"📦 Unlocked Data Export for Clerk ID {user_id}")

        return {"status": "success"}
    except Exception as e:
        print(f"Error processing webhook for user {user_id}: {e}")
        return {"status": "error", "reason": str(e)}


@router.post("/query")
async def query_documents(request: Request, body: QueryRequest):
    if not llm_client:
        raise HTTPException(status_code=500, detail="LLM Client not initialized.")

    verified_uid = resolve_user_id(request, body.user_id)

    if verified_uid:
        allowed, message = record_user_activity(verified_uid, new_queries=1)
        if not allowed:
            raise HTTPException(status_code=403, detail=message)
    else:
        client_ip = get_client_ip(request)
        allowed, message = check_sandbox_limits(client_ip, new_queries=1)
        if not allowed:
            raise HTTPException(
                status_code=403,
                detail=f"Sandbox Limit: {message}",
            )

    embedder, reranker = request.app.state.embedder, request.app.state.reranker
    active_strategy = route_query(llm_client, body.query) if body.strategy == "auto" else body.strategy

    fallback_strategy = None
    if active_strategy == "graph":
        retrieved_chunks = run_graph_retrieval(
            body.query, body.project_name, body.document_name, embedder, reranker
        )
        if not retrieved_chunks:
            fallback_strategy = "vanilla"
            retrieved_chunks = retrieve_vector_context(
                client=q_client,
                collection_name=MASTER_COLLECTION_NAME,
                query=body.query,
                embedder=embedder,
                reranker=reranker,
                strategy="vanilla",
                document_source=body.document_name,
                project_name=body.project_name,
            )
    else:
        retrieved_chunks = retrieve_vector_context(
            client=q_client,
            collection_name=MASTER_COLLECTION_NAME,
            query=body.query,
            embedder=embedder,
            reranker=reranker,
            strategy=active_strategy,
            document_source=body.document_name,
            project_name=body.project_name,
        )

    return {
        "query": body.query,
        "answer": generate_answer(llm_client, body.query, retrieved_chunks, model_name=MODEL_NAME),
        "sources": retrieved_chunks,
        "strategy_used": active_strategy,
        "fallback_strategy": fallback_strategy,
    }


@router.get("/export/{project_name}")
async def export_project(request: Request, project_name: str, user_id: str):
    """Exports the specified project as a ZIP file. Requires Pro tier or the $8 Data Export pass."""
    verified_uid = resolve_user_id(request, user_id)
    if not verified_uid:
        raise HTTPException(status_code=401, detail="Authentication required.")

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT tier, workspaces, export_unlocked, role FROM users WHERE id = ?", (verified_uid,))
        user = c.fetchone()

    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    is_admin = user["role"] == "admin"
    try:
        user_workspaces = json.loads(user["workspaces"] or "[]")
    except Exception:
        user_workspaces = []

    if not is_admin and project_name not in user_workspaces:
        raise HTTPException(status_code=403, detail="You can only export your own workspaces.")

    can_export = is_admin or user["tier"] == "pro" or bool(user["export_unlocked"])
    if not can_export:
        raise HTTPException(
            status_code=403,
            detail="Data export requires the Pro tier or the $8 Data Export pass.",
        )

    zip_buffer, point_count, triplet_count = build_export_zip(
        q_client, MASTER_COLLECTION_NAME, project_name
    )
    if point_count == 0 and triplet_count == 0:
        raise HTTPException(status_code=404, detail=f"No data found for project '{project_name}'.")

    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{project_name}_export.zip"'},
    )


@router.delete("/delete-project/{project_name}")
async def delete_project(
    request: Request,
    project_name: str,
    user_id: Optional[str] = Query(None),
    collection_name: str = "ragner_master_collection",
):
    verified_uid = resolve_user_id(request, user_id)
    if not verified_uid:
        raise HTTPException(status_code=401, detail="Sign in required to delete a project.")

    if project_name in PROTECTED_PROJECTS and not is_admin_id(verified_uid):
        raise HTTPException(status_code=403, detail="Cannot delete a protected public demo bot.")

    if not is_admin_id(verified_uid) and project_name not in get_user_workspaces(verified_uid):
        raise HTTPException(status_code=403, detail="You do not own this project.")

    qdrant_response = delete_project_chunks_qdrant(collection_name, project_name)
    neo4j_response = delete_project_chunks_neo4j(project_name)

    if qdrant_response["status"] == "error":
        raise HTTPException(status_code=500, detail=f"Qdrant Error: {qdrant_response['message']}")
    if neo4j_response["status"] == "error":
        raise HTTPException(status_code=500, detail=f"Neo4j Error: {neo4j_response['message']}")

    remove_user_workspace(verified_uid, project_name)

    return {
        "message": f"Successfully purged project '{project_name}' from vector, graph, and workspace store."
    }


@router.get("/user/workspaces")
async def fetch_user_workspaces(request: Request, user_id: str = Query(...)):
    verified_uid = resolve_user_id(request, user_id)
    if not verified_uid:
        raise HTTPException(status_code=401, detail="Authentication required.")
    workspaces = get_user_workspaces(verified_uid)
    return {"workspaces": workspaces}