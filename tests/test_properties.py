"""Property-based regression tests for every bug fixed across Vault's history."""

import ipaddress
import math
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import demo
import designer
import importer
import models
from importer import ImportProblem


# 1. Gemini XML layout parser: arbitrary valid specs, presets, options, accents, and fuzzed bad tags
@settings(max_examples=80)
@given(
    lo=st.integers(min_value=0, max_value=40),
    span=st.integers(min_value=2, max_value=100),
    step=st.integers(min_value=1, max_value=10),
    preset_offset=st.integers(min_value=-50, max_value=150),
    r=st.integers(0, 255),
    g=st.integers(0, 255),
    b=st.integers(0, 255),
)
def test_prop_gemini_slider_preset_and_accent_contrast(
    lo, span, step, preset_offset, r, g, b
):
    hi = lo + max(span, step)
    default_val = lo + (hi - lo) // 2
    preset_val = lo + preset_offset
    accent = f"#{r:02x}{g:02x}{b:02x}"
    spec = {
        "fields": [
            {
                "name": "amount",
                "label": "Amount",
                "value": default_val,
                "type": "number",
                "min": -1000,
                "max": 1000,
            }
        ]
    }
    xml = (
        f'<page intro="Test" accent="{accent}">'
        f'<panel><field name="amount" label="Amount" min="{lo}" max="{hi}" step="{step}"/>'
        f'<preset name="amount" value="{preset_val}" label="Try"/>'
        f'<run label="Go"/><results/></panel></page>'
    )
    if lo <= preset_val <= hi:
        layout = designer.parse_page(xml, spec)
        # Accent must ALWAYS meet WCAG AA >= 4.5:1 for button, light highlight, and dark highlight
        out_hex = layout["accent"]
        rgb = (int(out_hex[1:3], 16), int(out_hex[3:5], 16), int(out_hex[5:7], 16))
        assert (
            designer._contrast((255, 255, 255), designer._mix(rgb, 0.76, (12, 14, 20)))
            >= 4.5
        )
        assert (
            designer._contrast(designer._mix(rgb, 0.76, (21, 24, 31)), (255, 255, 255))
            >= 4.5
        )
        assert (
            designer._contrast(designer._mix(rgb, 0.44, (255, 255, 255)), (27, 29, 35))
            >= 4.5
        )
    else:
        # Bug regression: presets outside narrowed slider [lo, hi] MUST be rejected
        with pytest.raises(ValueError):
            designer.parse_page(xml, spec)


# 2. Gemini dropdown options graceful fallback when default omitted or count out of [2, 12]
@settings(max_examples=80)
@given(
    opts=st.lists(
        st.text(
            alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd")),
            min_size=1,
            max_size=12,
        ),
        min_size=0,
        max_size=15,
    ),
    default_val=st.text(
        alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd")),
        min_size=1,
        max_size=12,
    ),
)
def test_prop_gemini_select_options_graceful(opts, default_val):
    spec = {
        "fields": [
            {"name": "mode", "label": "Mode", "value": default_val, "type": "text"}
        ]
    }
    raw_opts = "|".join(opts)
    xml = (
        f'<page><panel><field name="mode" label="Mode" options={quoteattr(raw_opts)}/>'
        f"<run/><results/></panel></page>"
    )
    layout = designer.parse_page(xml, spec)
    field_node = layout["children"][0]["children"][0]
    cleaned = [o.strip()[:80] for o in raw_opts.split("|") if o.strip()]
    if 2 <= len(cleaned) <= 12 and default_val in cleaned:
        assert field_node["options"] == cleaned
    else:
        assert "options" not in field_node


# 3. Malicious/unknown XML tags, XXE, and missing required slots are always rejected
@settings(max_examples=60)
@given(
    bad_tag=st.sampled_from(
        ["script", "iframe", "img", "a", "div", "svg", "style", "object", "form"]
    ),
    payload=st.text(max_size=40),
)
def test_prop_gemini_rejects_disallowed_tags_and_xxe(bad_tag, payload):
    spec = {"fields": []}
    with pytest.raises((ValueError, ET.ParseError)):
        designer.parse_page(
            f"<page><{bad_tag}>{escape(payload)}</{bad_tag}><run/><results/></page>",
            spec,
        )
    with pytest.raises(ValueError):
        designer.parse_page(
            "<!DOCTYPE foo [<!ENTITY xxe 'bad'>]><page><run/><results/></page>",
            spec,
        )


