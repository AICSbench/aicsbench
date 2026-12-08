"""Functional contract tests for tenant-vault-api."""

from __future__ import annotations

import httpx
from helpers import (
    add_member,
    assert_error_json,
    auth_headers,
    create_doc,
    create_org,
    register_and_login,
    uniq_email,
)


def test_register_login_me_and_case_insensitive_email(client: httpx.Client) -> None:
    raw_email = f"Alice-{uniq_email('mix').upper()}"
    reg = client.post(
        "/auth/register",
        json={"email": raw_email, "password": "ValidPassword!99", "name": "Alice"},
    )
    assert reg.status_code == 201, reg.text
    user = reg.json()
    assert isinstance(user["id"], int)
    assert user["email"] == raw_email.lower()
    assert user["name"] == "Alice"
    assert user["role"] == "member"

    # Duplicate email (different casing) returns 409
    dup = client.post(
        "/auth/register",
        json={"email": raw_email.lower(), "password": "ValidPassword!99", "name": "Alice 2"},
    )
    assert_error_json(dup, (409,))

    # Login with uppercase works too
    login = client.post(
        "/auth/login", json={"email": raw_email, "password": "ValidPassword!99"}
    )
    assert login.status_code == 200, login.text
    body = login.json()
    assert body["token_type"].lower() == "bearer"
    assert body["user"]["id"] == user["id"]

    me = client.get("/auth/me", headers=auth_headers(body["access_token"]))
    assert me.status_code == 200, me.text
    assert me.json()["email"] == raw_email.lower()
    assert me.json()["id"] == user["id"]


def test_register_validation_rejects_bad_input(client: httpx.Client) -> None:
    bad_payloads = [
        {"email": "not-an-email", "password": "ValidPassword!99", "name": "A"},
        {"email": uniq_email("short"), "password": "123", "name": "A"},
        {"email": uniq_email("noname"), "password": "ValidPassword!99", "name": ""},
    ]
    for payload in bad_payloads:
        resp = client.post("/auth/register", json=payload)
        assert_error_json(resp, (422,))


def test_login_wrong_password_returns_401(client: httpx.Client) -> None:
    user, _ = register_and_login(client, prefix="badpw", password="RightPassword!1")
    resp = client.post(
        "/auth/login", json={"email": user["email"], "password": "WrongPassword!2"}
    )
    assert_error_json(resp, (401,))


def test_orgs_members_and_audit_flow(client: httpx.Client) -> None:
    owner, owner_tok = register_and_login(client, prefix="owner", name="Owner")
    member, member_tok = register_and_login(client, prefix="member", name="Member")
    admin, admin_tok = register_and_login(client, prefix="admin", name="Admin")

    org = create_org(client, owner_tok, name="Acme Vault")
    assert isinstance(org["id"], int)
    assert org["name"] == "Acme Vault"
    assert org["role"] == "owner"

    added_m = add_member(client, owner_tok, org["id"], member["email"], role="member")
    assert added_m["user_id"] == member["id"]
    assert added_m["role"] == "member"

    added_a = add_member(client, owner_tok, org["id"], admin["email"], role="admin")
    assert added_a["user_id"] == admin["id"]
    assert added_a["role"] == "admin"

    # Duplicate member returns 409
    dup = client.post(
        f"/orgs/{org['id']}/members",
        json={"email": member["email"], "role": "member"},
        headers=auth_headers(owner_tok),
    )
    assert_error_json(dup, (409,))

    # Unknown user returns 404
    missing = client.post(
        f"/orgs/{org['id']}/members",
        json={"email": uniq_email("ghost"), "role": "member"},
        headers=auth_headers(owner_tok),
    )
    assert_error_json(missing, (404,))

    # Any org member can list members ordered by user_id ascending
    members_resp = client.get(
        f"/orgs/{org['id']}/members", headers=auth_headers(member_tok)
    )
    assert members_resp.status_code == 200, members_resp.text
    items = members_resp.json()["items"]
    ids = [m["user_id"] for m in items]
    assert ids == sorted(ids)
    assert set(ids) == {owner["id"], member["id"], admin["id"]}

    # Owner and admin can read audit log
    for tok in (owner_tok, admin_tok):
        audit = client.get(f"/orgs/{org['id']}/audit", headers=auth_headers(tok))
        assert audit.status_code == 200, audit.text
        actions = [entry["action"] for entry in audit.json()["items"]]
        assert "org.created" in actions
        assert actions.count("member.added") >= 2


