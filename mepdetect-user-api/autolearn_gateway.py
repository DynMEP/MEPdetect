"""Administrator gateway to the private, account-scoped training workspace."""

import os
import re

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response

from auth import SECRET_KEY, require_admin

router = APIRouter(prefix="/admin/autolearn", tags=["Autonomous Learning"])
IDENTIFIER = r"[A-Za-z0-9_-]{1,128}"
ROUTES = {
    "GET": re.compile(rf"state|images/{IDENTIFIER}|drawings/{IDENTIFIER}/takeoff"),
    "PUT": re.compile("settings"),
    "POST": re.compile(
        rf"drawings|drawings/{IDENTIFIER}/(?:extract|text)|candidates/{IDENTIFIER}/correct|review|generate|train|"
        rf"rollback|models/{IDENTIFIER}/activate|jobs/{IDENTIFIER}/(?:cancel|pause|resume)"
    ),
}


async def limited_body(request, limit):
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, "Request exceeds the size limit")
        yield chunk


@router.api_route("/{resource:path}", methods=["GET", "POST", "PUT"])
async def forward(resource: str, request: Request, project: str, admin=Depends(require_admin)):
    if not ROUTES[request.method].fullmatch(resource):
        raise HTTPException(404, "Unknown learning operation")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", project):
        raise HTTPException(422, "Invalid project identifier")
    if list(request.query_params.multi_items()) != [("project", project)]:
        raise HTTPException(422, "Unexpected query parameters")
    key = os.getenv("TRAINING_API_KEY")
    if not key or len(SECRET_KEY) < 32 or SECRET_KEY == "change-me-in-production":
        raise HTTPException(503, "The private training connection is not configured")
    base = os.getenv("TRAINING_API_URL", "http://training-api:8000").rstrip("/")
    headers = {"X-API-Key": key, "X-Tenant-ID": str(admin.id)}
    body = None
    if request.method != "GET":
        content_type = request.headers.get("content-type", "")
        allowed = "multipart/form-data" if resource == "drawings" else "application/json"
        if content_type.split(";")[0].lower() != allowed:
            raise HTTPException(415, f"Expected {allowed}")
        limit = 50 * 1024**2 if resource == "drawings" else 1024**2
        length = request.headers.get("content-length")
        if length and (not length.isdecimal() or int(length) > limit):
            raise HTTPException(413, "Request exceeds the size limit")
        headers["Content-Type"] = content_type
        body = limited_body(request, limit)
    try:
        async with httpx.AsyncClient(timeout=90, trust_env=False) as client:
            result = await client.request(
                request.method,
                f"{base}/api/autolearn/{resource}",
                params={"project": project},
                headers=headers,
                content=body,
            )
    except httpx.TimeoutException:
        raise HTTPException(504, "The training service timed out")
    except httpx.RequestError:
        raise HTTPException(502, "The training service is unavailable")
    if result.is_redirect or result.status_code >= 500:
        raise HTTPException(502, "The training service could not complete the request")
    expected = {"application/json"}
    if resource.startswith("images/"):
        expected.update({"image/jpeg", "image/png", "image/webp"})
    media_type = result.headers.get("content-type", "").split(";")[0]
    if media_type not in expected:
        raise HTTPException(502, "Unexpected response from the training service")
    return Response(
        result.content,
        status_code=result.status_code,
        media_type=media_type,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )
