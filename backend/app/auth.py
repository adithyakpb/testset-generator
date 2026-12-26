"""Optional static API-key gate for the /v1 surface (audit: no authz on any
route — the top product risk for a PII-handling tool on a public deployment).

Contract:
- API_KEY env unset/empty (the default): the API is OPEN. That is the
  documented dev posture, and the Cloudflare deployment path authenticates at
  the edge instead (cloudflare/src/auth.ts verifies Cloudflare Access JWTs),
  so the container itself stays key-less there.
- API_KEY set: every /v1 request must present the key as `X-API-Key: <key>`
  or `Authorization: Bearer <key>`; anything else is 401. Comparison is
  constant-time (hmac.compare_digest).
- /health stays open by design: it is an orchestrator liveness probe and
  returns no project data.

The key is read from the environment PER REQUEST (not import time), so tests
and operators can rotate it without a redeploy of the module graph.
"""
import hmac
import os

from fastapi import HTTPException, Request


def _expected_key() -> str:
    return os.environ.get("API_KEY", "").strip()


def auth_enabled() -> bool:
    return bool(_expected_key())


async def require_api_key(request: Request) -> None:
    """Router-level FastAPI dependency: 401 unless the request carries the
    configured API key (open mode when API_KEY is unset)."""
    expected = _expected_key()
    if not expected:
        return  # open mode (dev default; the Cloudflare path auths at the edge)
    got = request.headers.get("x-api-key", "")
    if not got:
        auth = request.headers.get("authorization", "")
        if auth[:7].lower() == "bearer ":
            got = auth[7:].strip()
    if not hmac.compare_digest(got, expected):
        raise HTTPException(
            401,
            detail="missing or invalid API key — send it as X-API-Key (or "
                   "Authorization: Bearer) or unset API_KEY on the server")