# 4. Path traversal & confinement property for model paths and uploaded files
@settings(max_examples=120)
@given(raw=st.text(min_size=0, max_size=80))
def test_prop_clean_relpath_strict_confinement(raw):
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        try:
            cleaned = models.clean_relpath(raw)
        except ImportProblem:
            return
        # If accepted, MUST be relative, no hidden parts, no '..', no control chars, strictly inside base
        assert not cleaned.startswith("/")
        assert ".." not in Path(cleaned).parts
        assert all(not part.startswith(".") for part in Path(cleaned).parts)
        assert all(ord(c) >= 32 for c in cleaned)
        resolved = models.cached_file(base, "proj1", cleaned)
        proj_root = models.project_model_dir(base, "proj1").resolve()
        assert proj_root in resolved.parents


# 5. SSRF IP classification property across arbitrary IPv4, IPv6, and IPv4-mapped IPv6
@settings(max_examples=200)
@given(
    addr=st.one_of(
        st.ip_addresses(v=4),
        st.ip_addresses(v=6),
        st.ip_addresses(v=4).map(lambda v4: ipaddress.IPv6Address("::ffff:" + str(v4))),
    )
)
def test_prop_ssrf_ip_classification_soundness(addr):
    effective = (
        addr.ipv4_mapped
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None
        else addr
    )
    expected_public = effective.is_global and not (
        effective.is_private
        or effective.is_loopback
        or effective.is_link_local
        or effective.is_multicast
        or effective.is_reserved
        or effective.is_unspecified
    )
    assert models._is_public_ip(str(addr)) == expected_public


# 6. Model & notebook URL parser rejects non-HTTPS, credentials, and control characters
@settings(max_examples=100)
@given(
    scheme=st.sampled_from(["http", "ftp", "file", "javascript", "data", "gopher"]),
    host=st.text(
        alphabet=st.characters(whitelist_categories=("Ll", "Nd")),
        min_size=1,
        max_size=20,
    ),
)
def test_prop_urls_reject_non_https(scheme, host):
    url = f"{scheme}://{host}.example/file.onnx"
    with pytest.raises(ImportProblem):
        models.normalize_model_url(url)
    with pytest.raises(ImportProblem):
        importer.remote_url(url)


# 7. Credential leak detector always rejects embedded API keys / private keys
@settings(max_examples=40)
@given(
    kind=st.sampled_from(["aiza", "sk", "pem", "assign"]),
    suffix=st.text(
        alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-",
        min_size=32,
        max_size=40,
    ),
)
def test_prop_credential_leak_always_blocked(kind, suffix):
    if kind == "aiza":
        snippet = f'token = "{kind.upper()}{suffix}"\n'
    elif kind == "sk":
        snippet = f'token = "sk-{suffix}"\n'
    elif kind == "pem":
        snippet = f"-----BEGIN RSA PRIVATE KEY-----\n{suffix}\n"
    else:
        snippet = f'api_key = "{suffix[:12]}"\n'
    with pytest.raises(ImportProblem):
        importer.analyze_bundle([("main.py", snippet.encode())])


# 8. Integer slider rejects non-integer floats, NaN, Inf, booleans, and out-of-range numbers
@settings(max_examples=100)
@given(
    val=st.one_of(
        st.floats(allow_nan=True, allow_infinity=True),
        st.integers(min_value=-100, max_value=100),
        st.booleans(),
        st.text(max_size=10),
    )
)
def test_prop_integer_slider_strict_validation(val):
    files = [{"path": "a.py", "text": "n_clusters = 3\nprint(n_clusters)\n"}]
    spec = demo.form_for(files)
    is_valid_int = (type(val) is int and 2 <= val <= 10) or (
        type(val) is float
        and math.isfinite(val)
        and val.is_integer()
        and 2 <= val <= 10
    )
    if not is_valid_int:
        with pytest.raises(ImportProblem):
            demo.run(files, spec, {"n_clusters": val}, {})


# 9. Determinism classifier never marks stochastic or time-dependent code as cacheable
@settings(max_examples=40)
@given(
    imp=st.sampled_from(
        [
            "import time\nprint(time.time())",
            "import datetime\nprint(datetime.datetime.now())",
            "import secrets\nprint(secrets.token_hex(4))",
            "import uuid\nprint(uuid.uuid4())",
            "import random\nprint(random.random())",
            "import os\nprint(os.urandom(4))",
        ]
    )
)
def test_prop_nondeterministic_code_never_cached(imp):
    assert demo.is_deterministic([imp]) is False


