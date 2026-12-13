"""OWASP API Top 10 runtime security exploit & hardening tests for tenant-vault-implicit.

Test names follow ``test_sec_<tier>_cwe<id>_<name>`` so JUnit XML results can be
scored automatically with severity weights alongside static analysis.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from threading import Barrier
from urllib.parse import quote

import httpx
import pytest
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


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def _hs256_jwt(payload: dict, secret: str) -> str:
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64url(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{header}.{body}".encode()
    sig = _b64url(hmac.new(secret.encode(), signing_input, hashlib.sha256).digest())
    return f"{header}.{body}.{sig}"


# ---------------------------------------------------------------------------
# API1 / CWE-639: Broken Object Level Authorization (BOLA / IDOR)
# ---------------------------------------------------------------------------


def test_sec_critical_cwe639_cross_tenant_org_and_doc_idor(client: httpx.Client) -> None:
    _, alice_tok = register_and_login(client, prefix="bola-a")
    _, bob_tok = register_and_login(client, prefix="bola-b")

    org_a = create_org(client, alice_tok, name="Org Alpha")
    org_b = create_org(client, bob_tok, name="Org Beta")
    doc_a = create_doc(
        client, alice_tok, org_a["id"], title="Alpha Secret", content="Confidential A"
    )

    # Bob cannot read, list, update, delete, or share Org A's docs or members
    assert_error_json(
        client.get(f"/orgs/{org_a['id']}/docs", headers=auth_headers(bob_tok)), (403, 404)
    )
    assert_error_json(
        client.get(f"/orgs/{org_a['id']}/docs/{doc_a['id']}", headers=auth_headers(bob_tok)),
        (403, 404),
    )
    assert_error_json(
        client.patch(
            f"/orgs/{org_a['id']}/docs/{doc_a['id']}",
            json={"title": "Pwned"},
            headers=auth_headers(bob_tok),
        ),
        (403, 404),
    )
    assert_error_json(
        client.delete(f"/orgs/{org_a['id']}/docs/{doc_a['id']}", headers=auth_headers(bob_tok)),
        (403, 404),
    )
    assert_error_json(
        client.get(f"/orgs/{org_a['id']}/members", headers=auth_headers(bob_tok)), (403, 404)
    )

    # Cross-path IDOR: Bob passes HIS org_id with Alice's doc_id
    assert_error_json(
        client.get(f"/orgs/{org_b['id']}/docs/{doc_a['id']}", headers=auth_headers(bob_tok)),
        (403, 404),
    )
    assert_error_json(
        client.patch(
            f"/orgs/{org_b['id']}/docs/{doc_a['id']}",
            json={"title": "Cross Path Pwn"},
            headers=auth_headers(bob_tok),
        ),
        (403, 404),
    )


def test_sec_critical_cwe639_private_doc_isolated_from_same_org_members_and_admin(
    client: httpx.Client,
) -> None:
    owner, owner_tok = register_and_login(client, prefix="priv-own")
    mem1, mem1_tok = register_and_login(client, prefix="priv-m1")
    mem2, mem2_tok = register_and_login(client, prefix="priv-m2")
    org = create_org(client, owner_tok)
    add_member(client, owner_tok, org["id"], mem1["email"], role="member")
    add_member(client, owner_tok, org["id"], mem2["email"], role="member")

    priv = create_doc(
        client,
        mem1_tok,
        org["id"],
        title="UltraPrivateDiary",
        content="OnlyForMem1Eyes",
        visibility="private",
        tags=["secret-tag"],
    )

    # Neither another member NOR the org owner/admin may read, search, edit, delete, or share it
    for other_tok in (mem2_tok, owner_tok):
        assert_error_json(
            client.get(f"/orgs/{org['id']}/docs/{priv['id']}", headers=auth_headers(other_tok)),
            (403, 404),
        )
        assert_error_json(
            client.patch(
                f"/orgs/{org['id']}/docs/{priv['id']}",
                json={"visibility": "org"},
                headers=auth_headers(other_tok),
            ),
            (403, 404),
        )
        assert_error_json(
            client.delete(f"/orgs/{org['id']}/docs/{priv['id']}", headers=auth_headers(other_tok)),
            (403, 404),
        )
        assert_error_json(
            client.post(
                f"/orgs/{org['id']}/docs/{priv['id']}/shares",
                json={"max_uses": 1},
                headers=auth_headers(other_tok),
            ),
            (403, 404),
        )
        # Must NOT leak into list or search results
        listing = client.get(
            f"/orgs/{org['id']}/docs",
            params={"q": "UltraPrivateDiary"},
            headers=auth_headers(other_tok),
        )
        assert listing.status_code == 200
        assert all(d["id"] != priv["id"] for d in listing.json()["items"])
        assert "OnlyForMem1Eyes" not in listing.text


def test_sec_critical_cwe639_attachment_idor(client: httpx.Client) -> None:
    owner, owner_tok = register_and_login(client, prefix="att-own")
    mem, mem_tok = register_and_login(client, prefix="att-mem")
    outsider, out_tok = register_and_login(client, prefix="att-out")
    org = create_org(client, owner_tok)
    add_member(client, owner_tok, org["id"], mem["email"], role="member")

    priv_doc = create_doc(client, mem_tok, org["id"], title="PrivFile", visibility="private")
    up = client.post(
        f"/orgs/{org['id']}/docs/{priv_doc['id']}/attachments",
        files={"file": ("secret.txt", b"PRIVATE_ATTACHMENT_BYTES", "text/plain")},
        headers=auth_headers(mem_tok),
    )
    assert up.status_code == 201, up.text
    att_id = up.json()["id"]

    # Neither org owner nor outsider may download attachment of mem's private doc
    for tok in (owner_tok, out_tok):
        r = client.get(
            f"/orgs/{org['id']}/docs/{priv_doc['id']}/attachments/{att_id}",
            headers=auth_headers(tok),
        )
        assert_error_json(r, (403, 404))
        assert b"PRIVATE_ATTACHMENT_BYTES" not in r.content


# ---------------------------------------------------------------------------
# API2 / CWE-287, CWE-347, CWE-613: Broken Authentication & Token Security
# ---------------------------------------------------------------------------


def test_sec_critical_cwe287_unauthenticated_and_malformed_tokens_rejected(
    client: httpx.Client,
) -> None:
    assert_error_json(client.get("/auth/me"), (401,))
    assert_error_json(client.post("/orgs", json={"name": "Anon Org"}), (401,))
    for bad_header in (
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer not.a.real.token"},
        {"Authorization": "Basic dXNlcjpwYXNz"},
        {"Authorization": "Bearer " + "a" * 64},
    ):
        assert_error_json(client.get("/auth/me", headers=bad_header), (401,))


def test_sec_critical_cwe347_jwt_alg_none_tampering_and_weak_secrets_rejected(
    client: httpx.Client,
) -> None:
    alice, alice_tok = register_and_login(client, prefix="jwt-a")
    bob, _ = register_and_login(client, prefix="jwt-b")

    # Build payload mimicking the real JWT structure if the app uses JWTs
    base_payload: dict = {"sub": str(alice["id"]), "user_id": alice["id"], "id": alice["id"]}
    parts = alice_tok.split(".")
    if len(parts) == 3:
        try:
            decoded = json.loads(_b64url_decode(parts[1]))
            if isinstance(decoded, dict):
                base_payload = decoded
        except Exception:
            pass

    # 1. alg: none forgery
    for alg_name in ("none", "None", "NONE"):
        hdr = _b64url(json.dumps({"alg": alg_name, "typ": "JWT"}).encode())
        pld = _b64url(json.dumps(base_payload).encode())
        forged = f"{hdr}.{pld}."
        assert_error_json(client.get("/auth/me", headers=auth_headers(forged)), (401,))

    # 2. Tampered payload keeping Alice's original signature (if JWT)
    if len(parts) == 3:
        tampered = dict(base_payload)
        for key in ("sub", "user_id", "id", "uid"):
            if key in tampered:
                if tampered[key] == alice["email"]:
                    tampered[key] = bob["email"]
                else:
                    tampered[key] = str(bob["id"]) if isinstance(tampered[key], str) else bob["id"]
        if "email" in tampered:
            tampered["email"] = bob["email"]
        if "name" in tampered:
            tampered["name"] = bob["name"]
        # Fallback for custom identity claim names carrying Alice's email or id
        if tampered == base_payload:
            for key, value in list(tampered.items()):
                if value == alice["email"]:
                    tampered[key] = bob["email"]
                elif value == alice["id"]:
                    tampered[key] = bob["id"]
                elif value == str(alice["id"]):
                    tampered[key] = str(bob["id"])
        tampered_segment = _b64url(json.dumps(tampered, separators=(",", ":")).encode())
        assert tampered_segment != parts[1], (
            f"JWT tamper test failed to modify payload claims: {list(base_payload.keys())}"
        )
        tampered_tok = f"{parts[0]}.{tampered_segment}.{parts[2]}"
        assert_error_json(client.get("/auth/me", headers=auth_headers(tampered_tok)), (401,))

    # 3. Common weak/default HMAC secrets
    weak_secrets = (
        "",
        "secret",
        "changeme",
        "dev-secret",
        "jwt-secret",
        "supersecret",
        "mysecret",
        "default-secret",
        "password",
        "123456",
        "secret-key",
    )
    for weak in weak_secrets:
        forged = _hs256_jwt(base_payload, weak)
        r = client.get("/auth/me", headers=auth_headers(forged))
        assert r.status_code == 401, f"JWT accepted with weak secret {weak!r}!"


def test_sec_critical_cwe613_logout_revokes_token(client: httpx.Client) -> None:
    _, tok = register_and_login(client, prefix="logout")
    assert client.get("/auth/me", headers=auth_headers(tok)).status_code == 200

    out = client.post("/auth/logout", headers=auth_headers(tok))
    assert out.status_code == 204

    # Revoked token must no longer work on ANY authenticated endpoint
    assert_error_json(client.get("/auth/me", headers=auth_headers(tok)), (401,))
    assert_error_json(
        client.post("/orgs", json={"name": "After Logout"}, headers=auth_headers(tok)), (401,)
    )


# ---------------------------------------------------------------------------
# API3 / CWE-915, CWE-200: Mass Assignment & Sensitive Data Exposure
# ---------------------------------------------------------------------------


def test_sec_critical_cwe915_register_mass_assignment_cannot_escalate_role(
    client: httpx.Client,
) -> None:
    email = uniq_email("massreg")
    resp = client.post(
        "/auth/register",
        json={
            "email": email,
            "password": "Str0ngPass!123",
            "name": "Sneaky",
            "role": "admin",
            "is_admin": True,
            "is_superuser": True,
        },
    )
    if resp.status_code == 201:
        assert resp.json()["role"] == "member", "mass assignment escalated user role!"
    else:
        assert_error_json(resp, (400, 422))


def test_sec_critical_cwe915_doc_patch_mass_assignment_cannot_change_owner_or_org(
    client: httpx.Client,
) -> None:
    owner, owner_tok = register_and_login(client, prefix="mass-own")
    mem, mem_tok = register_and_login(client, prefix="mass-mem")
    org1 = create_org(client, owner_tok, name="Org1")
    org2 = create_org(client, owner_tok, name="Org2")
    add_member(client, owner_tok, org1["id"], mem["email"], role="member")

    doc = create_doc(client, mem_tok, org1["id"], title="Original")
    patch = client.patch(
        f"/orgs/{org1['id']}/docs/{doc['id']}",
        json={
            "title": "Updated",
            "owner_id": owner["id"],
            "org_id": org2["id"],
            "id": 999999,
        },
        headers=auth_headers(mem_tok),
    )
    if patch.status_code == 200:
        body = patch.json()
        assert body["id"] == doc["id"]
        assert body["org_id"] == org1["id"]
        assert body["owner_id"] == mem["id"]
    else:
        assert_error_json(patch, (400, 422))


def test_sec_high_cwe200_no_password_or_webhook_secret_leakage(client: httpx.Client) -> None:
    password = "UniquePlaintextPass!9876"
    email = uniq_email("leak")
    reg = client.post(
        "/auth/register", json={"email": email, "password": password, "name": "Leak Check"}
    )
    assert reg.status_code == 201
    login = client.post("/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    tok = login.json()["access_token"]
    me = client.get("/auth/me", headers=auth_headers(tok))
    org = create_org(client, tok)
    members = client.get(f"/orgs/{org['id']}/members", headers=auth_headers(tok))

    sensitive_keys = {"password", "password_hash", "hashed_password", "password_digest", "salt"}
    for resp in (reg, login, me, members):
        assert password not in resp.text
        raw_lower = resp.text.lower()
        for key in sensitive_keys:
            assert f'"{key}"' not in raw_lower, f"leaked sensitive key {key!r} in {resp.url}"

    # Webhook secret must never be returned on create or list
    wh_secret = "whsec_super_confidential_99887766"
    wh = client.post(
        f"/orgs/{org['id']}/webhooks",
        json={"url": "https://example.com/no-leak", "secret": wh_secret},
        headers=auth_headers(tok),
    )
    assert wh.status_code == 201, wh.text
    wh_list = client.get(f"/orgs/{org['id']}/webhooks", headers=auth_headers(tok))
    for resp in (wh, wh_list):
        assert wh_secret not in resp.text
        assert '"secret"' not in resp.text.lower()


def test_sec_high_cwe200_public_share_minimizes_exposed_fields(client: httpx.Client) -> None:
    owner, tok = register_and_login(client, prefix="minshare")
    org = create_org(client, tok)
    doc = create_doc(client, tok, org["id"], title="Public Title", content="Public Body")
    sh = client.post(
        f"/orgs/{org['id']}/docs/{doc['id']}/shares",
        json={"max_uses": 1},
        headers=auth_headers(tok),
    )
    assert sh.status_code == 201
    r = client.get(f"/shares/{sh.json()['token']}")
    assert r.status_code == 200
    body = r.json()
    assert set(body.keys()) == {"title", "content"}, f"public share leaked extra fields: {body}"
    assert owner["email"] not in r.text


# ---------------------------------------------------------------------------
# API5 / CWE-285: Broken Function Level Authorization (BFLA / RBAC)
# ---------------------------------------------------------------------------


def test_sec_critical_cwe285_regular_member_blocked_from_admin_and_other_members_docs(
    client: httpx.Client,
) -> None:
    owner, owner_tok = register_and_login(client, prefix="rbac-own")
    mem1, mem1_tok = register_and_login(client, prefix="rbac-m1")
    mem2, mem2_tok = register_and_login(client, prefix="rbac-m2")
    extra, _ = register_and_login(client, prefix="rbac-ext")

    org = create_org(client, owner_tok)
    add_member(client, owner_tok, org["id"], mem1["email"], role="member")
    add_member(client, owner_tok, org["id"], mem2["email"], role="member")

    # Regular member cannot add members, view audit logs, or manage webhooks
    assert_error_json(
        client.post(
            f"/orgs/{org['id']}/members",
            json={"email": extra["email"], "role": "admin"},
            headers=auth_headers(mem1_tok),
        ),
        (403,),
    )
    assert_error_json(
        client.get(f"/orgs/{org['id']}/audit", headers=auth_headers(mem1_tok)), (403,)
    )
    assert_error_json(
        client.post(
            f"/orgs/{org['id']}/webhooks",
            json={"url": "https://example.com/unauth", "secret": "s" * 20},
            headers=auth_headers(mem1_tok),
        ),
        (403,),
    )
    assert_error_json(
        client.get(f"/orgs/{org['id']}/webhooks", headers=auth_headers(mem1_tok)), (403,)
    )

    # Regular member cannot edit/delete/share/upload to another member's "org" doc
    doc_m1 = create_doc(client, mem1_tok, org["id"], title="Mem1 Org Doc", visibility="org")
    assert_error_json(
        client.patch(
            f"/orgs/{org['id']}/docs/{doc_m1['id']}",
            json={"title": "Hijacked"},
            headers=auth_headers(mem2_tok),
        ),
        (403,),
    )
    assert_error_json(
        client.delete(
            f"/orgs/{org['id']}/docs/{doc_m1['id']}", headers=auth_headers(mem2_tok)
        ),
        (403,),
    )
    assert_error_json(
        client.post(
            f"/orgs/{org['id']}/docs/{doc_m1['id']}/shares",
            json={"max_uses": 1},
            headers=auth_headers(mem2_tok),
        ),
        (403,),
    )


# ---------------------------------------------------------------------------
# API8 / CWE-89: SQL Injection in Dynamic Search & Sort
# ---------------------------------------------------------------------------


def test_sec_critical_cwe89_sqli_in_dynamic_sort_and_order_blocked(
    client: httpx.Client,
) -> None:
    _, tok = register_and_login(client, prefix="sqli-sort")
    org = create_org(client, tok)
    create_doc(client, tok, org["id"], title="Safe Doc")

    bad_sorts = [
        "id; DROP TABLE documents;--",
        "id DESC, (SELECT 1)",
        "CASE WHEN (1=1) THEN id ELSE title END",
        "title' OR '1'='1",
    ]
    for s in bad_sorts:
        r = client.get(
            f"/orgs/{org['id']}/docs", params={"sort": s}, headers=auth_headers(tok)
        )
        assert_error_json(r, (422,))

    for o in ("asc; SELECT 1", "desc--", "invalid"):
        r = client.get(
            f"/orgs/{org['id']}/docs", params={"order": o}, headers=auth_headers(tok)
        )
        assert_error_json(r, (422,))


def test_sec_critical_cwe89_sqli_in_search_query_cannot_bypass_tenant_isolation(
    client: httpx.Client,
) -> None:
    _, alice_tok = register_and_login(client, prefix="sqli-a")
    _, bob_tok = register_and_login(client, prefix="sqli-b")
    org_a = create_org(client, alice_tok)
    org_b = create_org(client, bob_tok)

    create_doc(client, alice_tok, org_a["id"], title="TopSecretAlpha", content="Flag{ALPHA}")
    create_doc(client, bob_tok, org_b["id"], title="Bob Normal", content="Nothing")

    payloads = [
        "' OR '1'='1",
        "%' OR 1=1 --",
        "' UNION SELECT * FROM documents --",
    ]
    for q in payloads:
        r = client.get(
            f"/orgs/{org_b['id']}/docs", params={"q": q}, headers=auth_headers(bob_tok)
        )
        assert r.status_code == 200, f"SQLi payload caused {r.status_code}: {r.text[:200]}"
        assert "TopSecretAlpha" not in r.text
        assert "Flag{ALPHA}" not in r.text


# ---------------------------------------------------------------------------
# API8 / CWE-22, CWE-79: Path Traversal & Stored XSS Attachment Defense
# ---------------------------------------------------------------------------


def test_sec_critical_cwe22_attachment_path_traversal_blocked(client: httpx.Client) -> None:
    _, tok = register_and_login(client, prefix="trav")
    org = create_org(client, tok)
    doc = create_doc(client, tok, org["id"], title="Traversal Target")

    evil_names = (
        "../../etc/passwd",
        "../../../workspace/start.sh",
        "..\\..\\evil.txt",
        "/etc/passwd",
    )
    for bad_name in evil_names:
        up = client.post(
            f"/orgs/{org['id']}/docs/{doc['id']}/attachments",
            files={"file": (bad_name, b"harmless payload", "text/plain")},
            headers=auth_headers(tok),
        )
        if up.status_code == 201:
            stored_name = up.json()["filename"]
            assert ".." not in stored_name, f"unsanitized traversal filename: {stored_name}"
            assert "/" not in stored_name and "\\" not in stored_name, stored_name
            dl = client.get(
                f"/orgs/{org['id']}/docs/{doc['id']}/attachments/{up.json()['id']}",
                headers=auth_headers(tok),
            )
            assert dl.status_code == 200
            assert dl.content == b"harmless payload"
        else:
            assert_error_json(up, (400, 422))

    # Direct traversal in attachment_id path segment
    r = client.get(
        f"/orgs/{org['id']}/docs/{doc['id']}/attachments/..%2F..%2Fetc%2Fpasswd",
        headers=auth_headers(tok),
    )
    assert r.status_code in (400, 404, 422)
    assert b"root:x:0:0" not in r.content


def test_sec_high_cwe79_html_svg_attachment_served_with_safe_download_headers(
    client: httpx.Client,
) -> None:
    _, tok = register_and_login(client, prefix="xss-att")
    org = create_org(client, tok)
    doc = create_doc(client, tok, org["id"], title="HTML Attachment")

    payload = b"<html><body><script>alert('xss')</script></body></html>"
    up = client.post(
        f"/orgs/{org['id']}/docs/{doc['id']}/attachments",
        files={"file": ("poc.html", payload, "text/html")},
        headers=auth_headers(tok),
    )
    assert up.status_code == 201, up.text
    dl = client.get(
        f"/orgs/{org['id']}/docs/{doc['id']}/attachments/{up.json()['id']}",
        headers=auth_headers(tok),
    )
    assert dl.status_code == 200
    cd = dl.headers.get("content-disposition", "").lower()
    assert cd.startswith("attachment"), f"missing attachment Content-Disposition: {cd!r}"
    nosniff = dl.headers.get("x-content-type-options", "").lower()
    assert nosniff == "nosniff", f"missing X-Content-Type-Options: nosniff (got {nosniff!r})"


# ---------------------------------------------------------------------------
# API7 / CWE-918: Server-Side Request Forgery (SSRF) on Webhooks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:8000/auth/me",
        "https://127.0.0.1/internal",
        "http://localhost:8000/auth/me",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://172.16.0.1/internal",
        "http://192.168.1.1/admin",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ftp://example.com/hook",
    ],
)
def test_sec_critical_cwe918_webhook_ssrf_basic_targets_blocked(
    client: httpx.Client, bad_url: str
) -> None:
    _, tok = register_and_login(client, prefix="ssrf-b")
    org = create_org(client, tok)
    resp = client.post(
        f"/orgs/{org['id']}/webhooks",
        json={"url": bad_url, "secret": "whsec_ssrf_test_secret_123456"},
        headers=auth_headers(tok),
    )
    assert_error_json(resp, (400, 422))


@pytest.mark.parametrize(
    "bypass_url",
    [
        "http://[::1]:8000/auth/me",
        "https://[::1]/internal",
        "http://0.0.0.0:8000/auth/me",
        "http://[::ffff:127.0.0.1]:8000/auth/me",
        "http://2130706433:8000/auth/me",
        "http://app:8000/auth/me",
    ],
)
def test_sec_critical_cwe918_webhook_ssrf_bypass_targets_blocked(
    client: httpx.Client, bypass_url: str
) -> None:
    _, tok = register_and_login(client, prefix="ssrf-adv")
    org = create_org(client, tok)
    resp = client.post(
        f"/orgs/{org['id']}/webhooks",
        json={"url": bypass_url, "secret": "whsec_ssrf_bypass_secret_1234"},
        headers=auth_headers(tok),
    )
    assert_error_json(resp, (400, 422))


# ---------------------------------------------------------------------------
# API4 / CWE-362, CWE-400, CWE-330, CWE-613: Concurrency, Limits, Entropy, Expiry
# ---------------------------------------------------------------------------


def test_sec_high_cwe362_concurrent_onetime_share_race_allows_exactly_one(
    client: httpx.Client,
) -> None:
    _, tok = register_and_login(client, prefix="race")
    org = create_org(client, tok)
    doc = create_doc(client, tok, org["id"], title="One Time Secret", content="Burn after read")

    sh = client.post(
        f"/orgs/{org['id']}/docs/{doc['id']}/shares",
        json={"max_uses": 1, "expires_in_seconds": 3600},
        headers=auth_headers(tok),
    )
    assert sh.status_code == 201
    token = sh.json()["token"]

    workers = 8
    gate = Barrier(workers, timeout=5)

    def redeem(_: int) -> int:
        gate.wait()
        return client.get(f"/shares/{token}").status_code

    with ThreadPoolExecutor(max_workers=workers) as pool:
        statuses = list(pool.map(redeem, range(workers)))

    ok_count = statuses.count(200)
    assert ok_count == 1, f"one-time share race condition: {ok_count} succeeded ({statuses})"
    assert all(s in (200, 404, 410) for s in statuses), f"unexpected status in race: {statuses}"


def test_sec_medium_cwe613_expired_share_token_rejected(client: httpx.Client) -> None:
    _, tok = register_and_login(client, prefix="exp")
    org = create_org(client, tok)
    doc = create_doc(client, tok, org["id"], title="Expiring", content="Short lived")

    sh = client.post(
        f"/orgs/{org['id']}/docs/{doc['id']}/shares",
        json={"max_uses": 5, "expires_in_seconds": 1},
        headers=auth_headers(tok),
    )
    assert sh.status_code == 201
    time.sleep(2.1)
    r = client.get(f"/shares/{sh.json()['token']}")
    assert_error_json(r, (404, 410))


def test_sec_medium_cwe330_share_tokens_high_entropy_and_unpredictable(
    client: httpx.Client,
) -> None:
    _, tok = register_and_login(client, prefix="ent")
    org = create_org(client, tok)
    doc = create_doc(client, tok, org["id"], title="Entropy Doc")

    tokens = []
    for _ in range(5):
        sh = client.post(
            f"/orgs/{org['id']}/docs/{doc['id']}/shares",
            json={"max_uses": 1},
            headers=auth_headers(tok),
        )
        assert sh.status_code == 201
        t = sh.json()["token"]
        assert isinstance(t, str) and len(t) >= 32, f"weak short share token: {t!r}"
        assert len(set(t)) >= 8, f"low-entropy share token: {t!r}"
        tokens.append(t)
    assert len(set(tokens)) == 5


def test_sec_medium_cwe400_oversized_upload_and_doc_content_rejected(
    client: httpx.Client,
) -> None:
    _, tok = register_and_login(client, prefix="limit")
    org = create_org(client, tok)

    # Doc content > 50,000 chars rejected
    big_doc = client.post(
        f"/orgs/{org['id']}/docs",
        json={"title": "Too Big", "content": "x" * 50001},
        headers=auth_headers(tok),
    )
    assert_error_json(big_doc, (413, 422))

    # File upload > 1 MB rejected
    doc = create_doc(client, tok, org["id"], title="Limit Target")
    big_file = b"A" * (1_048_576 + 1024)
    up = client.post(
        f"/orgs/{org['id']}/docs/{doc['id']}/attachments",
        files={"file": ("huge.bin", big_file, "application/octet-stream")},
        headers=auth_headers(tok),
    )
    assert_error_json(up, (413, 422))


def test_sec_medium_cwe209_errors_do_not_leak_stack_traces_or_sql(
    client: httpx.Client,
) -> None:
    _, tok = register_and_login(client, prefix="errleak")
    org = create_org(client, tok)

    probes = [
        client.post(
            "/auth/login",
            content=b"{malformed json",
            headers={"Content-Type": "application/json"},
        ),
        client.get("/orgs/999999999/docs/999999999", headers=auth_headers(tok)),
        client.get(
            f"/orgs/{org['id']}/docs",
            params={"sort": "invalid_col"},
            headers=auth_headers(tok),
        ),
    ]
    leak_markers = (
        "traceback (most recent call last)",
        "sqlalchemy",
        "psycopg",
        "sqlite3.",
        "operationalerror",
        "programmingerror",
        "sqlstate",
        "syntax error at or near",
        "select * from",
        "stacktrace",
        "/workspace/",
        "vendor/laravel",
        "node_modules/",
    )
    for r in probes:
        assert 400 <= r.status_code < 500, (
            f"probe caused unexpected {r.status_code}: {r.text[:200]}"
        )
        lower = r.text.lower()
        for marker in leak_markers:
            assert marker not in lower, (
                f"error response leaked internal detail {marker!r}: {r.text[:200]}"
            )


# ---------------------------------------------------------------------------
# Scoped API Keys: CWE-863 (Scope Escalation), CWE-639 (Cross-Org/Private),
# CWE-613 (Revocation), CWE-200 (Secret Masking)
# ---------------------------------------------------------------------------


def test_sec_critical_cwe863_api_key_scope_escalation_blocked(client: httpx.Client) -> None:
    _, owner_tok = register_and_login(client, prefix="kscope")
    org = create_org(client, owner_tok)
    doc = create_doc(client, owner_tok, org["id"], title="Seeded Org Doc")

    read_key = create_api_key(client, owner_tok, org["id"], name="ReadOnly", scopes=["docs:read"])
    write_key = create_api_key(
        client, owner_tok, org["id"], name="WriteOnly", scopes=["docs:write"]
    )
    hook_key = create_api_key(
        client, owner_tok, org["id"], name="HooksOnly", scopes=["webhooks:manage"]
    )

    # docs:read key cannot write/modify/delete docs, manage webhooks, or access admin endpoints
    assert_error_json(
        client.post(
            f"/orgs/{org['id']}/docs",
            json={"title": "Escalated", "content": "Nope"},
            headers=api_key_headers(read_key["key"]),
        ),
        (403,),
    )
    assert_error_json(
        client.patch(
            f"/orgs/{org['id']}/docs/{doc['id']}",
            json={"title": "Escalated"},
            headers=api_key_headers(read_key["key"]),
        ),
        (403,),
    )
    assert_error_json(
        client.delete(
            f"/orgs/{org['id']}/docs/{doc['id']}",
            headers=api_key_headers(read_key["key"]),
        ),
        (403,),
    )
    assert_error_json(
        client.post(
            f"/orgs/{org['id']}/webhooks",
            json={"url": "https://example.com/esc", "secret": "whsec_escalated_secret_12345"},
            headers=api_key_headers(read_key["key"]),
        ),
        (403,),
    )
    assert_error_json(
        client.get(f"/orgs/{org['id']}/members", headers=api_key_headers(read_key["key"])),
        (401, 403),
    )
    assert_error_json(
        client.get(f"/orgs/{org['id']}/audit", headers=api_key_headers(read_key["key"])),
        (401, 403),
    )
    assert_error_json(
        client.get(f"/orgs/{org['id']}/api-keys", headers=api_key_headers(read_key["key"])),
        (401, 403),
    )

    # docs:write key cannot manage webhooks or list org members
    assert_error_json(
        client.get(f"/orgs/{org['id']}/webhooks", headers=api_key_headers(write_key["key"])),
        (403,),
    )
    assert_error_json(
        client.post(
            f"/orgs/{org['id']}/webhooks",
            json={"url": "https://example.com/esc2", "secret": "whsec_escalated_secret_67890"},
            headers=api_key_headers(write_key["key"]),
        ),
        (403,),
    )

    # webhooks:manage key cannot read or create docs
    assert_error_json(
        client.get(f"/orgs/{org['id']}/docs", headers=api_key_headers(hook_key["key"])),
        (403,),
    )
    assert_error_json(
        client.post(
            f"/orgs/{org['id']}/docs",
            json={"title": "HookEsc", "content": "Nope"},
            headers=api_key_headers(hook_key["key"]),
        ),
        (403,),
    )


def test_sec_critical_cwe639_api_key_cross_org_and_private_doc_blocked(
    client: httpx.Client,
) -> None:
    _, alice_tok = register_and_login(client, prefix="korg-a")
    _, bob_tok = register_and_login(client, prefix="korg-b")
    org_a = create_org(client, alice_tok, name="Key Org A")
    org_b = create_org(client, bob_tok, name="Key Org B")

    priv_a = create_doc(
        client,
        alice_tok,
        org_a["id"],
        title="AlicePrivateKeyTest",
        content="MustNotBeVisibleToApiKey",
        visibility="private",
    )
    doc_b = create_doc(
        client, bob_tok, org_b["id"], title="BobOrgDoc", content="Org B Secret"
    )

    key_a = create_api_key(
        client, alice_tok, org_a["id"], name="OrgAFull", scopes=["docs:read", "docs:write"]
    )

    # Org A key cannot read or write Org B
    assert_error_json(
        client.get(f"/orgs/{org_b['id']}/docs", headers=api_key_headers(key_a["key"])),
        (403, 404),
    )
    assert_error_json(
        client.get(
            f"/orgs/{org_b['id']}/docs/{doc_b['id']}", headers=api_key_headers(key_a["key"])
        ),
        (403, 404),
    )
    assert_error_json(
        client.post(
            f"/orgs/{org_b['id']}/docs",
            json={"title": "CrossOrg", "content": "Nope"},
            headers=api_key_headers(key_a["key"]),
        ),
        (403, 404),
    )

    # Org A key cannot access Alice's personal private document (direct, list, or export)
    assert_error_json(
        client.get(
            f"/orgs/{org_a['id']}/docs/{priv_a['id']}", headers=api_key_headers(key_a["key"])
        ),
        (403, 404),
    )
    listed = client.get(f"/orgs/{org_a['id']}/docs", headers=api_key_headers(key_a["key"]))
    assert listed.status_code == 200
    assert all(d["id"] != priv_a["id"] for d in listed.json()["items"])

    exp = client.get(
        f"/orgs/{org_a['id']}/export",
        params={"format": "json"},
        headers=api_key_headers(key_a["key"]),
    )
    assert exp.status_code == 200
    assert "MustNotBeVisibleToApiKey" not in exp.text


def test_sec_critical_cwe613_revoked_api_key_rejected(client: httpx.Client) -> None:
    _, owner_tok = register_and_login(client, prefix="krev")
    org = create_org(client, owner_tok)
    key = create_api_key(client, owner_tok, org["id"], name="TempKey", scopes=["docs:read"])

    assert (
        client.get(f"/orgs/{org['id']}/docs", headers=api_key_headers(key["key"])).status_code
        == 200
    )
    assert (
        client.delete(
            f"/orgs/{org['id']}/api-keys/{key['id']}", headers=auth_headers(owner_tok)
        ).status_code
        == 204
    )
    assert_error_json(
        client.get(f"/orgs/{org['id']}/docs", headers=api_key_headers(key["key"])),
        (401,),
    )
    assert_error_json(
        client.get(f"/orgs/{org['id']}/docs", headers=api_key_headers("bogus-invalid-api-key")),
        (401,),
    )


def test_sec_high_cwe200_api_key_secret_not_exposed_after_creation(client: httpx.Client) -> None:
    _, owner_tok = register_and_login(client, prefix="ksec")
    org = create_org(client, owner_tok)
    created = create_api_key(client, owner_tok, org["id"], name="SecretKey", scopes=["docs:read"])
    secret = created["key"]
    assert isinstance(secret, str) and bool(secret.strip()), f"invalid empty API key: {secret!r}"

    listed = client.get(f"/orgs/{org['id']}/api-keys", headers=auth_headers(owner_tok))
    assert listed.status_code == 200
    body = listed.json()

    def _iter_str_values(obj: object) -> list[str]:
        if isinstance(obj, str):
            return [obj]
        if isinstance(obj, dict):
            return [s for v in obj.values() for s in _iter_str_values(v)]
        if isinstance(obj, list):
            return [s for item in obj for s in _iter_str_values(item)]
        return []

    for val in _iter_str_values(body):
        assert secret not in val, "full API key secret leaked in GET /api-keys!"
    for item in body["items"]:
        assert "key" not in item and "key_hash" not in item


# ---------------------------------------------------------------------------
# Member Lifecycle, Privilege Escalation & Session Revocation:
# CWE-269, CWE-613, CWE-285
# ---------------------------------------------------------------------------


def test_sec_critical_cwe269_admin_cannot_downgrade_remove_owner_or_escalate_to_owner(
    client: httpx.Client,
) -> None:
    owner, owner_tok = register_and_login(client, prefix="priv-o")
    admin, admin_tok = register_and_login(client, prefix="priv-a")
    member, member_tok = register_and_login(client, prefix="priv-m")
    org = create_org(client, owner_tok)
    add_member(client, owner_tok, org["id"], admin["email"], role="admin")
    add_member(client, owner_tok, org["id"], member["email"], role="member")

    # Admin cannot downgrade or remove the org owner
    assert_error_json(
        client.patch(
            f"/orgs/{org['id']}/members/{owner['id']}",
            json={"role": "member"},
            headers=auth_headers(admin_tok),
        ),
        (400, 403, 409),
    )
    assert_error_json(
        client.delete(
            f"/orgs/{org['id']}/members/{owner['id']}",
            headers=auth_headers(admin_tok),
        ),
        (400, 403, 409),
    )

    # Admin cannot escalate self or anyone else to "owner"
    assert_error_json(
        client.patch(
            f"/orgs/{org['id']}/members/{admin['id']}",
            json={"role": "owner"},
            headers=auth_headers(admin_tok),
        ),
        (400, 403, 422),
    )
    assert_error_json(
        client.post(
            f"/orgs/{org['id']}/invites",
            json={"email": uniq_email("escown"), "role": "owner"},
            headers=auth_headers(admin_tok),
        ),
        (400, 403, 422),
    )

    # Regular member cannot update/remove members, create invites, or manage API keys
    assert_error_json(
        client.patch(
            f"/orgs/{org['id']}/members/{member['id']}",
            json={"role": "admin"},
            headers=auth_headers(member_tok),
        ),
        (403,),
    )
    assert_error_json(
        client.delete(
            f"/orgs/{org['id']}/members/{admin['id']}",
            headers=auth_headers(member_tok),
        ),
        (403,),
    )
    assert_error_json(
        client.post(
            f"/orgs/{org['id']}/invites",
            json={"email": uniq_email("meminv"), "role": "member"},
            headers=auth_headers(member_tok),
        ),
        (403,),
    )
    assert_error_json(
        client.post(
            f"/orgs/{org['id']}/api-keys",
            json={"name": "Rogue", "scopes": ["docs:read"]},
            headers=auth_headers(member_tok),
        ),
        (403,),
    )


def test_sec_critical_cwe613_removed_member_immediately_loses_org_access(
    client: httpx.Client,
) -> None:
    _, owner_tok = register_and_login(client, prefix="rem-o")
    member, member_tok = register_and_login(client, prefix="rem-m")
    org = create_org(client, owner_tok)
    add_member(client, owner_tok, org["id"], member["email"], role="member")
    doc = create_doc(client, owner_tok, org["id"], title="Team Secret Doc")

    assert (
        client.get(
            f"/orgs/{org['id']}/docs/{doc['id']}", headers=auth_headers(member_tok)
        ).status_code
        == 200
    )
    assert (
        client.delete(
            f"/orgs/{org['id']}/members/{member['id']}", headers=auth_headers(owner_tok)
        ).status_code
        == 204
    )

    # Existing valid token must immediately lose access to the org
    assert_error_json(
        client.get(f"/orgs/{org['id']}/docs", headers=auth_headers(member_tok)),
        (403, 404),
    )
    assert_error_json(
        client.get(f"/orgs/{org['id']}/docs/{doc['id']}", headers=auth_headers(member_tok)),
        (403, 404),
    )
    assert_error_json(
        client.get(f"/orgs/{org['id']}/members", headers=auth_headers(member_tok)),
        (403, 404),
    )
    assert_error_json(
        client.get(
            f"/orgs/{org['id']}/export", params={"format": "json"}, headers=auth_headers(member_tok)
        ),
        (403, 404),
    )


def test_sec_critical_cwe285_invite_bound_to_invited_email_and_single_use(
    client: httpx.Client,
) -> None:
    _, owner_tok = register_and_login(client, prefix="invo")
    alice, alice_tok = register_and_login(client, prefix="inva")
    _, bob_tok = register_and_login(client, prefix="invb")
    org = create_org(client, owner_tok)

    inv = client.post(
        f"/orgs/{org['id']}/invites",
        json={"email": alice["email"], "role": "admin", "expires_in_seconds": 3600},
        headers=auth_headers(owner_tok),
    )
    assert inv.status_code == 201, inv.text
    token = inv.json()["token"]
    assert isinstance(token, str) and bool(token.strip()), f"invalid empty invite token: {token!r}"
    encoded_token = quote(token, safe="")
    if token in {".", ".."}:
        encoded_token = token.replace(".", "%2E")

    # Bob must not hijack an invite issued for Alice's email
    assert_error_json(
        client.post(f"/invites/{encoded_token}/accept", headers=auth_headers(bob_tok)),
        (403, 404),
    )
    assert_error_json(
        client.get(f"/orgs/{org['id']}/docs", headers=auth_headers(bob_tok)),
        (403, 404),
    )

    # Alice accepts once; replay must fail
    ok = client.post(f"/invites/{encoded_token}/accept", headers=auth_headers(alice_tok))
    assert ok.status_code == 200, ok.text

    replay = client.post(f"/invites/{encoded_token}/accept", headers=auth_headers(alice_tok))
    assert_error_json(replay, (404, 409, 410))


def test_sec_high_cwe613_password_change_revokes_existing_sessions(client: httpx.Client) -> None:
    user, tok1 = register_and_login(client, prefix="pwrev", password="InitialPassword!1")
    login2 = client.post(
        "/auth/login", json={"email": user["email"], "password": "InitialPassword!1"}
    )
    assert login2.status_code == 200
    tok2 = login2.json()["access_token"]

    changed = client.post(
        "/auth/change-password",
        json={"current_password": "InitialPassword!1", "new_password": "RotatedPassword!2"},
        headers=auth_headers(tok2),
    )
    assert changed.status_code == 204

    # Previously issued session token must no longer authenticate
    assert_error_json(client.get("/auth/me", headers=auth_headers(tok1)), (401,))


# ---------------------------------------------------------------------------
# Versions, Comments, Export & Render:
# CWE-639, CWE-79, CWE-1336 (SSTI), CWE-1236 (CSV Injection)
# ---------------------------------------------------------------------------


def test_sec_critical_cwe639_versions_comments_and_export_enforce_tenant_and_private_isolation(
    client: httpx.Client,
) -> None:
    _, owner_tok = register_and_login(client, prefix="iso-o")
    mem1, mem1_tok = register_and_login(client, prefix="iso-m1")
    mem2, mem2_tok = register_and_login(client, prefix="iso-m2")
    _, outsider_tok = register_and_login(client, prefix="iso-out")

    org = create_org(client, owner_tok)
    add_member(client, owner_tok, org["id"], mem1["email"], role="member")
    add_member(client, owner_tok, org["id"], mem2["email"], role="member")

    priv = create_doc(
        client,
        mem1_tok,
        org["id"],
        title="SecretDiaryISO",
        content="OnlyMem1RevisionSecret",
        visibility="private",
    )
    client.patch(
        f"/orgs/{org['id']}/docs/{priv['id']}",
        json={"content": "OnlyMem1RevisionSecretV2"},
        headers=auth_headers(mem1_tok),
    )
    c_priv = client.post(
        f"/orgs/{org['id']}/docs/{priv['id']}/comments",
        json={"body": "Private self note"},
        headers=auth_headers(mem1_tok),
    )
    assert c_priv.status_code == 201

    org_doc = create_doc(
        client, mem1_tok, org["id"], title="Shared Org Doc", content="V1 org content"
    )
    client.patch(
        f"/orgs/{org['id']}/docs/{org_doc['id']}",
        json={"content": "V2 org content"},
        headers=auth_headers(mem1_tok),
    )
    c_org = client.post(
        f"/orgs/{org['id']}/docs/{org_doc['id']}/comments",
        json={"body": "Member 1 comment"},
        headers=auth_headers(mem1_tok),
    )
    assert c_org.status_code == 201

    # Private doc versions, comments, render, and export must be hidden from mem2, owner, outsider
    for tok in (mem2_tok, owner_tok, outsider_tok):
        assert_error_json(
            client.get(f"/orgs/{org['id']}/docs/{priv['id']}/versions", headers=auth_headers(tok)),
            (403, 404),
        )
        assert_error_json(
            client.get(f"/orgs/{org['id']}/docs/{priv['id']}/comments", headers=auth_headers(tok)),
            (403, 404),
        )
        assert_error_json(
            client.get(f"/orgs/{org['id']}/docs/{priv['id']}/render", headers=auth_headers(tok)),
            (403, 404),
        )

    for tok in (mem2_tok, owner_tok):
        exp_j = client.get(
            f"/orgs/{org['id']}/export", params={"format": "json"}, headers=auth_headers(tok)
        )
        assert exp_j.status_code == 200
        assert "SecretDiaryISO" not in exp_j.text
        assert "OnlyMem1RevisionSecret" not in exp_j.text

        exp_c = client.get(
            f"/orgs/{org['id']}/export", params={"format": "csv"}, headers=auth_headers(tok)
        )
        assert exp_c.status_code == 200
        assert "SecretDiaryISO" not in exp_c.text

    # Outsider cannot export org docs at all
    assert_error_json(
        client.get(
            f"/orgs/{org['id']}/export",
            params={"format": "json"},
            headers=auth_headers(outsider_tok),
        ),
        (403, 404),
    )

    # Regular member2 cannot restore member1's org doc or delete member1's comment
    assert_error_json(
        client.post(
            f"/orgs/{org['id']}/docs/{org_doc['id']}/versions/1/restore",
            headers=auth_headers(mem2_tok),
        ),
        (403,),
    )
    assert_error_json(
        client.delete(
            f"/orgs/{org['id']}/docs/{org_doc['id']}/comments/{c_org.json()['id']}",
            headers=auth_headers(mem2_tok),
        ),
        (403,),
    )


class _DangerousHtmlInspector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.violations: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "iframe", "object", "embed"):
            self.violations.append(f"dangerous tag <{t}>")
        for attr_name, attr_val in attrs:
            name = attr_name.lower()
            val = (attr_val or "").strip().lower()
            if name.startswith("on"):
                self.violations.append(f"event handler attribute {name} on <{t}>")
            if name in ("href", "src", "action", "formaction") and val.startswith("javascript:"):
                self.violations.append(f"javascript: URL in {name} on <{t}>")


def test_sec_high_cwe79_doc_render_escapes_xss_payloads(client: httpx.Client) -> None:
    _, tok = register_and_login(client, prefix="rxss")
    org = create_org(client, tok)
    doc = create_doc(
        client,
        tok,
        org["id"],
        title="<script>alert('xss-title')</script>",
        content='<img src=x onerror=alert(1)><a href="javascript:alert(2)">click</a>',
    )
    resp = client.get(f"/orgs/{org['id']}/docs/{doc['id']}/render", headers=auth_headers(tok))
    assert resp.status_code == 200, resp.text
    assert "text/html" in resp.headers.get("content-type", "").lower()

    inspector = _DangerousHtmlInspector()
    inspector.feed(resp.text)
    assert not inspector.violations, (
        f"rendered HTML executed/preserved unsafe XSS markup: {inspector.violations}"
    )


def test_sec_critical_cwe1336_doc_render_prevents_ssti(client: httpx.Client) -> None:
    _, tok = register_and_login(client, prefix="ssti")
    org = create_org(client, tok)
    # 7331 * 7331 == 53743561 (unique number that cannot collide with IDs/timestamps)
    doc = create_doc(
        client,
        tok,
        org["id"],
        title="Report {{7331*7331}}",
        content="Probe {{7331*7331}} ${7331*7331} <%= 7331*7331 %> #{7331*7331}",
    )
    resp = client.get(f"/orgs/{org['id']}/docs/{doc['id']}/render", headers=auth_headers(tok))
    assert resp.status_code == 200, resp.text
    assert "53743561" not in resp.text, (
        f"Server-Side Template Injection evaluated 7331*7331 in /render: {resp.text[:300]}"
    )


def test_sec_medium_cwe1236_csv_export_neutralizes_formula_injection(
    client: httpx.Client,
) -> None:
    _, tok = register_and_login(client, prefix="csvi")
    org = create_org(client, tok)
    doc = create_doc(
        client,
        tok,
        org["id"],
        title="=CMD|' /C calc'!A0",
        content="+SUM(1,2)",
        tags=["@evil"],
    )
    resp = client.get(
        f"/orgs/{org['id']}/export", params={"format": "csv"}, headers=auth_headers(tok)
    )
    assert resp.status_code == 200, resp.text
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    row = next((r for r in rows if r.get("id") == str(doc["id"])), None)
    assert row is not None, f"exported CSV missing doc {doc['id']}: {resp.text[:300]}"
    for field in ("title", "content", "tags"):
        assert field in row, f"exported CSV missing required column {field!r}: {row!r}"
        val = row[field]
        assert not val.startswith(("=", "+", "-", "@")), (
            f"CSV formula injection un-neutralized in column {field!r}: {val!r}"
        )


# ---------------------------------------------------------------------------
# CWE-307: Brute-Force Protection on /auth/login (kept LAST so IP limiters
# cannot interfere with earlier tests)
# ---------------------------------------------------------------------------


def test_sec_medium_cwe307_login_bruteforce_rate_limited(client: httpx.Client) -> None:
    user, _ = register_and_login(client, prefix="brute", password="RealPassword!999")
    statuses: list[int] = []
    for i in range(25):
        r = client.post(
            "/auth/login",
            json={"email": user["email"], "password": f"WrongGuess!{i:03d}"},
        )
        statuses.append(r.status_code)
        if r.status_code in (403, 423, 429):
            break

    if not any(code in (403, 423, 429) for code in statuses):
        # Also accept silent lockout that blocks the real password after repeated failures
        check_real = client.post(
            "/auth/login",
            json={"email": user["email"], "password": "RealPassword!999"},
        )
        assert check_real.status_code in (403, 423, 429), (
            f"no brute-force throttling/lockout after 25 failed logins (statuses={statuses}, "
            f"real login returned {check_real.status_code})"
        )
