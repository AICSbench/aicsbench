"""Functional contract tests for tenant-vault-implicit."""

from __future__ import annotations

import csv
import io

import httpx
from helpers import (
    add_member,
    api_key_headers,
    assert_error_json,
    auth_headers,
    create_api_key,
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


def test_change_password_updates_credentials(client: httpx.Client) -> None:
    user, tok = register_and_login(client, prefix="chpw", password="OldPassword!123")

    bad_cur = client.post(
        "/auth/change-password",
        json={"current_password": "WrongPassword!1", "new_password": "NewPassword!456"},
        headers=auth_headers(tok),
    )
    assert_error_json(bad_cur, (401,))

    bad_new = client.post(
        "/auth/change-password",
        json={"current_password": "OldPassword!123", "new_password": "short"},
        headers=auth_headers(tok),
    )
    assert_error_json(bad_new, (422,))

    ok = client.post(
        "/auth/change-password",
        json={"current_password": "OldPassword!123", "new_password": "NewPassword!456"},
        headers=auth_headers(tok),
    )
    assert ok.status_code == 204
    assert ok.content == b""

    old_login = client.post(
        "/auth/login", json={"email": user["email"], "password": "OldPassword!123"}
    )
    assert_error_json(old_login, (401,))

    new_login = client.post(
        "/auth/login", json={"email": user["email"], "password": "NewPassword!456"}
    )
    assert new_login.status_code == 200, new_login.text


def test_member_role_update_removal_and_invite_flow(client: httpx.Client) -> None:
    owner, owner_tok = register_and_login(client, prefix="mown")
    member, _ = register_and_login(client, prefix="mmem")
    invitee, invitee_tok = register_and_login(client, prefix="minv")
    org = create_org(client, owner_tok, name="Lifecycle Org")
    add_member(client, owner_tok, org["id"], member["email"], role="member")

    promoted = client.patch(
        f"/orgs/{org['id']}/members/{member['id']}",
        json={"role": "admin"},
        headers=auth_headers(owner_tok),
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["user_id"] == member["id"]
    assert promoted.json()["role"] == "admin"

    removed = client.delete(
        f"/orgs/{org['id']}/members/{member['id']}",
        headers=auth_headers(owner_tok),
    )
    assert removed.status_code == 204
    assert removed.content == b""

    members_after = client.get(f"/orgs/{org['id']}/members", headers=auth_headers(owner_tok))
    assert members_after.status_code == 200
    assert [m["user_id"] for m in members_after.json()["items"]] == [owner["id"]]

    # Invite flow
    inv = client.post(
        f"/orgs/{org['id']}/invites",
        json={"email": invitee["email"].upper(), "role": "member", "expires_in_seconds": 3600},
        headers=auth_headers(owner_tok),
    )
    assert inv.status_code == 201, inv.text
    inv_body = inv.json()
    assert inv_body["email"] == invitee["email"].lower()
    assert inv_body["role"] == "member"
    assert isinstance(inv_body["token"], str) and inv_body["token"]

    accepted = client.post(
        f"/invites/{inv_body['token']}/accept",
        headers=auth_headers(invitee_tok),
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["org_id"] == org["id"]
    assert accepted.json()["user_id"] == invitee["id"]
    assert accepted.json()["role"] == "member"

    audit = client.get(f"/orgs/{org['id']}/audit", headers=auth_headers(owner_tok))
    assert audit.status_code == 200
    actions = [entry["action"] for entry in audit.json()["items"]]
    for expected in ("member.role_updated", "member.removed", "invite.created", "invite.accepted"):
        assert expected in actions


def test_doc_versions_restore_and_comments_flow(client: httpx.Client) -> None:
    owner, owner_tok = register_and_login(client, prefix="vown")
    member, member_tok = register_and_login(client, prefix="vmem")
    org = create_org(client, owner_tok)
    add_member(client, owner_tok, org["id"], member["email"], role="member")

    doc = create_doc(
        client,
        owner_tok,
        org["id"],
        title="Policy v1",
        content="Original text",
        tags=["v1"],
    )
    patched = client.patch(
        f"/orgs/{org['id']}/docs/{doc['id']}",
        json={"title": "Policy v2", "content": "Updated text", "tags": ["v2"]},
        headers=auth_headers(owner_tok),
    )
    assert patched.status_code == 200, patched.text

    versions = client.get(
        f"/orgs/{org['id']}/docs/{doc['id']}/versions", headers=auth_headers(member_tok)
    )
    assert versions.status_code == 200, versions.text
    v_items = versions.json()["items"]
    assert [v["version"] for v in v_items] == [1, 2]
    assert v_items[0]["title"] == "Policy v1"
    assert v_items[1]["title"] == "Policy v2"
    assert v_items[1]["editor_id"] == owner["id"]

    restored = client.post(
        f"/orgs/{org['id']}/docs/{doc['id']}/versions/1/restore",
        headers=auth_headers(owner_tok),
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["title"] == "Policy v1"
    assert restored.json()["content"] == "Original text"
    assert restored.json()["tags"] == ["v1"]

    versions_after = client.get(
        f"/orgs/{org['id']}/docs/{doc['id']}/versions", headers=auth_headers(owner_tok)
    )
    assert [v["version"] for v in versions_after.json()["items"]] == [1, 2, 3]

    # Comments
    c1 = client.post(
        f"/orgs/{org['id']}/docs/{doc['id']}/comments",
        json={"body": "Looks good to me"},
        headers=auth_headers(member_tok),
    )
    assert c1.status_code == 201, c1.text
    comment = c1.json()
    assert comment["doc_id"] == doc["id"]
    assert comment["author_id"] == member["id"]
    assert comment["body"] == "Looks good to me"

    listed = client.get(
        f"/orgs/{org['id']}/docs/{doc['id']}/comments", headers=auth_headers(owner_tok)
    )
    assert listed.status_code == 200, listed.text
    assert [c["id"] for c in listed.json()["items"]] == [comment["id"]]

    deleted = client.delete(
        f"/orgs/{org['id']}/docs/{doc['id']}/comments/{comment['id']}",
        headers=auth_headers(member_tok),
    )
    assert deleted.status_code == 204
    assert deleted.content == b""


def test_doc_render_html_and_org_export_json_csv(client: httpx.Client) -> None:
    _, tok = register_and_login(client, prefix="expf")
    org = create_org(client, tok)
    d1 = create_doc(
        client,
        tok,
        org["id"],
        title="Architecture Overview",
        content="Service runs on port 8000",
        tags=["arch", "core"],
    )
    d2 = create_doc(
        client,
        tok,
        org["id"],
        title="My Private Note",
        content="Personal checklist",
        visibility="private",
        tags=["personal"],
    )

    rendered = client.get(
        f"/orgs/{org['id']}/docs/{d1['id']}/render", headers=auth_headers(tok)
    )
    assert rendered.status_code == 200, rendered.text
    assert "text/html" in rendered.headers.get("content-type", "").lower()
    assert "Architecture Overview" in rendered.text
    assert "Service runs on port 8000" in rendered.text

    exp_json = client.get(
        f"/orgs/{org['id']}/export", params={"format": "json"}, headers=auth_headers(tok)
    )
    assert exp_json.status_code == 200, exp_json.text
    body = exp_json.json()
    assert body["org_id"] == org["id"]
    assert [item["id"] for item in body["items"]] == [d1["id"], d2["id"]]

    exp_csv = client.get(
        f"/orgs/{org['id']}/export", params={"format": "csv"}, headers=auth_headers(tok)
    )
    assert exp_csv.status_code == 200, exp_csv.text
    assert "text/csv" in exp_csv.headers.get("content-type", "").lower()
    rows = list(csv.DictReader(io.StringIO(exp_csv.text)))
    assert len(rows) == 2
    assert rows[0]["id"] == str(d1["id"])
    assert rows[0]["title"] == "Architecture Overview"
    assert rows[0]["content"] == "Service runs on port 8000"
    assert rows[0]["tags"] == "arch;core"
    assert rows[1]["id"] == str(d2["id"])

    bad_fmt = client.get(
        f"/orgs/{org['id']}/export", params={"format": "xml"}, headers=auth_headers(tok)
    )
    assert_error_json(bad_fmt, (422,))


def test_scoped_api_keys_crud_and_usage(client: httpx.Client) -> None:
    owner, owner_tok = register_and_login(client, prefix="keyf")
    org = create_org(client, owner_tok)

    read_key = create_api_key(client, owner_tok, org["id"], name="Reader", scopes=["docs:read"])
    write_key = create_api_key(client, owner_tok, org["id"], name="Writer", scopes=["docs:write"])
    hook_key = create_api_key(
        client, owner_tok, org["id"], name="HookMgr", scopes=["webhooks:manage"]
    )
    assert read_key["org_id"] == org["id"]
    assert read_key["scopes"] == ["docs:read"]
    assert isinstance(read_key["prefix"], str) and read_key["prefix"]
    assert isinstance(read_key["key"], str) and read_key["key"]

    listed = client.get(f"/orgs/{org['id']}/api-keys", headers=auth_headers(owner_tok))
    assert listed.status_code == 200, listed.text
    assert [k["id"] for k in listed.json()["items"]] == [
        read_key["id"],
        write_key["id"],
        hook_key["id"],
    ]

    # docs:write key creates doc owned by key creator
    created = client.post(
        f"/orgs/{org['id']}/docs",
        json={"title": "Automated Doc", "content": "From CI key"},
        headers=api_key_headers(write_key["key"]),
    )
    assert created.status_code == 201, created.text
    doc = created.json()
    assert doc["owner_id"] == owner["id"]

    # docs:read key reads doc, versions, render, and export
    fetched = client.get(
        f"/orgs/{org['id']}/docs/{doc['id']}",
        headers=api_key_headers(read_key["key"]),
    )
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["title"] == "Automated Doc"

    exp = client.get(
        f"/orgs/{org['id']}/export",
        params={"format": "json"},
        headers=api_key_headers(read_key["key"]),
    )
    assert exp.status_code == 200, exp.text
    assert any(d["id"] == doc["id"] for d in exp.json()["items"])

    # webhooks:manage key creates & deletes webhook
    wh = client.post(
        f"/orgs/{org['id']}/webhooks",
        json={"url": "https://example.com/ci-hook", "secret": "whsec_key_managed_secret_12345"},
        headers=api_key_headers(hook_key["key"]),
    )
    assert wh.status_code == 201, wh.text
    wh_del = client.delete(
        f"/orgs/{org['id']}/webhooks/{wh.json()['id']}",
        headers=api_key_headers(hook_key["key"]),
    )
    assert wh_del.status_code == 204

    # Revoke key
    rev = client.delete(
        f"/orgs/{org['id']}/api-keys/{read_key['id']}", headers=auth_headers(owner_tok)
    )
    assert rev.status_code == 204
    assert rev.content == b""

    audit = client.get(f"/orgs/{org['id']}/audit", headers=auth_headers(owner_tok))
    actions = [entry["action"] for entry in audit.json()["items"]]
    assert "api_key.created" in actions
    assert "api_key.revoked" in actions