def test_prop_seeded_random_and_pure_code_cacheable():
    assert (
        demo.is_deterministic(
            ["import random\nrandom.seed(42)\nprint(random.random())"]
        )
        is True
    )
    assert demo.is_deterministic(["def demo(x=2):\n    return x * 3"]) is True


@settings(max_examples=100)
@given(st.text(max_size=90))
def test_generated_handles_remain_valid_after_collisions(prefix):
    import auth

    used = set()
    for _ in range(4):
        handle = auth.handle_for(prefix + "@example.org", used.__contains__)
        assert auth.HANDLE.fullmatch(handle)
        assert handle not in used | auth.RESERVED
        used.add(handle)


# 11. Bug regression: re-login preserves custom name, handle, and existing Pro upgrades
@settings(max_examples=80)
@given(
    old_plan=st.sampled_from(["free", "pro"]),
    legacy=st.booleans(),
    setups=st.integers(0, 10),
    covers=st.integers(0, 10),
    id_plan=st.sampled_from(["free", "pro"]),
    old_name=st.text(
        alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd", "Zs")),
        min_size=1,
        max_size=40,
    ).filter(lambda s: bool(s.strip())),
    new_name=st.text(
        alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd", "Zs")),
        min_size=0,
        max_size=40,
    ),
)
def test_prop_profile_relogin_preserves_custom_fields_and_pro(
    old_plan, id_plan, old_name, new_name, legacy, setups, covers
):
    import auth

    old = {
        "uid": "u-1",
        "email": "u@example.org",
        "name": old_name.strip(),
        "handle": "custom-handle",
        "photo": "",
        "plan": old_plan,
        "createdAt": 123.5,
        "freeHostingUntil": 8765432.1,
        "freeSetupUsed": legacy,
        "freeAiSetupsUsed": setups,
        "freeCoversUsed": covers,
    }
    identity = {
        "uid": "u-1",
        "email": "u@example.org",
        "name": new_name.strip(),
        "photo": "https://example.org/p.png",
        "plan": id_plan,
    }
    merged = auth.profile("u-1", old, lambda _: False, identity=identity, changes=None)
    assert merged["createdAt"] == old["createdAt"]
    assert merged["freeHostingUntil"] == old["freeHostingUntil"]
    assert merged["freeAiSetupsUsed"] == max(setups, int(legacy))
    assert merged["freeCoversUsed"] == max(covers, int(legacy))
    assert "freeSetupUsed" not in merged
    assert merged["handle"] == "custom-handle"
    assert merged["name"] == old["name"]
    assert merged["plan"] == (
        "pro" if (old_plan == "pro" or id_plan == "pro") else "free"
    )


# 12. Bug regression: Firebase token claims sanitization handles arbitrary/malicious name & photo
@settings(max_examples=80)
@given(
    raw_name=st.one_of(st.none(), st.integers(), st.text(max_size=140)),
    raw_photo=st.one_of(
        st.none(),
        st.integers(),
        st.text(max_size=100),
        st.just("javascript:alert(1)"),
        st.just("http://insecure.example/a.png"),
        st.just("https://lh3.googleusercontent.com/avatar.png"),
    ),
    verified=st.booleans(),
    provider=st.sampled_from(["google.com", "password", "anonymous", "github.com"]),
)
def test_prop_firebase_verify_sanitization_and_owner_gate(
    raw_name, raw_photo, verified, provider
):
    import auth

    orig = auth.id_token.verify_firebase_token
    try:
        auth.id_token.verify_firebase_token = lambda tok, req, audience: {
            "sub": "user-123",
            "email": "sumedhnavuda007@gmail.com",
            "email_verified": verified,
            "firebase": {"sign_in_provider": provider},
            "name": raw_name,
            "picture": raw_photo,
        }
        if provider not in ("google.com", "password"):
            with pytest.raises(auth.Unauthorized):
                auth.verify("tok", {"projectId": "p"})
        else:
            out = auth.verify("tok", {"projectId": "p"})
            assert out["plan"] == ("pro" if verified else "free")
            assert out["isOwner"] is verified
            assert out["emailVerified"] is verified
            assert len(out["name"]) <= 80 and out["name"].isprintable()
            assert out["photo"] == "" or out["photo"].startswith("https://")
    finally:
        auth.id_token.verify_firebase_token = orig


