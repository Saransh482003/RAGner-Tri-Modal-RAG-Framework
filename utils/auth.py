import os
import jwt
from jwt import PyJWKClient
from typing import Optional
from fastapi import HTTPException, Request

_jwks_client: Optional[PyJWKClient] = None


def _get_jwks_client() -> Optional[PyJWKClient]:
    global _jwks_client
    jwks_url = os.getenv("CLERK_JWKS_URL", "").strip()
    if not jwks_url:
        return None
    if _jwks_client is None:
        _jwks_client = PyJWKClient(jwks_url, cache_keys=True)
    return _jwks_client


def verify_clerk_token(request: Request) -> Optional[str]:
    """
    Verifies the Authorization: Bearer <token> header against Clerk's JWKS.
    Returns the verified Clerk user_id ('sub'), or None if no token was sent.
    Raises 401 if a token is present but invalid.
    """
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None

    token = auth_header.split(" ", 1)[1].strip()
    client = _get_jwks_client()
    if client is None:
        # Local dev fallback when CLERK_JWKS_URL is not configured yet
        print("[Auth Warning] CLERK_JWKS_URL is not set; skipping JWT signature verification.")
        return None

    try:
        signing_key = client.get_signing_key_from_jwt(token)
        payload = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            options={"verify_aud": False},
        )
        return payload.get("sub")
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"Invalid or expired session token: {e}")


def resolve_user_id(request: Request, claimed_user_id: Optional[str]) -> Optional[str]:
    """
    Uses the verified JWT 'sub' whenever CLERK_JWKS_URL is configured.
    Prevents spoofing another user's ID in request bodies/query params.
    """
    verified_id = verify_clerk_token(request)
    if _get_jwks_client() is not None:
        if claimed_user_id and verified_id != claimed_user_id:
            raise HTTPException(status_code=401, detail="Authentication token does not match user_id.")
        return verified_id
    return claimed_user_id