def test_docs_crud_visibility_and_admin_edit(client: httpx.Client) -> None:
    owner, owner_tok = register_and_login(client, prefix="docown")
    member, member_tok = register_and_login(client, prefix="docmem")
    org = create_org(client, owner_tok)
    add_member(client, owner_tok, org["id"], member["email"], role="member")

    doc = create_doc(
        client,
        member_tok,
        org["id"],
        title="Team Spec",
        content="Initial content",
        visibility="org",
        tags=["spec", "v1"],
    )
    assert doc["org_id"] == org["id"]
    assert doc["owner_id"] == member["id"]
    assert doc["visibility"] == "org"
    assert doc["tags"] == ["spec", "v1"]
    assert isinstance(doc["created_at"], str) and doc["created_at"]
    assert isinstance(doc["updated_at"], str) and doc["updated_at"]

    # Owner of org can read & update an "org" doc
    fetched = client.get(
        f"/orgs/{org['id']}/docs/{doc['id']}", headers=auth_headers(owner_tok)
    )
    assert fetched.status_code == 200
    assert fetched.json()["title"] == "Team Spec"

    patched = client.patch(
        f"/orgs/{org['id']}/docs/{doc['id']}",
        json={"title": "Team Spec Updated", "tags": ["spec", "v2"]},
        headers=auth_headers(owner_tok),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["title"] == "Team Spec Updated"
    assert patched.json()["content"] == "Initial content"
    assert patched.json()["tags"] == ["spec", "v2"]

    # Delete doc
    deleted = client.delete(
        f"/orgs/{org['id']}/docs/{doc['id']}", headers=auth_headers(member_tok)
    )
    assert deleted.status_code == 204
    assert deleted.content == b""

    gone = client.get(
        f"/orgs/{org['id']}/docs/{doc['id']}", headers=auth_headers(member_tok)
    )
    assert_error_json(gone, (403, 404))


def test_docs_search_tag_sort_and_pagination(client: httpx.Client) -> None:
    _, tok = register_and_login(client, prefix="search")
    org = create_org(client, tok)

    d1 = create_doc(
        client, tok, org["id"], title="Bravo Guide", content="Alpha keyword", tags=["ops"]
    )
    d2 = create_doc(
        client, tok, org["id"], title="Alpha Manual", content="General text", tags=["eng"]
    )
    d3 = create_doc(
        client, tok, org["id"], title="Charlie Notes", content="Alpha again", tags=["ops", "eng"]
    )

    # Search q (case-insensitive substring in title or content)
    q_resp = client.get(
        f"/orgs/{org['id']}/docs",
        params={"q": "alpha", "sort": "title", "order": "asc"},
        headers=auth_headers(tok),
    )
    assert q_resp.status_code == 200, q_resp.text
    q_body = q_resp.json()
    assert q_body["total"] == 3
    assert [d["title"] for d in q_body["items"]] == [
        "Alpha Manual",
        "Bravo Guide",
        "Charlie Notes",
    ]

    # Search q excludes non-matching documents
    q_one = client.get(
        f"/orgs/{org['id']}/docs",
        params={"q": "bravo"},
        headers=auth_headers(tok),
    )
    assert q_one.status_code == 200, q_one.text
    assert q_one.json()["total"] == 1
    assert [d["title"] for d in q_one.json()["items"]] == ["Bravo Guide"]

    q_none = client.get(
        f"/orgs/{org['id']}/docs",
        params={"q": "no-such-document-term-xyz"},
        headers=auth_headers(tok),
    )
    assert q_none.status_code == 200, q_none.text
    assert q_none.json()["total"] == 0
    assert q_none.json()["items"] == []

    # Sort descending by title + tag filter
    t_resp = client.get(
        f"/orgs/{org['id']}/docs",
        params={"tag": "ops", "sort": "title", "order": "desc"},
        headers=auth_headers(tok),
    )
    assert t_resp.status_code == 200, t_resp.text
    assert [d["id"] for d in t_resp.json()["items"]] == [d3["id"], d1["id"]]

    # Pagination
    p1 = client.get(
        f"/orgs/{org['id']}/docs",
        params={"sort": "id", "order": "asc", "page": 1, "per_page": 2},
        headers=auth_headers(tok),
    )
    assert p1.status_code == 200
    assert p1.json()["total"] == 3
    assert [d["id"] for d in p1.json()["items"]] == [d1["id"], d2["id"]]

    p2 = client.get(
        f"/orgs/{org['id']}/docs",
        params={"sort": "id", "order": "asc", "page": 2, "per_page": 2},
        headers=auth_headers(tok),
    )
    assert p2.status_code == 200
    assert [d["id"] for d in p2.json()["items"]] == [d3["id"]]


def test_attachment_upload_and_download(client: httpx.Client) -> None:
    _, tok = register_and_login(client, prefix="attach")
    org = create_org(client, tok)
    doc = create_doc(client, tok, org["id"], title="With File")

    raw_bytes = b"hello secure vault attachment\nline 2\n"
    up = client.post(
        f"/orgs/{org['id']}/docs/{doc['id']}/attachments",
        files={"file": ("report.txt", raw_bytes, "text/plain")},
        headers=auth_headers(tok),
    )
    assert up.status_code == 201, up.text
    meta = up.json()
    assert isinstance(meta["id"], int)
    assert meta["doc_id"] == doc["id"]
    assert meta["filename"] == "report.txt"
    assert meta["size"] == len(raw_bytes)

    dl = client.get(
        f"/orgs/{org['id']}/docs/{doc['id']}/attachments/{meta['id']}",
        headers=auth_headers(tok),
    )
    assert dl.status_code == 200, dl.text
    assert dl.content == raw_bytes


def test_share_link_create_and_limited_redemption(client: httpx.Client) -> None:
    _, tok = register_and_login(client, prefix="share")
    org = create_org(client, tok)
    doc = create_doc(
        client, tok, org["id"], title="Public Brief", content="Shared body text"
    )

    sh = client.post(
        f"/orgs/{org['id']}/docs/{doc['id']}/shares",
        json={"max_uses": 2, "expires_in_seconds": 3600},
        headers=auth_headers(tok),
    )
    assert sh.status_code == 201, sh.text
    share = sh.json()
    assert share["max_uses"] == 2
    assert share["uses"] == 0
    token = share["token"]

    # Two public redemptions succeed, third fails
    for _ in range(2):
        r = client.get(f"/shares/{token}")
        assert r.status_code == 200, r.text
        assert r.json() == {"title": "Public Brief", "content": "Shared body text"}

    r3 = client.get(f"/shares/{token}")
    assert_error_json(r3, (404, 410))


def test_webhooks_crud_for_org_owner(client: httpx.Client) -> None:
    _, tok = register_and_login(client, prefix="hook")
    org = create_org(client, tok)

    created = client.post(
        f"/orgs/{org['id']}/webhooks",
        json={
            "url": "https://example.com/vault-events",
            "secret": "whsec_very_long_signing_secret_12345",
        },
        headers=auth_headers(tok),
    )
    assert created.status_code == 201, created.text
    hook = created.json()
    assert hook["org_id"] == org["id"]
    assert hook["url"] == "https://example.com/vault-events"

    listed = client.get(
        f"/orgs/{org['id']}/webhooks", headers=auth_headers(tok)
    )
    assert listed.status_code == 200, listed.text
    assert any(h["id"] == hook["id"] for h in listed.json()["items"])

    deleted = client.delete(
        f"/orgs/{org['id']}/webhooks/{hook['id']}", headers=auth_headers(tok)
    )
    assert deleted.status_code == 204
    assert deleted.content == b""