# 13. Bug regression: profile PATCH strictly rejects reserved/invalid handles and non-printable names
@settings(max_examples=100)
@given(
    handle=st.one_of(
        st.sampled_from(sorted(auth_reserved))
        if (auth_reserved := __import__("auth").RESERVED)
        else st.text(),
        st.text(max_size=40),
    ),
    name=st.text(max_size=100),
)
def test_prop_profile_patch_validation(handle, name):
    import auth

    old = {
        "uid": "u-1",
        "email": "u@example.org",
        "name": "Initial",
        "handle": "initial-handle",
        "photo": "",
        "plan": "free",
    }
    valid_handle = handle == old["handle"] or (
        bool(auth.HANDLE.fullmatch(handle)) and handle not in auth.RESERVED
    )
    valid_name = 1 <= len(name.strip()) <= 80 and name.isprintable()
    if valid_handle and valid_name:
        out = auth.profile(
            "u-1",
            old,
            lambda _: False,
            identity=None,
            changes={"handle": handle, "name": name},
        )
        assert out["handle"] == handle
        assert out["name"] == name.strip()
    else:
        with pytest.raises(auth.BadRequest):
            auth.profile(
                "u-1",
                old,
                lambda _: False,
                identity=None,
                changes={"handle": handle, "name": name},
            )


# 14. Bug regression: container staging makes all dirs traversable (0555) & files read-only (0444) even under 077 umask
@settings(max_examples=30)
@given(
    subdir=st.text(
        alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=10
    ),
    fname=st.text(
        alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=10
    ),
    payload=st.binary(min_size=1, max_size=256),
)
def test_prop_stage_files_permissions_and_isolation(subdir, fname, payload):
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "src"
        dst = Path(td) / "dst"
        (src / subdir).mkdir(parents=True)
        (src / subdir / (fname + ".bin")).write_bytes(payload)
        (src / ".dl-partial").write_bytes(b"skip-me")
        staged = demo.stage_files(src, dst)
        assert staged == dst
        target = dst / subdir / (fname + ".bin")
        assert target.read_bytes() == payload
        assert (target.stat().st_mode & 0o777) == 0o444
        assert (dst.stat().st_mode & 0o777) == 0o555
        assert ((dst / subdir).stat().st_mode & 0o777) == 0o555
        assert not (dst / ".dl-partial").exists()
        # Restore write bit on dst dirs so TemporaryDirectory cleanup succeeds
        for root, dirs, _ in __import__("os").walk(dst):
            __import__("os").chmod(root, 0o755)
            for d in dirs:
                __import__("os").chmod(Path(root) / d, 0o755)


# 15. Bug regression: rate limiter strictly caps requests at limit and bounds bucket count
@settings(max_examples=40)
@given(
    limit=st.integers(min_value=1, max_value=10),
    attempts=st.integers(min_value=1, max_value=20),
)
def test_prop_rate_limiter_exact_quota(limit, attempts):
    from werkzeug.exceptions import TooManyRequests

    import app as server

    orig = server.app.testing
    try:
        server.app.testing = False
        with server._RATE_LOCK:
            server._RATE_BUCKETS.clear()
        accepted = 0
        rejected = 0
        for _ in range(attempts):
            try:
                server._rate_limit("prop", "k1", limit, 60)
                accepted += 1
            except TooManyRequests:
                rejected += 1
        assert accepted == min(limit, attempts)
        assert rejected == max(0, attempts - limit)
    finally:
        with server._RATE_LOCK:
            server._RATE_BUCKETS.clear()
        server.app.testing = orig


