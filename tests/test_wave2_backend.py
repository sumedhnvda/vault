"""Comprehensive backend tests for Vault Wave 2A features & security invariants."""

import base64
import io
import json
import os
import tempfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from PIL import Image

import app as server
import auth
import demo
import designer

HEADERS = {"X-Vault": "1"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated Vault SQLite + storage directory per test."""
    data_dir = tmp_path / "vault-data"
    data_dir.mkdir(mode=0o700)
    monkeypatch.setattr(server, "DATA", data_dir)
    monkeypatch.setattr(server, "STORAGE", data_dir)
    monkeypatch.setattr(server, "FIREBASE", None)
    monkeypatch.setenv("VAULT_ADMIN_KEY", "wave2-admin")
    monkeypatch.setattr(server, "ADMIN", "wave2-admin")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    server.app.testing = True
    with server.app.app_context():
        server.init()
        server.users = auth.user_store(server.db, None)
    server.clear_all_caches()
    c = server.app.test_client()
    assert (
        c.post("/api/login", headers=HEADERS, json={"key": "wave2-admin"}).status_code
        == 200
    )
    return c


@pytest.fixture
def firebase_user(env, monkeypatch):
    monkeypatch.setattr(
        server,
        "FIREBASE",
        {"projectId": "wave2-proj", "authDomain": "wave2.example.org"},
    )
    monkeypatch.setenv("VAULT_OWNER_EMAILS", "owner@example.org")
    tokens = {}

    def verify(token, transport, audience):
        if token not in tokens:
            raise ValueError("bad token")
        return tokens[token]

    monkeypatch.setattr(auth.id_token, "verify_firebase_token", verify)

    def sign_in(uid, email=None, verified=True, provider="google.com"):
        tokens[uid] = {
            "sub": uid,
            "email": email or f"{uid}@example.org",
            "email_verified": verified,
            "firebase": {"sign_in_provider": provider},
            "name": f"User {uid}",
        }
        c = server.app.test_client()
        r = c.post("/api/auth/firebase", headers=HEADERS, json={"idToken": uid})
        assert r.status_code == 200
        return c

    return sign_in


def upload_py(client, filename="demo.py", code="def demo(x=2):\n    return x * 3\n", design="no"):
    return client.post(
        "/api/import",
        headers=HEADERS,
        data={"design": design, "files": (io.BytesIO(code.encode()), filename)},
    )


def make_png_bytes(size=(24, 24), color=(20, 120, 90)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. AI Judge inside designer.py + Standalone POST /api/projects/<pid>/ai-review
# ---------------------------------------------------------------------------


def test_designer_generate_includes_runtime_spec_and_parses_ai_review(env, monkeypatch):
    captured = []

    class FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            payload = {
                "page_xml": (
                    '<page title="Multiplier" summary="Multiplies numbers" category="Python" '
                    'intro="Try multiplying values"><panel><field name="x" label="Input x"/>'
                    '<run label="Multiply"/><results/></panel></page>'
                ),
                "ai_review": {
                    "runnable": "yes",
                    "verdict": "Runs instantly in Browser WASM with standard library only.",
                    "issues": [],
                    "suggestions": ["Add a preset button for larger values."],
                    "fixed_snippet": None,
                },
            }
            return {
                "steps": [
                    {
                        "type": "model_output",
                        "content": [{"type": "text", "text": json.dumps(payload)}],
                    }
                ]
            }

    def fake_post(url, **kw):
        captured.append(kw["json"]["input"])
        return FakeResp()

    monkeypatch.setenv("GEMINI_API_KEY", "test-hosted-gemini-key-123456")
    monkeypatch.setattr(designer.httpx, "post", fake_post)
    monkeypatch.setattr(server.demo, "available", lambda: False)

    r = upload_py(env, "calc.py", "def demo(x=5):\n    return x * 2\n", design="yes")
    assert r.status_code == 201
    pid = r.json["id"]
    detail = env.get(f"/api/projects/{pid}").json

    assert len(captured) == 1
    prompt_sent = captured[0]
    assert "3.13" in prompt_sent
    assert "2 GiB" in prompt_sent
    assert "nobody" in prompt_sent
    assert "browser_pyodide_wasm" in prompt_sent
    assert "doctor" in prompt_sent
    assert "numpy" in prompt_sent

    review = detail["ai_review"]
    assert review["runnable"] == "yes"
    assert "Browser WASM" in review["verdict"]
    assert review["issues"] == []
    assert review["suggestions"] == ["Add a preset button for larger values."]
    assert review["fixed_snippet"] is None
    assert review["model"] == designer.MODEL
    assert review["generated_at"]


def test_ai_review_standalone_quota_verified_byok_and_owner(env, firebase_user, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "hosted-server-key-01234567890")
    monkeypatch.setenv("VAULT_GLOBAL_FREE_AI_SETUPS", "5")
    monkeypatch.setattr(server.demo, "available", lambda: False)

    calls = []

    def fake_review(files, doctor_report, api_key, model=None):
        calls.append(api_key)
        return {
            "runnable": "with_fixes",
            "verdict": "Needs CPU fallback for torch.",
            "issues": ["Hardcoded cuda device"],
            "suggestions": ["Use cpu fallback"],
            "fixed_snippet": 'device = "cpu"',
            "model": model or designer.MODEL,
            "generated_at": "2026-12-27T00:00:00+00:00",
        }

    monkeypatch.setattr(designer, "review_project_with_ai", fake_review)

    # Unverified free creator cannot use hosted free review
    unverified = firebase_user("unver", verified=False, provider="password")
    pid_u = upload_py(unverified, "app.py", "def demo(x=1):\n    return x\n").json["id"]
    r_unver = unverified.post(f"/api/projects/{pid_u}/ai-review", headers=HEADERS)
    assert r_unver.status_code == 403
    assert r_unver.json["code"] == "EMAIL_UNVERIFIED"
    assert len(calls) == 0

    # Verified free creator gets max 1 free hosted review per project
    creator = firebase_user("alice", verified=True)
    pid = upload_py(creator, "app.py", "def demo(x=1):\n    return x\n").json["id"]

    # Stranger cannot trigger review (403) and anonymous gets 401
    stranger = firebase_user("bob", verified=True)
    assert stranger.post(f"/api/projects/{pid}/ai-review", headers=HEADERS).status_code == 403
    assert server.app.test_client().post(f"/api/projects/{pid}/ai-review", headers=HEADERS).status_code == 401

    r1 = creator.post(f"/api/projects/{pid}/ai-review", headers=HEADERS)
    assert r1.status_code == 200
    assert r1.json["ok"] is True
    assert r1.json["ai_review_used"] is True
    assert r1.json["ai_review"]["runnable"] == "with_fixes"
    assert calls[-1] == "hosted-server-key-01234567890"

    # 2nd hosted free review on same project is blocked
    r2 = creator.post(f"/api/projects/{pid}/ai-review", headers=HEADERS)
    assert r2.status_code == 402
    assert r2.json["code"] == "AI_REVIEW_LIMIT"

    # BYOK X-Gemini-Key bypasses per-project limit AND global pause, unlimited runs
    env.patch("/api/owner/guard", headers=HEADERS, json={"pauseFreeAi": True})
    byok_key = "personal-gemini-key-9876543210"
    for _ in range(2):
        r_byok = creator.post(
            f"/api/projects/{pid}/ai-review",
            headers={**HEADERS, "X-Gemini-Key": byok_key},
        )
        assert r_byok.status_code == 200
        assert calls[-1] == byok_key

    # Global Free AI pause blocks a fresh project's hosted free review without burning ai_review_used
    pid2 = upload_py(creator, "app2.py", "def demo(n=2):\n    return n + 1\n").json["id"]
    r_paused = creator.post(f"/api/projects/{pid2}/ai-review", headers=HEADERS)
    assert r_paused.status_code == 503
    assert r_paused.json["code"] == "HIGH_LOAD"
    assert creator.get(f"/api/projects/{pid2}").json.get("ai_review_used") is not True

    # Platform owner gets unlimited reviews even while pauseFreeAi is True
    for _ in range(2):
        r_owner = env.post(f"/api/projects/{pid}/ai-review", headers=HEADERS)
        assert r_owner.status_code == 200
        assert calls[-1] == "hosted-server-key-01234567890"


def test_review_project_with_ai_direct_and_key_leak_guard(monkeypatch):
    secret_key = "super-secret-gemini-key-123456"

    class LeakResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "outputs": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "runnable": "yes",
                                "verdict": f"Leaked {secret_key}",
                                "issues": [],
                                "suggestions": [],
                                "fixed_snippet": None,
                            }
                        ),
                    }
                ]
            }

    monkeypatch.setattr(designer.httpx, "post", lambda *a, **kw: LeakResp())
    with pytest.raises(server.ImportProblem):
        designer.review_project_with_ai(
            [{"path": "demo.py", "text": "print(1)"}], None, secret_key
        )


# ---------------------------------------------------------------------------
# 2. Import Metadata, Legacy Lazy Doctor Backfill, PATCH & /bundle
# ---------------------------------------------------------------------------


def test_import_metadata_legacy_backfill_patch_and_bundle(env, firebase_user):
    creator = firebase_user("metauser", verified=True)
    visitor = server.app.test_client()

    # Upload project requiring OPENAI_API_KEY
    code = (
        "import os\n"
        "def demo(prompt='hi'):\n"
        "    k = os.getenv('OPENAI_API_KEY')\n"
        "    return prompt\n"
    )
    pid = upload_py(creator, "llm_app.py", code).json["id"]
    d = creator.get(f"/api/projects/{pid}").json

    assert d["doctor"]["status"] == "warnings"
    assert d["engine_mode"] == "auto"
    assert d["api_mode"] == "visitor"
    assert any(r["env_var"] == "OPENAI_API_KEY" for r in d["api_requirements"])
    assert d["revision"]["number"] == 1
    assert len(d["revision"]["hash"]) == 8
    assert d["revision"]["can_rollback"] is False
    assert d["pinned_runs"] == []
    assert "identity_fp" not in d

    # PATCH engine_mode, api_mode, api_requirements
    p_ok = creator.patch(
        f"/api/projects/{pid}",
        headers=HEADERS,
        json={
            "engine_mode": "server",
            "api_mode": "saved",
            "api_requirements": ["OPENAI_API_KEY", "CUSTOM_SERVICE_KEY"],
        },
    )
    assert p_ok.status_code == 200
    assert p_ok.json["engine_mode"] == "server"
    assert p_ok.json["api_mode"] == "saved"
    assert [r["env_var"] for r in p_ok.json["api_requirements"]] == [
        "OPENAI_API_KEY",
        "CUSTOM_SERVICE_KEY",
    ]

    # Reject invalid engine_mode, api_mode, and blocked/invalid env vars
    assert (
        creator.patch(
            f"/api/projects/{pid}", headers=HEADERS, json={"engine_mode": "gpu"}
        ).status_code
        == 400
    )
    assert (
        creator.patch(
            f"/api/projects/{pid}", headers=HEADERS, json={"api_mode": "shared"}
        ).status_code
        == 400
    )
    for bad_var in ("PATH", "LD_PRELOAD", "VAULT_ADMIN_KEY", "GOOGLE_CLOUD_PROJECT", "lowercase_key"):
        assert (
            creator.patch(
                f"/api/projects/{pid}",
                headers=HEADERS,
                json={"api_requirements": [bad_var]},
            ).status_code
            == 400
        )

    # Legacy project without doctor/revision gets lazy backfill
    legacy_pid = "legacy1234567890"
    legacy_meta = {
        "title": "Legacy Demo",
        "summary": "Old project",
        "category": "Python",
        "tags": ["Python"],
        "cover": "",
        "format": "Python",
        "count": 1,
        "images": 0,
        "live": True,
    }
    legacy_files = [{"path": "demo.py", "text": "import math\ndef demo(n=4):\n    return math.sqrt(n)\n"}]
    with server.app.app_context(), server.db():
        server.db().execute(
            "insert into projects(id,created,published,meta,files,owner_uid) values(?,?,?,?,?,?)",
            (legacy_pid, time.time() - 1000, 1, json.dumps(legacy_meta), json.dumps(legacy_files), "local-admin"),
        )
    server.clear_all_caches()
    leg = visitor.get(f"/api/projects/{legacy_pid}").json
    assert leg["doctor"]["engine"]["eligible_browser"] is True
    assert leg["doctor"]["engine"]["recommended"] == "browser"
    assert leg["engine_mode"] == "auto"
    assert leg["revision"]["number"] == 1
    assert leg["pinned_runs"] == []

    # /bundle access control & binary size filtering
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("demo.py", "import numpy as np\ndef demo(n=3):\n    return int(np.arange(n).sum())\n")
        z.writestr("sample.png", make_png_bytes())
        z.writestr("small.npy", b"small-binary-data")
        z.writestr("huge.pt", b"\x00" * (5 * 1024 * 1024 + 128))
    res = creator.post(
        "/api/import",
        headers=HEADERS,
        data={"design": "no", "files": (io.BytesIO(archive.getvalue()), "proj.zip")},
    )
    assert res.status_code == 201
    bpid = res.json["id"]

    # Draft bundle is 404 to visitor, 200 to creator
    assert visitor.get(f"/api/projects/{bpid}/bundle").status_code == 404
    b_creator = creator.get(f"/api/projects/{bpid}/bundle")
    assert b_creator.status_code == 200
    bundle = b_creator.json
    assert bundle["packages"] == ["numpy"]
    assert bundle["controls"]["entry"] == "demo.py"
    assert len(bundle["revision"]) == 8
    by_path = {f["path"]: f for f in bundle["files"]}
    assert by_path["demo.py"]["binary"] is False
    assert by_path["sample.png"]["binary"] is True
    assert by_path["small.npy"]["binary"] is True
    assert base64.b64decode(by_path["small.npy"]["content"]) == b"small-binary-data"
    assert "huge.pt" not in by_path  # > 5 MB binary skipped cleanly

    # Publish -> visitor can fetch /bundle
    creator.patch(f"/api/projects/{bpid}", headers=HEADERS, json={"published": True})
    assert visitor.get(f"/api/projects/{bpid}/bundle").status_code == 200


# ---------------------------------------------------------------------------
# 3. In-Place Revisions, Anti-Swap Identity Guard, and 1-Click Rollback
# ---------------------------------------------------------------------------


def test_revisions_allow_warn_block_path_traversal_and_rollback(env, firebase_user):
    creator = firebase_user("revuser", verified=True)
    original_code = (
        "import math\n\n"
        "def compute_loan_schedule(principal, annual_rate, years):\n"
        "    monthly_rate = annual_rate / 12.0\n"
        "    months = years * 12\n"
        "    factor = (1 + monthly_rate) ** months\n"
        "    payment = principal * (monthly_rate * factor) / (factor - 1)\n"
        "    return round(payment, 2)\n\n"
        "def compute_total_interest(principal, annual_rate, years):\n"
        "    monthly = compute_loan_schedule(principal, annual_rate, years)\n"
        "    return round(monthly * years * 12 - principal, 2)\n\n"
        "def demo(principal=100000, annual_rate=0.06, years=15):\n"
        "    pmt = compute_loan_schedule(principal, annual_rate, years)\n"
        "    interest = compute_total_interest(principal, annual_rate, years)\n"
        "    return f'Monthly: {pmt}, Interest: {interest}'\n"
    )
    pid = upload_py(creator, "mortgage.py", original_code).json["id"]
    rev1_hash = creator.get(f"/api/projects/{pid}").json["revision"]["hash"]

    # Reject path traversal & sensitive paths
    for bad_path in ("../escape.py", "/etc/passwd", ".env", "sub/../hack.py", "secrets.json"):
        r_bad = creator.post(
            f"/api/projects/{pid}/revisions",
            headers=HEADERS,
            json={"mode": "file", "path": bad_path, "content": "print(1)"},
        )
        assert r_bad.status_code == 400

    # Legitimate minor revision -> allow
    updated_code = original_code.replace("round(payment, 2)", "round(payment, 3)")
    r_allow = creator.post(
        f"/api/projects/{pid}/revisions",
        headers=HEADERS,
        json={"mode": "file", "path": "mortgage.py", "content": updated_code},
    )
    assert r_allow.status_code == 200
    assert r_allow.json["ok"] is True
    assert r_allow.json["identity"]["verdict"] == "allow"
    rev2 = r_allow.json["project"]["revision"]
    assert rev2["number"] == 2
    assert rev2["hash"] != rev1_hash
    assert rev2["previous_hash"] == rev1_hash
    assert rev2["can_rollback"] is True

    # Completely unrelated project swap -> 409 PROJECT_SWAP_BLOCKED for non-owner
    unrelated_code = (
        "import numpy as np\n\n"
        "def detect_edge_contours(image_matrix, sigma_blur, low_cut, high_cut):\n"
        "    grad_x = np.gradient(image_matrix, axis=0)\n"
        "    grad_y = np.gradient(image_matrix, axis=1)\n"
        "    magnitude = np.hypot(grad_x, grad_y)\n"
        "    strong = magnitude > high_cut\n"
        "    weak = (magnitude >= low_cut) & ~strong\n"
        "    return strong.astype(np.uint8) * 255 + weak.astype(np.uint8) * 128\n\n"
        "def render_histogram_bins(pixels, bin_count=16):\n"
        "    hist, edges = np.histogram(pixels, bins=bin_count)\n"
        "    return hist.tolist(), edges.tolist()\n\n"
        "def demo(sigma_blur=1.5):\n"
        "    arr = np.linspace(0, 255, 64).reshape(8, 8)\n"
        "    return int(detect_edge_contours(arr, sigma_blur, 10, 50).sum())\n"
    )
    r_block = creator.post(
        f"/api/projects/{pid}/revisions",
        headers=HEADERS,
        data={
            "files": (io.BytesIO(unrelated_code.encode()), "vision_edges.py"),
        },
    )
    assert r_block.status_code == 409
    assert r_block.json["code"] == "PROJECT_SWAP_BLOCKED"
    assert r_block.json["identity"]["verdict"] == "block"
    # Verify project was NOT mutated
    assert creator.get(f"/api/projects/{pid}").json["revision"]["number"] == 2

    # Rollback restores revision 1 atomically
    r_rb = creator.post(f"/api/projects/{pid}/revisions/rollback", headers=HEADERS)
    assert r_rb.status_code == 200
    assert r_rb.json["ok"] is True
    proj_after_rb = r_rb.json["project"]
    assert proj_after_rb["revision"]["hash"] == rev1_hash
    assert proj_after_rb["revision"]["can_rollback"] is False
    assert "round(payment, 2)" in proj_after_rb["files"][0]["text"]

    # Second rollback fails cleanly because snapshot was consumed
    assert (
        creator.post(f"/api/projects/{pid}/revisions/rollback", headers=HEADERS).status_code
        == 400
    )

    # Warn flow (stub upgrade from <= 12 lines to larger script): requires confirm_warn
    stub_pid = upload_py(creator, "draft.py", "def demo(x=1):\n    return x\n").json["id"]
    r_warn = creator.post(
        f"/api/projects/{stub_pid}/revisions",
        headers=HEADERS,
        data={"files": (io.BytesIO(unrelated_code.encode()), "vision_edges.py")},
    )
    assert r_warn.status_code == 200
    assert r_warn.json["needs_confirmation"] is True
    assert r_warn.json["identity"]["verdict"] == "warn"
    # Confirm project not mutated yet
    assert creator.get(f"/api/projects/{stub_pid}").json["revision"]["number"] == 1

    # Confirming warn applies the revision
    r_confirm = creator.post(
        f"/api/projects/{stub_pid}/revisions",
        headers=HEADERS,
        data={
            "confirm_warn": "1",
            "files": (io.BytesIO(unrelated_code.encode()), "vision_edges.py"),
        },
    )
    assert r_confirm.status_code == 200
    assert r_confirm.json["ok"] is True
    assert r_confirm.json["project"]["revision"]["number"] == 2


# ---------------------------------------------------------------------------
# 4. Pinned Golden Results (Limits + Secret Stripping + Provenance)
# ---------------------------------------------------------------------------


def test_pinned_runs_limits_sanitization_and_delete(env, firebase_user):
    creator = firebase_user("pinner", verified=True)
    visitor = server.app.test_client()
    pid = upload_py(creator, "demo.py", "def demo(x=2):\n    return x * 2\n").json["id"]

    # Anonymous / stranger rejected
    assert (
        visitor.post(
            f"/api/projects/{pid}/pins",
            headers=HEADERS,
            json={"label": "A", "values": {}, "outputs": [{"text": "4"}]},
        ).status_code
        == 401
    )

    # Pin 1 with secret fields -> stripped & provenance forced to "recorded"
    r1 = creator.post(
        f"/api/projects/{pid}/pins",
        headers=HEADERS,
        json={
            "label": "Default run",
            "values": {
                "x": 2,
                "api_key": "sk-secretsecretsecretsecret123456",
                "OPENAI_API_KEY": "sk-anothersecret1234567890",
                "env": {"FOO": "bar"},
            },
            "outputs": [{"text": "Result 4 with sk-abcdefghijklmnopqrstuvwxyz"}],
            "receipt": {
                "provenance": "live_server",
                "engine": "Vault Sandbox",
                "elapsed_ms": 42,
                "token": "should-be-stripped",
            },
        },
    )
    assert r1.status_code == 200
    pin1 = r1.json["pin"]
    assert pin1["receipt"]["provenance"] == "recorded"
    assert "api_key" not in pin1["values"]
    assert "OPENAI_API_KEY" not in pin1["values"]
    assert "env" not in pin1["values"]
    assert "token" not in pin1["receipt"]
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in pin1["outputs"][0]["text"]
    assert "[redacted]" in pin1["outputs"][0]["text"]

    # Oversized pin (> 256 KB) rejected
    r_big = creator.post(
        f"/api/projects/{pid}/pins",
        headers=HEADERS,
        json={
            "label": "Huge",
            "values": {},
            "outputs": [{"text": "A" * (260 * 1024)}],
        },
    )
    assert r_big.status_code == 400

    # Add pins 2 and 3; 4th pin exceeds max 3 limit
    for lbl in ("Run 2", "Run 3"):
        assert (
            creator.post(
                f"/api/projects/{pid}/pins",
                headers=HEADERS,
                json={"label": lbl, "values": {"x": 3}, "outputs": [{"text": "6"}]},
            ).status_code
            == 200
        )
    r4 = creator.post(
        f"/api/projects/{pid}/pins",
        headers=HEADERS,
        json={"label": "Run 4", "values": {"x": 4}, "outputs": [{"text": "8"}]},
    )
    assert r4.status_code == 400

    # Delete pin 1 -> succeeds; deleting unknown returns 404
    r_del = creator.delete(f"/api/projects/{pid}/pins/{pin1['id']}", headers=HEADERS)
    assert r_del.status_code == 200
    assert len(r_del.json["pinned_runs"]) == 2
    assert (
        creator.delete(f"/api/projects/{pid}/pins/doesnotexist", headers=HEADERS).status_code
        == 404
    )


# ---------------------------------------------------------------------------
# 5. Badge Privacy, Cover PNG, Embed CSP, Pyodide Assets, Dockerfile & vercel.json
# ---------------------------------------------------------------------------


def test_badge_and_cover_strict_privacy_and_expiry(env, firebase_user, monkeypatch):
    creator = firebase_user("badgeowner", verified=True)
    visitor = server.app.test_client()

    pid = upload_py(creator, "draft_project.py", "def demo():\n    return 1\n").json["id"]
    creator.patch(f"/api/projects/{pid}", headers=HEADERS, json={"title": "Top Secret Draft"})

    # Draft MUST 404 on badge & cover even for creator (zero leak!)
    for path in (
        f"/badge/{pid}.svg",
        f"/api/projects/{pid}/badge.svg",
        f"/cover/{pid}.png",
        "/badge/nonexistentid.svg",
        "/cover/nonexistentid.png",
    ):
        assert visitor.get(path).status_code == 404
        assert creator.get(path).status_code == 404

    # Publish -> 200 SVG & fallback PNG with public cache
    creator.patch(f"/api/projects/{pid}", headers=HEADERS, json={"published": True})
    for bpath in (f"/badge/{pid}.svg", f"/api/projects/{pid}/badge.svg"):
        rb = visitor.get(bpath)
        assert rb.status_code == 200
        assert rb.mimetype == "image/svg+xml"
        assert rb.headers["Cache-Control"] == "public, max-age=300"
        svg_text = rb.data.decode("utf-8")
        assert "Top Secret Draft" not in svg_text
        assert "Vault" in svg_text and "Try Live Demo" in svg_text
        ET.fromstring(svg_text)  # valid XML

    rc = visitor.get(f"/cover/{pid}.png")
    assert rc.status_code == 200
    assert rc.mimetype == "image/png"
    assert rc.headers["Cache-Control"] == "public, max-age=300"
    with Image.open(io.BytesIO(rc.data)) as im:
        assert im.format == "PNG"

    # Upload custom cover image -> /cover/<pid>.png converts and serves it as PNG
    up = creator.post(
        f"/api/projects/{pid}/cover/upload",
        headers=HEADERS,
        data={"cover": (io.BytesIO(make_png_bytes((40, 20), (12, 88, 66))), "c.png")},
    )
    assert up.status_code == 200
    rc_custom = visitor.get(f"/cover/{pid}.png")
    assert rc_custom.status_code == 200
    with Image.open(io.BytesIO(rc_custom.data)) as im:
        assert im.format == "PNG"
        assert im.size == (40, 20)

    # Hosting expiry immediately returns 404 even with warm badge/cover caches
    until = creator.get("/api/me").json["freeHostingUntil"]
    monkeypatch.setattr(
        server,
        "time",
        SimpleNamespace(time=lambda: until + 10, monotonic=server.time.monotonic),
    )
    assert visitor.get(f"/badge/{pid}.svg").status_code == 404
    assert visitor.get(f"/cover/{pid}.png").status_code == 404


def test_embed_headers_pyodide_csp_dockerfile_and_vercel(env, firebase_user, tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><html><body>app</body></html>")
    (dist / "pyodide-sandbox.html").write_text("<!doctype html><html><body>sandbox</body></html>")
    (dist / "pyodide-worker.js").write_text("// worker")
    monkeypatch.setattr(server, "ROOT", tmp_path)

    creator = firebase_user("embedder", verified=True)
    visitor = server.app.test_client()
    pid = upload_py(creator, "demo.py", "def demo():\n    return 1\n").json["id"]

    # Locked down routes
    for path in ("/studio", "/owner", "/admin", "/api/projects", f"/project/{pid}?embed=1"):
        r = visitor.get(path)
        assert r.headers.get("X-Frame-Options") == "DENY"
        assert "frame-ancestors 'none'" in r.headers.get("Content-Security-Policy", "")

    # Main app CSP allows pinned Pyodide CDN connect-src
    r_home = visitor.get("/")
    assert "https://cdn.jsdelivr.net/pyodide/v0.27.5/full/" in r_home.headers["Content-Security-Policy"]

    # Published project WITHOUT ?embed=1 stays DENY; WITH ?embed=1 allows frame-ancestors *
    creator.patch(f"/api/projects/{pid}", headers=HEADERS, json={"published": True})
    r_plain = visitor.get(f"/project/{pid}")
    assert r_plain.headers.get("X-Frame-Options") == "DENY"
    assert "frame-ancestors 'none'" in r_plain.headers["Content-Security-Policy"]

    r_embed = visitor.get(f"/project/{pid}?embed=1")
    assert r_embed.status_code == 200
    assert "X-Frame-Options" not in r_embed.headers
    assert "frame-ancestors *" in r_embed.headers["Content-Security-Policy"]

    # /pyodide-sandbox.html exact CSP & no X-Frame-Options
    r_sb = visitor.get("/pyodide-sandbox.html")
    assert r_sb.status_code == 200
    assert "X-Frame-Options" not in r_sb.headers
    assert (
        r_sb.headers["Content-Security-Policy"]
        == "default-src 'none'; frame-ancestors *; script-src 'unsafe-inline' 'wasm-unsafe-eval' blob:; worker-src blob:; connect-src 'none'"
    )

    # /pyodide-worker.js served cleanly
    r_wk = visitor.get("/pyodide-worker.js")
    assert r_wk.status_code == 200
    assert b"// worker" in r_wk.data

    # Dockerfile includes doctor.py and vercel.json redirects badge & cover
    repo_root = Path(__file__).resolve().parent.parent
    dockerfile = (repo_root / "Dockerfile").read_text()
    assert "doctor.py" in dockerfile
    vercel = json.loads((repo_root / "vercel.json").read_text())
    sources = {r["source"] for r in vercel["redirects"]}
    assert "/badge/:id.svg" in sources
    assert "/cover/:id.png" in sources


# ---------------------------------------------------------------------------
# 6. Server Execution Hardening: Compute Accounting, Singleflight, RUNNER_BUSY, Visitor BYOK, Receipt
# ---------------------------------------------------------------------------


def test_failed_run_compute_accounting_and_receipt(env, firebase_user, monkeypatch):
    creator = firebase_user("acct", verified=True)
    visitor = server.app.test_client()
    pid = upload_py(creator, "demo.py", "def demo(x=2):\n    return x * 5\n").json["id"]
    creator.patch(f"/api/projects/{pid}", headers=HEADERS, json={"published": True})

    # 1. Failed run MUST still record compute seconds
    def fail_run(*a, **kw):
        time.sleep(0.02)
        raise server.ImportProblem("Simulated timeout")

    monkeypatch.setattr(server.demo, "run", fail_run)
    r_fail = visitor.post(f"/api/projects/{pid}/run", headers=HEADERS)
    assert r_fail.status_code == 400
    with server.app.app_context():
        used_after_fail = server.users.guard.get()["globalComputeSecondsUsed"]
    assert used_after_fail > 0.0

    # 2. Successful live + cached run returns exact Reproducibility Receipt
    call_count = 0

    def mock_run(*a, **kw):
        nonlocal call_count
        call_count += 1
        meta_out = kw.get("meta_out")
        if meta_out is not None:
            meta_out["cached"] = call_count > 1
        return [{"text": "10"}]

    monkeypatch.setattr(server.demo, "run", mock_run)
    r_live = visitor.post(f"/api/projects/{pid}/run", headers=HEADERS)
    assert r_live.status_code == 200
    rec1 = r_live.json["receipt"]
    assert rec1["provenance"] == "live_server"
    assert rec1["engine"] == "Vault Sandbox"
    assert rec1["runtime"] == "Python 3.13 · CPU"
    assert rec1["cached"] is False
    assert isinstance(rec1["elapsed_ms"], int)
    assert len(rec1["revision"]) == 8

    r_cached = visitor.post(f"/api/projects/{pid}/run", headers=HEADERS)
    assert r_cached.status_code == 200
    rec2 = r_cached.json["receipt"]
    assert rec2["provenance"] == "cached_server"
    assert rec2["cached"] is True


def test_runner_busy_structured_503(env, firebase_user, monkeypatch):
    creator = firebase_user("busyuser", verified=True)
    visitor = server.app.test_client()
    pid = upload_py(creator, "demo.py", "def demo():\n    return 42\n").json["id"]
    creator.patch(f"/api/projects/{pid}", headers=HEADERS, json={"published": True})

    monkeypatch.setattr(demo, "available", lambda: True)
    monkeypatch.setattr(demo, "SLOT_WAIT_SECONDS", 0.05)

    # Drain all execution slots
    acquired = []
    target_sem = (
        demo._CONTAINER_SLOT
        if demo.sandbox_mode() == "container" and os.geteuid() == 0
        else demo.SLOTS
    )
    while target_sem.acquire(blocking=False):
        acquired.append(True)
    try:
        r = visitor.post(f"/api/projects/{pid}/run", headers=HEADERS)
        assert r.status_code == 503
        assert r.json["code"] == "RUNNER_BUSY"
        assert r.json["retry_after"] == 3
        assert r.headers.get("Retry-After") == "3"
        assert "saved" in r.json["error"].lower()
    finally:
        for _ in acquired:
            target_sem.release()


def test_singleflight_request_coalescing(monkeypatch):
    demo.clear_caches()
    monkeypatch.setattr(demo, "available", lambda: True)
    spawn_count = 0
    spawn_lock = threading.Lock()
    entered = threading.Event()
    release = threading.Event()

    def fake_subprocess_run(cmd, input=None, stdout=None, **kw):
        nonlocal spawn_count
        with spawn_lock:
            spawn_count += 1
        entered.set()
        release.wait(timeout=5)
        stdout.write(json.dumps({"items": [{"text": "coalesced-42"}]}).encode())
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(demo.subprocess, "run", fake_subprocess_run)
    files = [{"path": "demo.py", "text": "def demo(x=1):\n    return x + 41\n"}]
    spec = demo.form_for(files)

    metas = [{} for _ in range(10)]

    def worker(idx):
        return demo.run(files, spec, {"x": 1}, {}, meta_out=metas[idx])

    with ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(worker, i) for i in range(10)]
        assert entered.wait(timeout=3)
        time.sleep(0.1)  # let followers park on _INFLIGHT event
        release.set()
        results = [f.result(timeout=5) for f in futs]

    assert spawn_count == 1
    assert all(res == [{"text": "coalesced-42"}] for res in results)
    assert sum(1 for m in metas if m.get("cached") is False) == 1
    assert sum(1 for m in metas if m.get("cached") is True) == 9


def test_visitor_api_keys_allowlist_blocked_env_and_cache_bypass(env, firebase_user, monkeypatch):
    creator = firebase_user("byokapi", verified=True)
    visitor = server.app.test_client()
    code = (
        "import os\n"
        "def demo():\n"
        "    return os.getenv('OPENAI_API_KEY', 'missing')\n"
    )
    pid = upload_py(creator, "llm.py", code).json["id"]
    creator.patch(
        f"/api/projects/{pid}",
        headers=HEADERS,
        json={"published": True, "api_mode": "visitor"},
    )

    monkeypatch.setattr(demo, "available", lambda: True)
    seen_envs = []

    def fake_subprocess_run(cmd, input=None, stdout=None, env=None, **kw):
        # Capture env from either bwrap --setenv or container proc_env
        passed = {}
        if isinstance(cmd, list) and "--setenv" in cmd:
            i = 0
            while i < len(cmd):
                if cmd[i] == "--setenv" and i + 2 < len(cmd):
                    passed[cmd[i + 1]] = cmd[i + 2]
                    i += 3
                else:
                    i += 1
        elif isinstance(env, dict):
            passed.update(env)
        seen_envs.append(passed)
        key_val = passed.get("OPENAI_API_KEY", "none")
        stdout.write(json.dumps({"items": [{"text": f"len={len(key_val)}"}]}).encode())
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(demo.subprocess, "run", fake_subprocess_run)

    # Blocked env vars MUST be rejected with 400
    for bad_env in (
        "PATH",
        "PYTHONPATH",
        "PYTHONHOME",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "HOME",
        "TMPDIR",
        "VAULT_ADMIN_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "FIREBASE_WEB_CONFIG",
        "GCLOUD_PROJECT",
    ):
        r_bad = visitor.post(
            f"/api/projects/{pid}/run",
            headers={**HEADERS, "X-Vault-Api-Keys": json.dumps({bad_env: "evil-value"})},
        )
        assert r_bad.status_code == 400, f"Expected 400 for blocked env {bad_env}"

    # Allowed env var passed, unlisted env var filtered out, and cache bypassed across visitors
    r_v1 = visitor.post(
        f"/api/projects/{pid}/run",
        headers={
            **HEADERS,
            "X-Vault-Api-Keys": json.dumps(
                {"OPENAI_API_KEY": "visitor-key-one-111", "UNLISTED_EXTRA_KEY": "nope"}
            ),
        },
    )
    assert r_v1.status_code == 200
    assert r_v1.json["items"] == [{"text": f"len={len('visitor-key-one-111')}"}]
    assert r_v1.json["receipt"]["cached"] is False
    assert seen_envs[-1]["OPENAI_API_KEY"] == "visitor-key-one-111"
    assert "UNLISTED_EXTRA_KEY" not in seen_envs[-1]

    # Second visitor with different key MUST bypass _RUN_CACHE and spawn separately
    r_v2 = visitor.post(
        f"/api/projects/{pid}/run",
        headers={
            **HEADERS,
            "X-Vault-Api-Keys": json.dumps({"OPENAI_API_KEY": "v2-short"}),
        },
    )
    assert r_v2.status_code == 200
    assert r_v2.json["items"] == [{"text": f"len={len('v2-short')}"}]
    assert r_v2.json["receipt"]["cached"] is False
    assert len(seen_envs) == 2

    # When api_mode == "saved", X-Vault-Api-Keys is ignored completely
    creator.patch(f"/api/projects/{pid}", headers=HEADERS, json={"api_mode": "saved"})
    r_saved = visitor.post(
        f"/api/projects/{pid}/run",
        headers={
            **HEADERS,
            "X-Vault-Api-Keys": json.dumps({"OPENAI_API_KEY": "should-not-pass"}),
        },
    )
    assert r_saved.status_code == 200
    assert "OPENAI_API_KEY" not in seen_envs[-1]


def test_import_auto_preview_records_compute_seconds(env, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "hosted-key-0123456789012345")
    monkeypatch.setattr(
        designer,
        "generate",
        lambda token, files, meta, spec: {"entry": spec["entry"], "layout": {}},
    )
    monkeypatch.setattr(demo, "available", lambda: True)

    def fake_preview_run(*a, **kw):
        time.sleep(0.01)
        return [{"text": "preview-ok"}]

    monkeypatch.setattr(demo, "run", fake_preview_run)
    r = upload_py(env, "demo.py", "def demo():\n    return 1\n", design="yes")
    assert r.status_code == 201
    with server.app.app_context():
        used = server.users.guard.get()["globalComputeSecondsUsed"]
    assert used > 0.0


def test_worker_subprocess_receives_visitor_extra_env_end_to_end():
    if not demo.available():
        pytest.skip("Requires local runtime")
    demo.clear_caches()
    files = [
        {
            "path": "demo.py",
            "text": (
                "import os\n"
                "def demo():\n"
                "    val = os.getenv('OPENAI_API_KEY', '')\n"
                "    return f'present={bool(val)} len={len(val)}'\n"
            ),
        }
    ]
    spec = demo.form_for(files)
    meta1, meta2 = {}, {}
    out1 = demo.run(
        files, spec, {}, {}, extra_env={"OPENAI_API_KEY": "visitor-abc-12345"}, meta_out=meta1
    )
    out2 = demo.run(
        files, spec, {}, {}, extra_env={"OPENAI_API_KEY": "short99"}, meta_out=meta2
    )
    assert out1 == [{"text": "present=True len=17"}]
    assert out2 == [{"text": "present=True len=7"}]
    assert meta1.get("cached") is False
    assert meta2.get("cached") is False

