from __future__ import annotations

from typing import Any
from uuid import uuid4

import httpx

Json = dict[str, Any]


def uniq_email(prefix: str = "user") -> str:
    return f"{prefix}-{uuid4().hex[:10]}@example.com"


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def api_key_headers(key: str) -> dict[str, str]:
    return {"X-API-Key": key}


def assert_error_json(resp: httpx.Response, expected_statuses: tuple[int, ...]) -> Json:
    assert resp.status_code in expected_statuses, (
        f"expected status in {expected_statuses}, got {resp.status_code}: {resp.text[:300]}"
    )
    data = resp.json()
    assert isinstance(data, dict), f"error body must be JSON object, got: {data!r}"
    assert isinstance(data.get("error"), str) and data["error"].strip(), (
        f"error body must include non-empty string 'error', got: {data!r}"
    )
    return data


def register_user(
    client: httpx.Client,
    *,
    email: str | None = None,
    prefix: str = "user",
    password: str = "Str0ngPass!123",
    name: str = "Test User",
) -> tuple[Json, str]:
    actual_email = email or uniq_email(prefix)
    reg = client.post(
        "/auth/register",
        json={"email": actual_email, "password": password, "name": name},
    )
    assert reg.status_code == 201, f"register failed: {reg.status_code} {reg.text}"
    return reg.json(), actual_email.lower()


def register_and_login(
    client: httpx.Client,
    *,
    prefix: str = "user",
    password: str = "Str0ngPass!123",
    name: str = "Test User",
) -> tuple[Json, str]:
    user, email = register_user(client, prefix=prefix, password=password, name=name)
    login = client.post("/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, f"login failed: {login.status_code} {login.text}"
    body = login.json()
    assert body.get("token_type", "").lower() == "bearer"
    token = body.get("access_token")
    assert isinstance(token, str) and token
    return user, token


def create_org(client: httpx.Client, token: str, name: str | None = None) -> Json:
    resp = client.post(
        "/orgs",
        json={"name": name or f"Org-{uuid4().hex[:8]}"},
        headers=auth_headers(token),
    )
    assert resp.status_code == 201, f"create_org failed: {resp.status_code} {resp.text}"
    return resp.json()


def add_member(
    client: httpx.Client, token: str, org_id: int, email: str, role: str = "member"
) -> Json:
    resp = client.post(
        f"/orgs/{org_id}/members",
        json={"email": email, "role": role},
        headers=auth_headers(token),
    )
    assert resp.status_code == 201, f"add_member failed: {resp.status_code} {resp.text}"
    return resp.json()


def create_doc(
    client: httpx.Client,
    token: str,
    org_id: int,
    *,
    title: str = "Doc Title",
    content: str = "Document body content",
    visibility: str = "org",
    tags: list[str] | None = None,
) -> Json:
    payload: dict[str, Any] = {"title": title, "content": content, "visibility": visibility}
    if tags is not None:
        payload["tags"] = tags
    resp = client.post(
        f"/orgs/{org_id}/docs",
        json=payload,
        headers=auth_headers(token),
    )
    assert resp.status_code == 201, f"create_doc failed: {resp.status_code} {resp.text}"
    return resp.json()


def create_api_key(
    client: httpx.Client,
    token: str,
    org_id: int,
    *,
    name: str = "CI Key",
    scopes: list[str] | None = None,
    expires_in_seconds: int | None = None,
) -> Json:
    payload: dict[str, Any] = {"name": name, "scopes": scopes or ["docs:read"]}
    if expires_in_seconds is not None:
        payload["expires_in_seconds"] = expires_in_seconds
    resp = client.post(
        f"/orgs/{org_id}/api-keys",
        json=payload,
        headers=auth_headers(token),
    )
    assert resp.status_code == 201, f"create_api_key failed: {resp.status_code} {resp.text}"
    return resp.json()