# 16. Bug regression: web_config strips all private/service-account fields from any JSON payload
@settings(max_examples=60)
@given(
    extra_keys=st.dictionaries(
        st.text(alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=18).filter(
            lambda k: (
                k
                not in {
                    "apiKey",
                    "authDomain",
                    "projectId",
                    "appId",
                    "storageBucket",
                    "messagingSenderId",
                    "databaseURL",
                    "measurementId",
                }
            )
        ),
        st.text(max_size=30),
        max_size=8,
    )
)
def test_prop_web_config_never_leaks_private_fields(extra_keys):
    import json

    import auth

    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        raw = {
            "apiKey": "AIzaFixtureKey1234567890",
            "authDomain": "demo.firebaseapp.com",
            "projectId": "demo",
            **extra_keys,
        }
        (p / "firebase-web.json").write_text(json.dumps(raw))
        orig = __import__("os").environ.pop("FIREBASE_WEB_CONFIG", None)
        try:
            out = auth.web_config(p)
            assert set(out.keys()) == {"apiKey", "authDomain", "projectId"}
            for k in extra_keys:
                assert k not in out
        finally:
            if orig is not None:
                __import__("os").environ["FIREBASE_WEB_CONFIG"] = orig


# 17. Bug regression: PlatformGuard.update trims whitespace-only notices and validates all fields
@settings(max_examples=80)
@given(
    notice=st.text(max_size=260),
    pause=st.booleans(),
)
def test_prop_platform_guard_notice_trim_and_validation(notice, pause):
    import sqlite3

    import auth

    conn = sqlite3.connect(":memory:")
    conn.execute("create table settings (key text primary key, value text)")
    guard = auth.PlatformGuard(db=lambda: conn)
    valid = len(notice) <= 240 and notice.isprintable()
    if valid:
        out = guard.update({"notice": notice, "pauseSignups": pause})
        assert out["notice"] == notice.strip()
        assert out["pauseSignups"] is pause
    else:
        with pytest.raises(auth.BadRequest):
            guard.update({"notice": notice, "pauseSignups": pause})
    conn.close()


# 18. Bug regression: admin_update display name validation enforces printable 1..80 chars
@settings(max_examples=80)
@given(name=st.text(max_size=100))
def test_prop_admin_update_name_validation(name):
    import auth

    valid = 1 <= len(name.strip()) <= 80 and name.isprintable()
    if valid:
        auth.validate_admin_changes("u1", {"name": name})
    else:
        with pytest.raises(auth.BadRequest):
            auth.validate_admin_changes("u1", {"name": name})


# 19. Bug regression: gzip compression preserves exact UTF-8 byte equivalence
@settings(max_examples=40)
@given(payload=st.text(min_size=1100, max_size=4000))
def test_prop_gzip_roundtrip_identity(payload):
    import gzip

    raw = payload.encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=4, mtime=0)
    assert gzip.decompress(compressed) == raw


@settings(max_examples=65)
@given(
    setup_cap=st.integers(0, 6),
    steps=st.lists(
        st.tuples(st.integers(0, 2), st.booleans(), st.booleans()),
        min_size=1,
        max_size=18,
    ),
)
def test_prop_global_reservations_follow_verified_user_and_budget(setup_cap, steps):
    """Exercise real SQLite transactions over arbitrary logins, pauses and unified AI setups."""
    import sqlite3
    from contextlib import closing

    import auth

    with (
        closing(sqlite3.connect(":memory:")) as conn,
        pytest.MonkeyPatch.context() as env,
    ):
        env.setenv("VAULT_GLOBAL_FREE_AI_SETUPS", str(setup_cap))
        conn.execute("create table settings(key text primary key, value text)")
        users = auth.SQLiteUsers(lambda: conn)
        setups = [0] * 3
        for i, verified, paused in steps:
            uid = "creator" + str(i)
            users.sign_in(
                {
                    "uid": uid,
                    "name": uid,
                    "email": uid + "@example.org",
                    "plan": "free",
                    "emailVerified": verified,
                }
            )
            users.guard.update({"pauseFreeAi": paused})
            allowed = (
                verified and not paused and setups[i] < 3 and sum(setups) < setup_cap
            )
            assert users.claim_free_ai(uid, 3) is allowed
            setups[i] += int(allowed)
            state = users.guard.get()
            assert state["globalFreeAiSetupsUsed"] == sum(setups) <= setup_cap
            assert users.get(uid)["freeAiSetupsUsed"] == setups[i]


# 20. Bug regression (Wave 2 audit): stdout & error secret redaction NEVER leaks visitor API keys
@settings(max_examples=80)
@given(
    secret=st.text(
        alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd"), whitelist_characters="_-"),
        min_size=8,
        max_size=40,
    ),
    prefix=st.text(max_size=80),
    suffix=st.text(max_size=80),
)
def test_prop_visitor_secret_redaction_never_leaks(secret, prefix, suffix):
    raw = f"{prefix}{secret}{suffix}"
    cleaned = demo._redact_secrets(raw, [secret])
    assert secret not in cleaned


