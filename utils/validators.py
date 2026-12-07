import os
import uuid
import pypdf
import sqlite3
from fastapi import HTTPException, UploadFile
from typing import List, Tuple, Optional
from db.users import is_admin_id, get_user_tier_info

DB_DIR = "/data" if os.path.exists("/data") else "."
DB_PATH = os.path.join(DB_DIR, "sandbox_usage.db")

# Tight anonymous (no-login) caps to protect Unstructured API tokens during public launches
ANON_MAX_FILES = 2
ANON_MAX_PAGES = 20
ANON_MAX_PAGES_PER_FILE = 15
ANON_MAX_QUERIES = 15
ANON_MAX_FILE_SIZE_BYTES = 25 * 1024 * 1024  # 25 MB
AUTH_MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024  # 50 MB
READ_CHUNK_SIZE = 1024 * 1024  # 1 MB


def init_sandbox_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS usage (
                ip_address TEXT PRIMARY KEY,
                pages_processed INTEGER DEFAULT 0,
                queries_made INTEGER DEFAULT 0
            )
        """)
        conn.commit()


init_sandbox_db()


def check_sandbox_limits(ip: str, new_pages: int = 0, new_queries: int = 0) -> Tuple[bool, str]:
    """Checks and updates anonymous IP limits in SQLite."""
    with sqlite3.connect(DB_PATH) as conn:
        c = conn.cursor()
        c.execute("SELECT pages_processed, queries_made FROM usage WHERE ip_address = ?", (ip,))
        row = c.fetchone()

        current_pages = row[0] if row else 0
        current_queries = row[1] if row else 0

        if new_pages > 0 and (current_pages + new_pages > ANON_MAX_PAGES):
            remaining = max(0, ANON_MAX_PAGES - current_pages)
            return False, (
                f"Anonymous trial page limit exceeded ({current_pages}/{ANON_MAX_PAGES} used, "
                f"{remaining} remaining). Sign in for free to unlock 60 pages."
            )
        if new_queries > 0 and (current_queries + new_queries > ANON_MAX_QUERIES):
            return False, (
                f"Anonymous query limit reached ({current_queries}/{ANON_MAX_QUERIES}). "
                f"Sign in for free to unlock 50 queries."
            )

        if not row:
            c.execute(
                "INSERT INTO usage (ip_address, pages_processed, queries_made) VALUES (?, ?, ?)",
                (ip, new_pages, new_queries),
            )
        else:
            c.execute(
                "UPDATE usage SET pages_processed = pages_processed + ?, queries_made = queries_made + ? WHERE ip_address = ?",
                (new_pages, new_queries, ip),
            )
        conn.commit()
        return True, "Allowed"


def get_sandbox_usage(ip: str) -> Tuple[int, int]:
    """Returns persisted anonymous usage for a client IP."""
    with sqlite3.connect(DB_PATH) as conn:
        c = conn.cursor()
        c.execute("SELECT pages_processed, queries_made FROM usage WHERE ip_address = ?", (ip,))
        row = c.fetchone()
        return (row[0], row[1]) if row else (0, 0)


def _save_and_count_pdf(file: UploadFile, max_bytes: int, max_pages_per_file: int) -> Tuple[str, str, int]:
    """Streams a PDF to a safe temp file, enforces size + encryption + per-file page cap."""
    safe_name = os.path.basename(file.filename or "")
    if not safe_name or not safe_name.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail=f"'{safe_name or 'file'}' is not a valid PDF.")

    temp_path = f"temp_{uuid.uuid4().hex[:8]}_{safe_name}"
    bytes_written = 0

    try:
        with open(temp_path, "wb") as out:
            while True:
                chunk = file.file.read(READ_CHUNK_SIZE)
                if not chunk:
                    break
                bytes_written += len(chunk)
                if bytes_written > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"'{safe_name}' exceeds the {max_bytes // (1024 * 1024)}MB size limit.",
                    )
                out.write(chunk)

        if bytes_written == 0:
            raise HTTPException(status_code=400, detail=f"'{safe_name}' is empty.")

        reader = pypdf.PdfReader(temp_path)
        if reader.is_encrypted:
            raise HTTPException(status_code=400, detail=f"'{safe_name}' is password-protected/encrypted. Please unlock it first.")

        page_count = len(reader.pages)
        if page_count == 0:
            raise HTTPException(status_code=400, detail=f"'{safe_name}' has 0 readable pages.")
        if page_count > max_pages_per_file:
            raise HTTPException(
                status_code=403,
                detail=f"'{safe_name}' has {page_count} pages, exceeding your per-file limit of {max_pages_per_file} pages.",
            )

        return safe_name, temp_path, page_count

    except HTTPException:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        raise
    except Exception as e:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        raise HTTPException(status_code=400, detail=f"Could not read PDF '{safe_name}': {e}")


def validate_and_save_uploads(
    files: List[UploadFile],
    project_name: str,
    client_ip: str,
    user_id: Optional[str] = None,
) -> Tuple[List[Tuple[str, str]], int]:
    """Validates file count, file size, and PDF page counts locally BEFORE Unstructured API is called."""
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded.")

    is_anonymous = not bool(user_id)
    tier_info = get_user_tier_info(user_id)
    is_admin = tier_info["is_admin"] or is_admin_id(user_id)

    if is_admin:
        max_files = 999
        max_bytes = 200 * 1024 * 1024
        max_pages_per_file = 999999
    elif is_anonymous:
        max_files = ANON_MAX_FILES
        max_bytes = ANON_MAX_FILE_SIZE_BYTES
        max_pages_per_file = ANON_MAX_PAGES_PER_FILE
    else:
        limits = tier_info["limits"]
        max_files = limits["max_files_per_upload"]
        max_bytes = AUTH_MAX_FILE_SIZE_BYTES
        max_pages_per_file = limits["max_pages_per_file"]

    if len(files) > max_files:
        raise HTTPException(
            status_code=403,
            detail=f"Too many files ({len(files)}). Your tier allows up to {max_files} PDFs per upload.",
        )

    saved_temp_files: List[Tuple[str, str]] = []
    total_upload_pages = 0

    try:
        for file in files:
            safe_name, temp_path, pages = _save_and_count_pdf(file, max_bytes, max_pages_per_file)
            saved_temp_files.append((safe_name, temp_path))
            total_upload_pages += pages

        # Only enforce IP sandbox table for anonymous users (signed-in users are checked in record_user_activity)
        if is_anonymous:
            allowed, message = check_sandbox_limits(client_ip, new_pages=total_upload_pages)
            if not allowed:
                cleanup_temp_files(saved_temp_files)
                raise HTTPException(status_code=403, detail=f"Sandbox Limit: {message}")

        return saved_temp_files, total_upload_pages

    except Exception:
        cleanup_temp_files(saved_temp_files)
        raise


def cleanup_temp_files(saved_files: List[Tuple[str, str]]):
    for _, path in saved_files:
        if os.path.exists(path):
            os.remove(path)