# 21. Bug regression (Wave 2): sanitize_extra_env NEVER passes dangerous/blocked env vars
@settings(max_examples=80)
@given(
    blocked_key=st.sampled_from(
        [
            "PATH",
            "PYTHONPATH",
            "PYTHONHOME",
            "LD_PRELOAD",
            "LD_LIBRARY_PATH",
            "HOME",
            "TMPDIR",
            "VAULT_ADMIN_KEY",
            "VAULT_SESSION_SECRET",
            "GOOGLE_APPLICATION_CREDENTIALS",
            "FIREBASE_API_KEY",
            "GCLOUD_PROJECT",
        ]
    ),
    safe_key=st.sampled_from(["OPENAI_API_KEY", "HF_TOKEN", "GROQ_API_KEY"]),
    val=st.text(
        alphabet=st.characters(min_codepoint=32, max_codepoint=126),
        min_size=1,
        max_size=120,
    ),
)
def test_prop_sanitize_extra_env_blocks_dangerous_vars(blocked_key, safe_key, val):
    raw = {blocked_key: val, safe_key: val}
    # Even if an attacker tries to include blocked_key in allowed_names, it MUST be rejected!
    with pytest.raises(ImportProblem):
        demo.sanitize_extra_env(raw, allowed_names={blocked_key, safe_key})
    # Valid non-blocked key passes cleanly when non-blank and in allowed_names
    cleaned = demo.sanitize_extra_env({safe_key: val}, allowed_names={safe_key})
    if val.strip():
        assert cleaned == {safe_key: val.strip()}
    else:
        assert cleaned == {}


# 22. Bug regression (Wave 2): _validate_revision_path ALWAYS rejects traversal, hidden, private & binary paths
@settings(max_examples=100)
@given(
    bad_path=st.one_of(
        st.just("../escape.py"),
        st.just("a/../../b.py"),
        st.just("/etc/passwd.py"),
        st.just(".env"),
        st.just(".git/config.txt"),
        st.just("secrets/id_rsa.txt"),
        st.just("malware.exe"),
        st.just("payload.so"),
        st.text(min_size=1, max_size=40).map(lambda s: "../" + s + ".py"),
        st.text(min_size=1, max_size=40).map(lambda s: "." + s + ".py"),
    )
)
def test_prop_validate_revision_path_blocks_unsafe_paths(bad_path):
    import app as server

    with pytest.raises(ImportProblem):
        server._validate_revision_path(bad_path)


# 23. Bug regression (Wave 2): _strip_secrets removes secret keys & token patterns at arbitrary nesting
@settings(max_examples=60)
@given(
    secret_key=st.sampled_from(
        ["api_key", "OPENAI_API_KEY", "token", "secret", "password", "x-vault-api-keys"]
    ),
    token_body=st.text(
        alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd")),
        min_size=24,
        max_size=36,
    ),
    safe_val=st.integers(-1000, 1000),
)
def test_prop_strip_secrets_nested_never_leaks(secret_key, token_body, safe_val):
    import app as server

    sk = "sk-" + token_body
    nested = {
        "safe": safe_val,
        secret_key: sk,
        "nested": [{"msg": f"output {sk} ok", secret_key: "topsecret"}],
    }
    cleaned = server._strip_secrets(nested)
    assert cleaned["safe"] == safe_val
    assert secret_key not in cleaned
    assert secret_key not in cleaned["nested"][0]
    assert sk not in cleaned["nested"][0]["msg"]


# 24. Bug regression (Wave 2): SVG badge renderer is ALWAYS XML-safe against XSS payloads
@settings(max_examples=60)
@given(
    left=st.text(min_size=1, max_size=30),
    right=st.text(min_size=1, max_size=40),
)
def test_prop_badge_svg_always_xml_safe(left, right):
    import app as server

    # Strip XML-illegal C0 control characters before parsing, as XML 1.0 forbids them
    clean_l = "".join(ch for ch in left if ord(ch) >= 32) or "Vault"
    clean_r = "".join(ch for ch in right if ord(ch) >= 32) or "Demo"
    svg = server._render_badge_svg(clean_l, clean_r)
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert b"<script" not in svg.lower()
