import atexit
import base64
import copy
import gzip
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import time
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from threading import Lock
from urllib.parse import unquote
from xml.sax.saxutils import escape as xml_escape

from flask import (
    Flask,
    Response,
    abort,
    g,
    redirect,
    request,
    send_from_directory,
    session,
)
from PIL import Image, ImageDraw
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

import auth
import demo
import designer
import doctor
import models
from importer import (
    CATEGORIES,
    LIMIT,
    PRIVATE as IMPORTER_PRIVATE,
    SKIP as IMPORTER_SKIP,
    TEXT as IMPORTER_TEXT,
    ImportProblem,
    analyze_bundle,
    fetch_notebook,
    inspect_code,
    notebook as parse_notebook,
    raster,
)

ROOT = Path(__file__).resolve().parent
DATA = Path(os.getenv("VAULT_DATA", ROOT / ".vault"))
DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
if os.geteuid() == 0 and demo.sandbox_mode() == "container":
    if DATA.stat().st_uid != 0:
        os.chown(DATA, 0, 0)
    DATA.chmod(0o700)
FIREBASE = auth.web_config(DATA)
STORAGE = Path(os.getenv("VAULT_STORAGE", DATA))
STORAGE.mkdir(parents=True, exist_ok=True)


def secret(name):
    path = DATA / name
    if not path.exists():
        with open(
            path, "x", opener=lambda p, flags: os.open(p, flags, 0o600)
        ) as handle:
            handle.write(secrets.token_urlsafe(32) + "\n")
    return path.read_text().strip()


ADMIN = os.getenv("VAULT_ADMIN_KEY") or secret("admin-key")
app = Flask(__name__, static_folder=None)
if os.getenv("VAULT_HTTPS") == "1":
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config.update(
    SECRET_KEY=os.getenv("VAULT_SESSION_SECRET") or secret("session-secret"),
    MAX_CONTENT_LENGTH=LIMIT + 1000000,
    SESSION_COOKIE_SAMESITE="Strict",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_REFRESH_EACH_REQUEST=False,
    SESSION_COOKIE_SECURE=os.getenv("VAULT_HTTPS") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    MAX_FORM_PARTS=1600,
)


# Bounded in-memory caches (keyed by DATA path + DB state signature so direct DB mutations never serve stale data)
_IMG_CACHE: OrderedDict[tuple[str, str, int], tuple[str, bytes]] = OrderedDict()
_IMG_LOCK = Lock()
_IMG_MAX = 128

_BADGE_CACHE: OrderedDict[tuple[str, int, str], tuple[float, bytes]] = OrderedDict()
_BADGE_MAX = 256
_COVER_PNG_CACHE: OrderedDict[tuple[str, int, str], tuple[float, bytes]] = OrderedDict()
_COVER_PNG_MAX = 128
_BUNDLE_CACHE: OrderedDict[tuple[str, int, str], dict] = OrderedDict()
_BUNDLE_MAX = 128
_FALLBACK_COVER_PNG: bytes | None = None

_STATIC_GZIP_CACHE: OrderedDict[str, bytes] = OrderedDict()
_STATIC_GZIP_LOCK = Lock()
_STATIC_GZIP_MAX = 32

_CACHE_LOCK = Lock()
_LIST_CACHE: dict[tuple[str, int], tuple[float, list[dict]]] = {}
_VAULT_CACHE: OrderedDict[tuple[str, int, str], dict] = OrderedDict()
_VAULT_MAX = 256
_PROJECT_CACHE: OrderedDict[tuple[str, int, str], tuple] = OrderedDict()
_PROJECT_MAX = 256
_ACCESS_CACHE: OrderedDict[tuple[str, int, str], tuple[bool, str]] = OrderedDict()
_ACCESS_MAX = 512
_MEM_GEN = 0

MAX_PIN_COUNT = 3
MAX_PIN_BYTES = 256 * 1024
MAX_BUNDLE_BINARY_BYTES = 5 * 1024 * 1024
MAX_BUNDLE_TOTAL_BINARY_BYTES = 15 * 1024 * 1024
MAX_ROLLBACK_BYTES = 25 * 1024 * 1024
_SECRET_KEY_RE = re.compile(
    r"(?i)(?:^|[_-])(?:api[_-]?keys?|tokens?|secrets?|passwords?|authorization|credentials?|x[_-]vault[_-]api[_-]keys|x[_-]gemini[_-]key)(?:$|[_-])"
)
_SECRET_VALUE_RE = re.compile(
    r"(?:-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[\w-]{30,}|sk-[\w-]{20,})"
)
_IMPORT_CREDENTIAL_RE = re.compile(
    r"(?i)(?:password|api[_-]?key|secret|access[_-]?token)\s*[=:]\s*['\"][^'\"]{6}|-----BEGIN .*PRIVATE KEY|AIza[\w-]{30}|sk-[\w-]{20}"
)


def _db_sig() -> int:
    return _MEM_GEN


def _invalidate_caches(pid: str | None = None, evict_images: bool = False):
    global _MEM_GEN
    with _CACHE_LOCK:
        _MEM_GEN += 1
        _LIST_CACHE.clear()
        _VAULT_CACHE.clear()
        if pid is None:
            _PROJECT_CACHE.clear()
            _ACCESS_CACHE.clear()
            _BADGE_CACHE.clear()
            _COVER_PNG_CACHE.clear()
            _BUNDLE_CACHE.clear()
        else:
            for k in [k for k in _PROJECT_CACHE if k[2] == pid]:
                _PROJECT_CACHE.pop(k, None)
            for k in [k for k in _ACCESS_CACHE if k[2] == pid]:
                _ACCESS_CACHE.pop(k, None)
            for k in [k for k in _BADGE_CACHE if k[2] == pid]:
                _BADGE_CACHE.pop(k, None)
            for k in [k for k in _COVER_PNG_CACHE if k[2] == pid]:
                _COVER_PNG_CACHE.pop(k, None)
            for k in [k for k in _BUNDLE_CACHE if k[2] == pid]:
                _BUNDLE_CACHE.pop(k, None)
    if evict_images and pid is not None:
        _evict_project_images(pid)


_STATS_LOCK = Lock()
_PENDING_VIEWS: dict[tuple[str, str], int] = {}
_PENDING_RUNS: dict[tuple[str, str], int] = {}
_STATS_LAST_FLUSH = 0.0
_STATS_PENDING_COUNT = 0


def _record_stat(kind: str, pid: str):
    global _STATS_PENDING_COUNT
    key = (str(DATA), pid)
    should_flush = False
    now = time.monotonic()
    with _STATS_LOCK:
        bucket = _PENDING_VIEWS if kind == "views" else _PENDING_RUNS
        bucket[key] = bucket.get(key, 0) + 1
        _STATS_PENDING_COUNT += 1
        if _STATS_PENDING_COUNT >= 25 or (now - _STATS_LAST_FLUSH) >= 5.0:
            should_flush = True
    if should_flush:
        _flush_stats()


def _flush_stats(target_data: Path | None = None):
    global _STATS_LAST_FLUSH, _STATS_PENDING_COUNT
    data_str = str(target_data or DATA)
    with _STATS_LOCK:
        views = {
            pid: n for (d, pid), n in _PENDING_VIEWS.items() if d == data_str and n > 0
        }
        runs = {
            pid: n for (d, pid), n in _PENDING_RUNS.items() if d == data_str and n > 0
        }
        for pid in views:
            _PENDING_VIEWS.pop((data_str, pid), None)
        for pid in runs:
            _PENDING_RUNS.pop((data_str, pid), None)
        _STATS_LAST_FLUSH = time.monotonic()
        _STATS_PENDING_COUNT = sum(_PENDING_VIEWS.values()) + sum(
            _PENDING_RUNS.values()
        )
    if not views and not runs:
        return
    try:
        conn = sqlite3.connect(Path(data_str) / "vault.db", timeout=5)
        try:
            with conn:
                if views:
                    conn.executemany(
                        "update projects set views=views+? where id=?",
                        [(n, pid) for pid, n in views.items()],
                    )
                if runs:
                    conn.executemany(
                        "update projects set runs=runs+? where id=?",
                        [(n, pid) for pid, n in runs.items()],
                    )
        finally:
            conn.close()
    except sqlite3.Error:
        pass


atexit.register(_flush_stats)


def clear_all_caches():
    _invalidate_caches()
    with _IMG_LOCK:
        _IMG_CACHE.clear()
    with _STATS_LOCK:
        _PENDING_VIEWS.clear()
        _PENDING_RUNS.clear()
    if hasattr(users, "clear_cache"):
        users.clear_cache()
    users.guard.invalidate()
    demo.clear_caches()


# Lightweight sliding-window rate limiter for public SaaS budget protection
_RATE_BUCKETS: OrderedDict[str, deque[float]] = OrderedDict()
_RATE_LOCK = Lock()
_RATE_MAX_KEYS = 4096


def _client_ip():
    return request.remote_addr or "unknown"


def _rate_limit(scope: str, key: str, limit: int, window_s: int):
    if app.testing and not os.getenv("VAULT_ENFORCE_RATE_LIMIT"):
        return
    now = time.monotonic()
    bucket_key = f"{scope}:{key}"
    with _RATE_LOCK:
        q = _RATE_BUCKETS.get(bucket_key)
        if q is None:
            q = deque()
            _RATE_BUCKETS[bucket_key] = q
        else:
            _RATE_BUCKETS.move_to_end(bucket_key)
        cutoff = now - window_s
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= limit:
            abort(429, "Too many requests. Please wait a moment and try again.")
        q.append(now)
        while len(_RATE_BUCKETS) > _RATE_MAX_KEYS:
            _RATE_BUCKETS.popitem(last=False)


def _known_models(meta):
    return [m["path"] for m in meta.get("bundledModels", [])] + [
        m["path"] for m in meta.get("models", [])
    ]


def _evict_project_images(pid):
    with _IMG_LOCK:
        for k in [k for k in _IMG_CACHE if k[1] == pid]:
            _IMG_CACHE.pop(k, None)


def free_project_limit():
    return auth.free_limit("PROJECT_LIMIT", 3)


def free_plan():
    return {
        "freeProjectLimit": free_project_limit(),
        "freeHostingDays": auth.free_hosting_days(),
        "freeAiSetups": auth.free_limit("AI_SETUPS", 3),
    }


class PlanLimit(Exception):
    pass


@app.errorhandler(PlanLimit)
def plan_limit(_):
    limit = free_project_limit()
    days = auth.free_hosting_days()
    duration = "3 months" if days == 90 else f"{days} day{'s' if days != 1 else ''}"
    return {
        "error": f"Free includes {limit} project{'s' if limit != 1 else ''} and {duration} of free hosting. Upgrade to Pro for unlimited projects.",
        "code": "PLAN_LIMIT",
    }, 402


def project_count(uid):
    return (
        db()
        .execute("select count(*) from projects where owner_uid=?", (uid,))
        .fetchone()[0]
    )


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DATA / "vault.db", timeout=10)
        g.db.execute("pragma busy_timeout=5000")
        g.db.execute("pragma foreign_keys=on")
    return g.db


@app.teardown_appcontext
def close_db(_):
    if "db" in g:
        g.db.close()


def store(pid, data, uid, limit, assets=None):
    meta, files, images = data
    validated_assets = []
    base = (STORAGE / "assets" / pid).resolve() if assets else None
    if assets:
        for rel, raw in assets.items():
            target = (base / models.clean_relpath(rel)).resolve()
            if base != target and base not in target.parents:
                raise ImportProblem("Invalid bundled asset path.")
            validated_assets.append((target, raw))
    wrote_assets = False
    try:
        with db():
            # Serialize the quota check and insert, including simultaneous imports.
            db().execute("begin immediate")
            if limit is not None and project_count(uid) >= limit:
                raise PlanLimit
            db().execute(
                "insert into projects(id,created,published,meta,files,owner_uid) values(?,?,?,?,?,?)",
                (pid, time.time(), False, json.dumps(meta), json.dumps(files), uid),
            )
            if validated_assets:
                base.mkdir(parents=True, exist_ok=True)
                wrote_assets = True
                for target, raw in validated_assets:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(raw)
            db().executemany(
                "insert into images values(?,?,?)",
                [(pid, i, blob) for i, blob in enumerate(images)],
            )
    except Exception:
        if wrote_assets and base and base.exists():
            models.clear_project_storage(STORAGE, pid)
        raise
    if wrote_assets:
        models.bump_storage_generation()
    _invalidate_caches(pid)


def init():
    db().execute("pragma journal_mode=wal")
    db().executescript("""
    create table if not exists projects (id text primary key, created real, published integer, meta text, files text, owner_uid text not null default 'local-admin');
    create table if not exists images (pid text references projects on delete cascade, idx integer, image blob, primary key(pid,idx));
    create table if not exists project_rollbacks (pid text primary key references projects on delete cascade, snapshot text not null, size_bytes integer not null default 0);
    create table if not exists settings (key text primary key, value text);
    create index if not exists idx_projects_pub_created on projects(published, created desc);
    """)
    with db():
        db().execute("begin immediate")
        columns = {row[1] for row in db().execute("pragma table_info(projects)")}
        for column in ("views", "runs"):
            if column not in columns:
                db().execute(
                    f"alter table projects add column {column} integer not null default 0"
                )
        if "owner_uid" not in columns:
            db().execute(
                "alter table projects add column owner_uid text not null default 'local-admin'"
            )
        db().execute(
            "create index if not exists idx_projects_owner on projects(owner_uid)"
        )
        if "value" not in {
            row[1] for row in db().execute("pragma table_info(settings)")
        }:
            db().execute("alter table settings add column value text")
        db().execute("insert or ignore into settings(key) values ('initialized')")


with app.app_context():
    init()
    users = auth.user_store(db, FIREBASE)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _compact_fp(fp: dict) -> dict:
    return {
        "digest": fp.get("digest", ""),
        "filenames": list(fp.get("filenames", [])),
        "symbols": list(fp.get("symbols", []))[:200],
        "imports": list(fp.get("imports", []))[:100],
        "entrypoint_sig": list(fp.get("entrypoint_sig", [])),
        "line_count": int(fp.get("line_count", 0)),
        "file_hashes": dict(fp.get("file_hashes", {})),
    }


def _compute_doctor(files, spec=None, missing_models=None):
    if missing_models is None and isinstance(spec, dict):
        missing_models = spec.get("missingModels")
    has_controls = (
        bool(spec.get("fields") or spec.get("media"))
        if isinstance(spec, dict)
        else None
    )
    return doctor.diagnose_project(
        files,
        missing_models=missing_models,
        has_controls=has_controls,
    )


def _ensure_wave2_meta(meta: dict, files: list, spec: dict, created: float | None = None) -> dict:
    """Lazily backfill Demo Doctor, engine, API, revision, and pin metadata for legacy projects."""
    if not isinstance(meta.get("doctor"), dict):
        meta["doctor"] = _compute_doctor(files, spec=spec)
    if meta.get("engine_mode") not in ("auto", "browser", "server"):
        meta["engine_mode"] = "auto"
    if not isinstance(meta.get("api_requirements"), list):
        meta["api_requirements"] = list(meta["doctor"].get("api_requirements", []))
    if meta.get("api_mode") not in ("visitor", "saved"):
        meta["api_mode"] = "visitor" if meta["api_requirements"] else "saved"
    if not isinstance(meta.get("revision"), dict):
        fp = doctor.project_fingerprint(files, meta=meta)
        updated_at = (
            datetime.fromtimestamp(created, tz=timezone.utc).isoformat()
            if isinstance(created, (int, float)) and created > 0
            else _now_iso()
        )
        meta["revision"] = {
            "number": 1,
            "hash": fp["digest"][:8],
            "updated_at": updated_at,
            "can_rollback": False,
            "previous_hash": None,
            "last_verdict": None,
        }
    if not isinstance(meta.get("pinned_runs"), list):
        meta["pinned_runs"] = []
    return meta


def _sanitize_api_requirements(raw) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > 12:
        raise ImportProblem("Specify up to 12 API key environment variables.")
    out: list[dict] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            env_var = item.strip()
            custom_label = custom_provider = custom_hint = custom_detected = ""
        elif isinstance(item, dict):
            env_var = str(item.get("env_var", "")).strip()
            custom_label = str(item.get("label", "")).strip()[:80]
            custom_provider = str(item.get("provider", "")).strip()[:80]
            custom_hint = str(item.get("hint_url", "")).strip()[:240]
            custom_detected = str(item.get("detected_in", "")).strip()[:120]
        else:
            raise ImportProblem("Each API requirement must be an env var name or object.")
        if not demo.ENV_VAR_NAME_RE.fullmatch(env_var):
            raise ImportProblem(
                f"Invalid environment variable name '{env_var[:40]}'. Use UPPER_SNAKE_CASE."
            )
        if demo.is_blocked_env_var(env_var):
            raise ImportProblem(f"Environment variable '{env_var}' is not permitted.")
        if env_var in seen:
            continue
        seen.add(env_var)
        default_label, default_provider, default_hint = doctor._humanize_env_var(env_var)
        hint_url = (
            custom_hint
            if custom_hint.startswith("https://")
            else default_hint
        )
        out.append(
            {
                "env_var": env_var,
                "label": custom_label or default_label,
                "provider": custom_provider or default_provider,
                "hint_url": hint_url,
                "detected_in": custom_detected or "custom",
            }
        )
    return out


def _strip_secrets(obj, depth=0):
    if depth > 12:
        return None
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            key_str = str(k)
            if (
                key_str.lower() in ("env", "api_keys", "apikeys", "headers")
                or _SECRET_KEY_RE.search(key_str)
                or (
                    demo.ENV_VAR_NAME_RE.fullmatch(key_str)
                    and (
                        key_str.endswith(("_KEY", "_TOKEN", "_SECRET"))
                        or key_str in doctor.API_ENV_REGISTRY
                    )
                )
            ):
                continue
            cleaned[key_str] = _strip_secrets(v, depth + 1)
        return cleaned
    if isinstance(obj, list):
        return [_strip_secrets(item, depth + 1) for item in obj]
    if isinstance(obj, str):
        return _SECRET_VALUE_RE.sub("[redacted]", obj)
    return obj


def _parse_visitor_api_keys(meta: dict) -> dict[str, str]:
    raw_header = request.headers.get("X-Vault-Api-Keys")
    if not raw_header or meta.get("api_mode") != "visitor":
        return {}
    if len(raw_header) > 8192:
        raise ImportProblem("X-Vault-Api-Keys header is too large.")
    try:
        parsed = json.loads(raw_header)
    except ValueError:
        raise ImportProblem("X-Vault-Api-Keys header must be valid JSON.") from None
    allowed_vars = {
        req["env_var"]
        for req in meta.get("api_requirements", [])
        if isinstance(req, dict) and isinstance(req.get("env_var"), str)
    }
    return demo.sanitize_extra_env(parsed, allowed_names=allowed_vars)


def _is_project_public_with_expiry(pid: str) -> tuple[bool, float]:
    data_key = str(DATA)
    sig = _db_sig()
    ak = (data_key, sig, pid)
    with _CACHE_LOCK:
        access = _ACCESS_CACHE.get(ak)
        if access is not None:
            _ACCESS_CACHE.move_to_end(ak)
    if access is None:
        row = (
            db()
            .execute("select published,owner_uid from projects where id=?", (pid,))
            .fetchone()
        )
        if not row:
            return False, 0.0
        access = (bool(row[0]), row[1])
        with _CACHE_LOCK:
            _ACCESS_CACHE[ak] = access
            _ACCESS_CACHE.move_to_end(ak)
            while len(_ACCESS_CACHE) > _ACCESS_MAX:
                _ACCESS_CACHE.popitem(last=False)
    published, owner_uid = access
    if not published:
        return False, 0.0
    owner = users.get(owner_uid)
    if not owner:
        return False, 0.0
    until = hosting_until(owner)
    if until <= time.time():
        return False, 0.0
    return True, until


def _render_badge_svg(left: str = "Vault", right: str = "Try Live Demo") -> bytes:
    esc = {'"': "&quot;", "'": "&apos;"}
    l_txt = xml_escape(left, esc)
    r_txt = xml_escape(right, esc)
    label = xml_escape(f"{left}: {right}", esc)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="166" height="24" role="img" aria-label="{label}">'
        f"<title>{label}</title>"
        '<clipPath id="r"><rect width="166" height="24" rx="5" fill="#fff"/></clipPath>'
        '<g clip-path="url(#r)">'
        '<rect width="56" height="24" fill="#15181f"/>'
        '<rect x="56" width="110" height="24" fill="#2f6f5e"/>'
        "</g>"
        '<g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" '
        'text-rendering="geometricPrecision" font-size="11" font-weight="600">'
        f'<text x="28" y="16">{l_txt}</text>'
        f'<text x="111" y="16">{r_txt}</text>'
        "</g>"
        "</svg>"
    )
    return svg.encode("utf-8")


def _fallback_cover_png() -> bytes:
    global _FALLBACK_COVER_PNG
    if _FALLBACK_COVER_PNG is None:
        img = Image.new("RGB", (800, 420), (21, 24, 31))
        draw = ImageDraw.Draw(img)
        draw.rectangle([(0, 0), (800, 12)], fill=(47, 111, 94))
        draw.rounded_rectangle([(60, 80), (740, 340)], radius=24, fill=(30, 35, 45), outline=(47, 111, 94), width=2)
        draw.ellipse([(110, 150), (230, 270)], fill=(47, 111, 94))
        draw.rounded_rectangle([(270, 175), (640, 199)], radius=8, fill=(228, 232, 238))
        draw.rounded_rectangle([(270, 222), (520, 242)], radius=8, fill=(138, 150, 168))
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        _FALLBACK_COVER_PNG = buf.getvalue()
    return _FALLBACK_COVER_PNG


@app.before_request
def guard():
    if request.path.startswith("/api/owner/"):
        require_owner()
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.headers.get("X-Vault") != "1":
            abort(403)
        # A second tab may have swapped the shared cookie while Studio was open.
        account_uid = request.headers.get("X-Vault-Account")
        if (
            account_uid
            and session.get("uid")
            and unquote(account_uid) != session["uid"]
        ):
            abort(409, "The signed-in account changed. Reload Studio to continue.")
        if not session.get("uid") and request.endpoint not in (
            "login",
            "firebase_login",
            "run_demo",
            "download_models",
            "logout",
        ):
            abort(401)

    if (
        request.endpoint in ("run_demo", "download_models")
        and request.method == "POST"
        and session.get("is_owner") is not True
        and live_runs_paused(traffic_state())
    ):
        raise auth.HighLoad(
            "Our demo runner is under high load right now. You can still browse projects, "
            "view saved outputs, and read the code — please try running again in a few minutes."
        )


@app.errorhandler(auth.HighLoad)
def high_load(error):
    return {"error": str(error), "code": "HIGH_LOAD"}, 503


@app.errorhandler(demo.RunnerBusy)
def runner_busy(error):
    resp = app.make_response(
        (
            {
                "code": "RUNNER_BUSY",
                "error": str(error),
                "retry_after": 3,
            },
            503,
        )
    )
    resp.headers["Retry-After"] = "3"
    return resp


@app.after_request
def headers(response):
    auth_host = "https://" + FIREBASE["authDomain"] if FIREBASE else ""
    if request.path == "/pyodide-sandbox.html":
        response.headers.update(
            {
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": (
                    "default-src 'none'; frame-ancestors *; "
                    "script-src 'unsafe-inline' 'wasm-unsafe-eval' blob:; "
                    "worker-src blob:; connect-src 'none'"
                ),
            }
        )
    elif request.path == "/pyodide-worker.js":
        response.headers.update(
            {
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": (
                    "default-src 'none'; script-src 'self' 'wasm-unsafe-eval' blob:; connect-src 'none'"
                ),
            }
        )
    else:
        allow_embed = False
        if request.method in ("GET", "HEAD") and request.args.get("embed") == "1":
            m = re.fullmatch(r"/project/([A-Za-z0-9_-]+)", request.path)
            if m:
                try:
                    allow_embed, _ = _is_project_public_with_expiry(m.group(1))
                except sqlite3.Error:
                    allow_embed = False
        frame_ancestors = "*" if allow_embed else "'none'"
        hdrs = {
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                f"default-src 'self'; frame-ancestors {frame_ancestors}; object-src 'none'; base-uri 'none'; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https://*.googleusercontent.com; font-src 'self' data:; "
                "script-src 'self' https://apis.google.com; "
                "worker-src 'self' blob:; "
                f"frame-src 'self' {auth_host}; connect-src 'self' {auth_host} "
                "https://cdn.jsdelivr.net/pyodide/v0.27.5/full/ "
                "https://identitytoolkit.googleapis.com https://securetoken.googleapis.com https://www.googleapis.com"
            ),
        }
        if not allow_embed:
            hdrs["X-Frame-Options"] = "DENY"
        response.headers.update(hdrs)
    if request.path.startswith("/api/") and "Cache-Control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"
    if (
        response.status_code == 200
        and (response.content_length or 0) > 1024
        and "Content-Encoding" not in response.headers
        and (
            response.mimetype.startswith("text/")
            or response.mimetype
            in ("application/json", "application/javascript", "image/svg+xml")
        )
    ):
        response.vary.add("Accept-Encoding")
        # A weak validator can be shared by the identity and gzip representations.
        etag, _ = response.get_etag()
        if etag:
            response.set_etag(etag, weak=True)
        if request.method != "HEAD" and request.accept_encodings["gzip"] > 0:
            response.direct_passthrough = False
            is_hashed_asset = bool(
                re.fullmatch(
                    r"/assets/[^/]+-[A-Za-z0-9_-]{8,}\.[a-zA-Z0-9]+", request.path
                )
            )
            compressed = None
            if is_hashed_asset:
                with _STATIC_GZIP_LOCK:
                    compressed = _STATIC_GZIP_CACHE.get(request.path)
                    if compressed is not None:
                        _STATIC_GZIP_CACHE.move_to_end(request.path)
            if compressed is None:
                compressed = gzip.compress(
                    response.get_data(), compresslevel=4, mtime=0
                )
                if is_hashed_asset:
                    with _STATIC_GZIP_LOCK:
                        _STATIC_GZIP_CACHE[request.path] = compressed
                        _STATIC_GZIP_CACHE.move_to_end(request.path)
                        while len(_STATIC_GZIP_CACHE) > _STATIC_GZIP_MAX:
                            _STATIC_GZIP_CACHE.popitem(last=False)
            response.set_data(compressed)
            response.headers["Content-Encoding"] = "gzip"
    return response


@app.errorhandler(HTTPException)
def failure(e):
    return {
        "error": {
            401: "Sign in again to continue.",
            404: "This project is unavailable.",
            413: "Upload up to 50 MB at once.",
        }.get(e.code, e.description)
    }, e.code


@app.errorhandler(ImportProblem)
def invalid(e):
    return {"error": str(e)}, 400


@app.post("/api/login")
def login():
    _rate_limit("login", _client_ip(), 10, 300)
    if not isinstance(request.json, dict):
        abort(400)
    value = request.json.get("key")
    if (
        not isinstance(value, str)
        or not ADMIN
        or not secrets.compare_digest(value.encode(), ADMIN.encode())
    ):
        return {"error": "That admin key doesn’t match."}, 401
    start_session(users.get(auth.LOCAL["uid"]), owner=True)
    return {"ok": True}


def start_session(user, *, owner):
    session.clear()
    session.update(
        uid=user["uid"],
        email=user["email"],
        plan=user["plan"],
        admin=owner,
        is_owner=owner,
    )
    session.permanent = True


def traffic_state():
    try:
        return users.guard.get()
    except auth.GUARD_STORAGE_ERRORS:
        # Preserve browsing when guard storage is busy. Never fabricate
        # counter values for the owner console or a credit reservation.
        return (
            auth.PlatformGuard.defaults
            | auth.global_caps()
            | dict.fromkeys(auth.PlatformGuard.flags, True)
        )


def live_runs_paused(state):
    cap = state["globalComputeSecondsCap"]
    return bool(
        state["pauseLiveRuns"] or (cap > 0 and state["globalComputeSecondsUsed"] >= cap)
    )


def active_notice(state):
    return (
        state["notice"]
        if any(state[key] for key in auth.PlatformGuard.flags)
        or live_runs_paused(state)
        else ""
    )


def public_traffic():
    state = traffic_state()
    return {
        "notice": active_notice(state),
        "pauseLiveRuns": live_runs_paused(state)
        and session.get("is_owner") is not True,
    }


@app.get("/api/config")
def config():
    state = traffic_state()
    return {
        "pauseSignups": state["pauseSignups"],
        "notice": active_notice(state),
        "firebase": FIREBASE,
        "googleAuth": bool(FIREBASE),
        "emailAuth": bool(FIREBASE),
        "adminKeyLogin": bool(ADMIN),
        **free_plan(),
        "landingUrl": os.getenv("VAULT_LANDING_URL", ""),
    }


@app.post("/api/auth/firebase")
def firebase_login():
    _rate_limit("auth", _client_ip(), 20, 300)
    if not isinstance(request.json, dict):
        abort(400)
    identity = auth.verify(request.json.get("idToken"), FIREBASE)
    owner = identity["isOwner"] is True
    user = users.sign_in(identity)
    _invalidate_caches()
    # Only the newly verified identity can grant ownership. A stored Pro plan cannot.
    start_session(user, owner=owner)
    return {"user": user}


@app.post("/api/logout")
def logout():
    session.clear()
    return {"ok": True}


def current_user():
    uid = session.get("uid")
    user = users.get(uid) if uid else None
    if not user:
        abort(401)
    return user


def account(user):
    pro = user["plan"] == "pro"
    has_key = bool(designer.key(DATA))
    plan = free_plan()
    remaining = max(0, plan["freeAiSetups"] - user["freeAiSetupsUsed"])
    state = traffic_state()
    reason = ""
    if not pro:
        if (
            state["pauseFreeAi"]
            or state["globalFreeAiSetupsUsed"] >= state["globalFreeAiSetupsCap"]
        ):
            reason = "high_load"
        elif user.get("emailVerified") is not True:
            reason = "unverified_email"
    return {
        **plan,
        "isOwner": session.get("is_owner") is True,
        "freeHostingUntil": user["freeHostingUntil"],
        "freeAiSetupsRemaining": remaining,
        "user": user,
        "projectCount": project_count(user["uid"]),
        "projectLimit": None if pro else plan["freeProjectLimit"],
        "hasServerGemini": pro and has_key,
        "freeAiSetupAvailable": not pro and has_key and remaining > 0 and not reason,
        "freeAiPausedReason": reason,
        "notice": active_notice(state),
    }


@app.route("/api/me", methods=["GET", "PATCH"])
def me():
    if request.method == "PATCH":
        if not isinstance(request.json, dict) or set(request.json) - {"name", "handle"}:
            abort(400)
        user = users.save(session["uid"], changes=request.json)
        _invalidate_caches()
    else:
        user = current_user()
    return account(user)


def require_owner():
    if not session.get("uid"):
        abort(401)
    if session.get("is_owner") is not True:
        abort(403)


@app.patch("/api/owner/guard")
def update_guard():
    # The owner prefix and X-Vault header are checked in before_request.
    return {"guard": users.guard.update(request.get_json(silent=True))}


@app.patch("/api/owner/users/<uid>")
def update_user(uid):
    changes = request.get_json(silent=True)
    user = users.admin_update(uid, changes)
    _invalidate_caches()
    return {"user": user}


_storage_cache = None


def storage_size():
    # Avoid a remote filesystem walk on every moderation action.
    global _storage_cache
    key = (STORAGE, models.storage_generation())
    cached = _storage_cache
    if cached and cached[0] == key and cached[1] > time.monotonic():
        return cached[2]
    total = 0
    for folder in ("assets", "models", "rollbacks"):
        for base, _, names in os.walk(STORAGE / folder):
            for name in names:
                try:
                    total += os.stat(
                        os.path.join(base, name), follow_symlinks=False
                    ).st_size
                except FileNotFoundError:
                    continue
    _storage_cache = (key, time.monotonic() + 30, total)
    return total


@app.get("/api/owner/overview")
def overview():
    _flush_stats()
    fields = (
        "uid",
        "name",
        "email",
        "handle",
        "photo",
        "plan",
        "createdAt",
        "freeHostingUntil",
        "freeAiSetupsUsed",
    )
    directory = {}
    for user in users.list_all():
        directory[user["uid"]] = {
            **{key: user[key] for key in fields},
            "projectCount": 0,
            "publishedCount": 0,
            "draftCount": 0,
            "totalViews": 0,
            "totalRuns": 0,
        }

    # Read only the fields the console displays, never source files or generated layouts.
    rows = db().execute("""
        select id,owner_uid,created,published,views,runs,json_extract(meta,'$.title'),
            json_extract(meta,'$.category'),json_extract(meta,'$.live'),
            json_extract(meta,'$.count'),json_type(meta,'$.design')='object'
        from projects order by created desc
    """)
    projects = []
    for (
        pid,
        uid,
        created,
        pub,
        views,
        runs,
        title,
        category,
        live,
        count,
        design,
    ) in rows:
        owner = directory.get(uid, {})
        if owner:
            owner["projectCount"] += 1
            owner["publishedCount" if pub else "draftCount"] += 1
            owner["totalViews"] += views
            owner["totalRuns"] += runs
        projects.append(
            {
                "id": pid,
                "title": title,
                "category": category,
                "published": bool(pub),
                "live": bool(live),
                "created": created,
                "views": views,
                "runs": runs,
                "count": count or 0,
                "hasDesign": bool(design),
                "ownerUid": uid,
                "ownerHandle": owner.get("handle", ""),
                "ownerName": owner.get("name", ""),
                "ownerEmail": owner.get("email", ""),
            }
        )

    # In Firebase SaaS mode, hide the unused local-admin fallback account unless it owns projects or is the active session.
    if (
        FIREBASE
        and session.get("uid") != auth.LOCAL["uid"]
        and auth.LOCAL["uid"] in directory
        and directory[auth.LOCAL["uid"]]["projectCount"] == 0
    ):
        directory.pop(auth.LOCAL["uid"], None)

    records = sorted(directory.values(), key=lambda u: u["createdAt"], reverse=True)
    published = sum(p["published"] for p in projects)
    pro = sum(u["plan"] == "pro" for u in records)
    stats = {
        "totalUsers": len(records),
        "freeUsers": len(records) - pro,
        "proUsers": pro,
        "userGoal": 1000,
        "totalProjects": len(projects),
        "publishedProjects": published,
        "draftProjects": len(projects) - published,
        "projectGoal": 3000,
        "totalViews": sum(p["views"] for p in projects),
        "totalRuns": sum(p["runs"] for p in projects),
        "totalFreeAiSetupsUsed": sum(u["freeAiSetupsUsed"] for u in records),
        "dbSizeBytes": db().execute("pragma page_count").fetchone()[0]
        * db().execute("pragma page_size").fetchone()[0],
        "storageSizeBytes": storage_size(),
        **free_plan(),
    }
    return {
        "guard": users.guard.get(),
        "stats": stats,
        "users": records,
        "projects": projects,
        "viewerUid": session["uid"],
    }


def can_edit(uid):
    return bool(
        session.get("uid")
        and (session["uid"] == uid or session.get("is_owner") is True)
    )


def _fetch_project_record(pid, for_write=False):
    data_key = str(DATA)
    sig = _db_sig()
    ck = (data_key, sig, pid)
    with _CACHE_LOCK:
        hit = _PROJECT_CACHE.get(ck)
        if hit is not None:
            _PROJECT_CACHE.move_to_end(ck)
            uid, created, published, meta, files, spec = hit
            if for_write:
                return (
                    uid,
                    created,
                    published,
                    copy.deepcopy(meta),
                    copy.deepcopy(files),
                    spec,
                )
            return uid, created, published, dict(meta), files, spec
    row = (
        db()
        .execute(
            "select owner_uid,created,published,meta,files from projects where id=?",
            (pid,),
        )
        .fetchone()
    )
    if not row:
        return None
    uid, created, published, meta_raw, files_raw = row
    pub = bool(published)
    meta = json.loads(meta_raw)
    files = json.loads(files_raw)
    spec = demo.form_for(
        files,
        meta.get("entry"),
        meta.get("sampleImage"),
        known_models=_known_models(meta),
    )
    _ensure_wave2_meta(meta, files, spec, created=created)
    with _CACHE_LOCK:
        _PROJECT_CACHE[ck] = (uid, created, pub, meta, files, spec)
        _PROJECT_CACHE.move_to_end(ck)
        while len(_PROJECT_CACHE) > _PROJECT_MAX:
            _PROJECT_CACHE.popitem(last=False)
        _ACCESS_CACHE[ck] = (pub, uid)
        _ACCESS_CACHE.move_to_end(ck)
        while len(_ACCESS_CACHE) > _ACCESS_MAX:
            _ACCESS_CACHE.popitem(last=False)
    if for_write:
        return uid, created, pub, copy.deepcopy(meta), copy.deepcopy(files), spec
    return uid, created, pub, dict(meta), files, spec


def hosting_until(user):
    return float("inf") if user["plan"] == "pro" else user["freeHostingUntil"]


def publicly_available(uid, published):
    if not published:
        return False
    owner = users.get(uid)
    return owner is not None and hosting_until(owner) > time.time()


def load_project(pid, edit=False):
    if edit and not session.get("uid"):
        abort(401)
    rec = _fetch_project_record(pid, for_write=edit)
    if not rec:
        abort(404)
    uid, created, published, meta, files, _ = rec
    if not can_edit(uid):
        if edit:
            abort(403)
        if not publicly_available(uid, published):
            abort(404)
    return uid, created, published, meta, files


def load_project_with_spec(pid):
    rec = _fetch_project_record(pid, for_write=False)
    if not rec:
        abort(404)
    uid, created, published, meta, files, spec = rec
    if not can_edit(uid) and not publicly_available(uid, published):
        abort(404)
    return uid, created, published, meta, files, spec


def creator(user):
    return {"ownerHandle": user["handle"], "ownerName": user["name"]}


def project_list(user=None, mine=False):
    if not user and not mine:
        ck = (str(DATA), _db_sig())
        with _CACHE_LOCK:
            cached = _LIST_CACHE.get(ck)
            if cached is not None and cached[0] > time.time():
                return [dict(item) for item in cached[1]]
    condition = "owner_uid=?" if mine else "published=1"
    if user and not mine:
        condition += " and owner_uid=?"
    rows = (
        db()
        .execute(
            "select id,created,published,owner_uid,json_remove(meta,'$.design','$.designDraft','$.designError','$.models','$.previewOutputs','$.identity_fp','$.pinned_runs','$.ai_review') "
            f"from projects where {condition} order by created desc",
            (user["uid"],) if user else (),
        )
        .fetchall()
    )
    # Batch distinct profile reads instead of one Firestore call per card.
    owners = {user["uid"]: user} if user else users.many({row[3] for row in rows})
    if not mine:
        now = time.time()
        owners = {
            uid: owner for uid, owner in owners.items() if hosting_until(owner) > now
        }
    result = [
        dict(
            json.loads(meta),
            id=pid,
            created=created,
            published=bool(pub),
            **creator(owners[uid]),
        )
        for pid, created, pub, uid, meta in rows
        if uid in owners
    ]
    if not user and not mine:
        # A hosting window can close without a write. Expire the list at its first deadline.
        expires = min((hosting_until(u) for u in owners.values()), default=float("inf"))
        with _CACHE_LOCK:
            if ck == (str(DATA), _db_sig()):
                _LIST_CACHE.clear()
                _LIST_CACHE[ck] = (expires, [dict(item) for item in result])
    return result


@app.get("/api/projects")
def projects():
    if request.args.get("mine") == "1":
        user = current_user()
        info = account(user)
        return dict(
            **info,
            designer=info["hasServerGemini"],
            projects=project_list(user, mine=True),
        )
    return {
        **public_traffic(),
        "admin": session.get("is_owner") is True,
        "signedIn": bool(session.get("uid")),
        "projects": project_list(),
    }


@app.get("/api/vaults/<handle>")
def vault(handle):
    traffic = public_traffic()
    ck = (str(DATA), _db_sig(), handle)
    with _CACHE_LOCK:
        cached = _VAULT_CACHE.get(ck)
        if cached is not None and cached["expires"] > time.time():
            _VAULT_CACHE.move_to_end(ck)
            return {
                **traffic,
                "owner": dict(cached["owner"]),
                "projects": [dict(p) for p in cached["projects"]],
            }
    user = users.by_handle(handle)
    payload = {
        "owner": {k: user[k] for k in ("handle", "name", "photo")},
        "projects": project_list(user),
        "expires": hosting_until(user),
    }
    with _CACHE_LOCK:
        _VAULT_CACHE[ck] = payload
        _VAULT_CACHE.move_to_end(ck)
        while len(_VAULT_CACHE) > _VAULT_MAX:
            _VAULT_CACHE.popitem(last=False)
    return {
        **traffic,
        "owner": dict(payload["owner"]),
        "projects": [dict(p) for p in payload["projects"]],
    }


def gemini_key(user=None):
    token = request.headers.get("X-Gemini-Key")
    if token is not None:
        if not re.fullmatch(r"[!-~]{20,200}", token):
            raise ImportProblem(
                "Enter a Gemini API key of 20–200 printable characters without spaces."
            )
        return token
    if user is None and session.get("uid"):
        user = users.get(session["uid"])
    if user and user["plan"] == "pro":
        return designer.key(DATA)
    if request.endpoint != "upload":
        raise ImportProblem("Add your own Gemini API key in Studio for AI edits.")
    return ""


def add_image(pid, meta, raw):
    idx = int(meta.get("images", 0))
    blob = raster(raw)
    with db():
        db().execute("insert into images values(?,?,?)", (pid, idx, blob))
    meta["images"] = idx + 1
    return str(idx)


@app.post("/api/import")
def upload():
    user = current_user()
    uid = user["uid"]
    _rate_limit("import", uid, 12, 300)
    limit = free_project_limit() if user["plan"] == "free" else None
    if limit is not None and project_count(uid) >= limit:
        raise PlanLimit
    token = gemini_key(user)
    link = request.form.get("url", "").strip()
    if link:
        data = [fetch_notebook(link)]
    else:
        data = ((file.filename, file.read()) for file in request.files.getlist("files"))
    meta, files, images, assets = analyze_bundle(data)
    meta["live"] = True
    known = [m["path"] for m in meta.get("bundledModels", [])]
    spec = demo.form_for(files, known_models=known)
    doctor_report = _compute_doctor(files, spec=spec)
    fp = doctor.project_fingerprint(files, meta=meta)
    meta["doctor"] = doctor_report
    meta["engine_mode"] = "auto"
    meta["api_requirements"] = list(doctor_report["api_requirements"])
    meta["api_mode"] = "visitor" if meta["api_requirements"] else "saved"
    meta["revision"] = {
        "number": 1,
        "hash": fp["digest"][:8],
        "updated_at": _now_iso(),
        "can_rollback": False,
        "previous_hash": None,
        "last_verdict": None,
    }
    meta["pinned_runs"] = []
    meta["identity_fp"] = _compact_fp(fp)
    custom_cover = None
    if "cover" in request.files and request.files["cover"].filename:
        raw_cover_upload = request.files["cover"].read(8 * 1024**2 + 1)
        if len(raw_cover_upload) > 8 * 1024**2:
            raise ImportProblem("Use a cover image smaller than 8 MB.")
        if raw_cover_upload:
            custom_cover = raster(raw_cover_upload)
    pid = secrets.token_hex(8)
    store(pid, (meta, files, images), uid, limit, assets=assets)
    changed = False
    if custom_cover is not None:
        idx = int(meta.get("images", 0))
        with db():
            db().execute("insert into images values(?,?,?)", (pid, idx, custom_cover))
        meta["images"] = idx + 1
        meta["cover"] = str(idx)
        changed = True
    wants_design = request.form.get("design", "yes") != "no"
    hosted_free = wants_design and not token and user["plan"] == "free"
    if hosted_free and user.get("emailVerified") is True:
        server_token = designer.key(DATA)
        if server_token:
            plan = free_plan()
            if users.claim_free_ai(uid, plan["freeAiSetups"]):
                token = server_token
    if token and wants_design:
        try:
            page = designer.generate(token, files, meta, spec)
            suggested = page.pop("suggested", {})
            ai_review = page.pop("ai_review", None)
            if isinstance(ai_review, dict):
                meta["ai_review"] = ai_review
            if suggested.get("title"):
                meta["title"] = suggested["title"]
            if suggested.get("summary"):
                meta["summary"] = suggested["summary"]
            if suggested.get("category") in CATEGORIES:
                meta["category"] = suggested["category"]
            meta["design"] = page
            changed = True
            # Auto-generate a realistic sample photo if a CV script was uploaded without one.
            if (
                spec.get("media") == "image"
                and "example" not in spec
                and suggested.get("samplePhotoPrompt")
            ):
                try:
                    raw_sample = designer.generate_image(
                        token, suggested["samplePhotoPrompt"], photo=True
                    )
                    sample_idx = add_image(pid, meta, raw_sample)
                    meta["sampleImage"] = sample_idx
                    spec["example"] = sample_idx
                    if not meta.get("cover"):
                        meta["cover"] = sample_idx
                except ImportProblem:
                    pass
            # If no cover exists yet, capture a live plot output first or generate an AI cover.
            if not meta.get("cover"):
                if (
                    demo.available()
                    and (
                        session.get("is_owner") is True
                        or not live_runs_paused(traffic_state())
                    )
                    and not spec.get("media")
                    and not spec.get("missingModels")
                ):
                    img_map = {str(i): b for i, b in enumerate(images)}
                    t0 = time.monotonic()
                    preview_meta = {}
                    run_items = []
                    try:
                        run_items = demo.run(
                            files,
                            spec,
                            {},
                            img_map,
                            asset_dir=STORAGE / "assets" / pid,
                            meta_out=preview_meta,
                        )
                    except (ImportProblem, demo.RunnerBusy):
                        run_items = []
                    finally:
                        elapsed = time.monotonic() - t0
                        if not preview_meta.get("cached") and not preview_meta.get(
                            "skip_compute"
                        ):
                            users.guard.record_compute(max(elapsed, 0.001))
                    preview_out = []
                    for item in run_items[:6]:
                        if item.get("png"):
                            img_idx = add_image(
                                pid, meta, base64.b64decode(item["png"])
                            )
                            if not meta.get("cover"):
                                meta["cover"] = img_idx
                            preview_out.append({"image": img_idx})
                        elif item.get("text"):
                            preview_out.append({"text": item["text"][:4000]})
                    if preview_out:
                        meta["previewOutputs"] = preview_out
                if not meta.get("cover") and suggested.get("coverPrompt"):
                    try:
                        raw_cover = designer.generate_image(
                            token, suggested["coverPrompt"], photo=False
                        )
                        meta["cover"] = add_image(pid, meta, raw_cover)
                    except ImportProblem:
                        pass
        except ImportProblem as exc:
            meta["designError"] = str(exc)
            changed = True
    if changed:
        with db():
            db().execute(
                "update projects set meta=? where id=?", (json.dumps(meta), pid)
            )
        _invalidate_caches(pid)
    return {"id": pid}, 201


@app.get("/api/projects/<pid>/images/<int:idx>")
def image(pid, idx):
    data_key = str(DATA)
    sig = _db_sig()
    ak = (data_key, sig, pid)
    with _CACHE_LOCK:
        access = _ACCESS_CACHE.get(ak)
        if access is not None:
            _ACCESS_CACHE.move_to_end(ak)
    if access is None:
        meta_row = (
            db()
            .execute("select published,owner_uid from projects where id=?", (pid,))
            .fetchone()
        )
        if not meta_row:
            abort(404)
        access = (bool(meta_row[0]), meta_row[1])
        with _CACHE_LOCK:
            _ACCESS_CACHE[ak] = access
            _ACCESS_CACHE.move_to_end(ak)
            while len(_ACCESS_CACHE) > _ACCESS_MAX:
                _ACCESS_CACHE.popitem(last=False)
    published, owner_uid = access
    if not can_edit(owner_uid) and not publicly_available(owner_uid, published):
        abort(404)
    key = (data_key, pid, idx)
    with _IMG_LOCK:
        cached = _IMG_CACHE.get(key)
        if cached is not None:
            _IMG_CACHE.move_to_end(key)
    if cached is not None:
        etag, blob = cached
    else:
        row = (
            db()
            .execute("select image from images where pid=? and idx=?", (pid, idx))
            .fetchone()
        )
        if not row:
            abort(404)
        blob = row[0]
        etag = hashlib.sha256(blob).hexdigest()[:16]
        with _IMG_LOCK:
            _IMG_CACHE[key] = (etag, blob)
            _IMG_CACHE.move_to_end(key)
            while len(_IMG_CACHE) > _IMG_MAX:
                _IMG_CACHE.popitem(last=False)
    response = Response(blob, mimetype="image/webp")
    if published:
        response.set_etag(etag)
        response.headers["Cache-Control"] = "private, no-cache"
        response.make_conditional(request)
    return response


def _build_project_detail(pid, record_view=False, include_traffic=True):
    uid, created, pub, meta, files, spec = load_project_with_spec(pid)
    model_status = models.status_for(STORAGE, pid, meta.get("models", []))
    meta.pop("designDraft", None)
    meta.pop("identity_fp", None)
    editable = can_edit(uid)
    if not editable:
        meta.pop("designError", None)
        meta.pop("models", None)
    owner = users.get(uid)
    if not owner:
        abort(404)
    if record_view and not editable:
        _record_stat("views", pid)
    payload = dict(
        meta,
        id=pid,
        created=created,
        published=bool(pub),
        files=files,
        demo=spec,
        modelStatus=model_status,
        available=demo.available(),
        canEdit=editable,
        **creator(owner),
    )
    if include_traffic:
        payload.update(public_traffic())
    return payload


@app.route("/api/projects/<pid>", methods=["GET", "PATCH", "DELETE"])
def detail(pid):
    if request.method in ("GET", "HEAD"):
        return _build_project_detail(
            pid, record_view=(request.method == "GET"), include_traffic=True
        )
    uid, created, pub, meta, files = load_project(pid, edit=True)
    if request.method == "DELETE":
        with db():
            db().execute("delete from project_rollbacks where pid=?", (pid,))
            db().execute("delete from projects where id=?", (pid,))
        with _STATS_LOCK:
            _PENDING_VIEWS.pop((str(DATA), pid), None)
            _PENDING_RUNS.pop((str(DATA), pid), None)
        demo.clear_caches()
        _invalidate_caches(pid, evict_images=True)
        models.clear_project_storage(STORAGE, pid)
        shutil.rmtree(STORAGE / "rollbacks" / pid, ignore_errors=True)
        return {"ok": True}
    if request.method == "PATCH":
        changes = request.json
        if not isinstance(changes, dict):
            abort(400)
        for name, limit in [("title", 100), ("summary", 600)]:
            value = changes.get(name, meta[name])
            if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
                raise ImportProblem(f"Enter a {name} of 1–{limit} characters.")
            meta[name] = value.strip()
        for key in ("tags", "category", "cover"):
            if key in changes:
                meta[key] = changes[key]
        recompute_doctor = False
        if "models" in changes:
            old_map = {m["path"]: m["url"] for m in meta.get("models", [])}
            validated = models.validate_models_config(changes["models"])
            new_map = {m["path"]: m["url"] for m in validated}
            for old_path, old_url in old_map.items():
                if new_map.get(old_path) != old_url:
                    cached = models.cached_file(STORAGE, pid, old_path)
                    if cached.is_file():
                        cached.unlink(missing_ok=True)
                        models.bump_storage_generation()
            meta["models"] = validated
            recompute_doctor = True
        if "live" in changes:
            if type(changes["live"]) is not bool:
                abort(400)
            meta["live"] = changes["live"]
        if "engine_mode" in changes:
            if changes["engine_mode"] not in ("auto", "browser", "server"):
                raise ImportProblem("Choose auto, browser, or server for engine_mode.")
            meta["engine_mode"] = changes["engine_mode"]
        if "api_mode" in changes:
            if changes["api_mode"] not in ("visitor", "saved"):
                raise ImportProblem("Choose visitor or saved for api_mode.")
            meta["api_mode"] = changes["api_mode"]
        if "api_requirements" in changes:
            meta["api_requirements"] = _sanitize_api_requirements(
                changes["api_requirements"]
            )
        if "entry" in changes:
            if not any(
                changes["entry"] == f["path"]
                and f["path"].lower().endswith((".py", ".ipynb"))
                for f in files
            ):
                abort(400)
            meta["entry"] = changes["entry"]
            recompute_doctor = True
        if changes.get("useDesign") is False:
            meta.pop("design", None)
        elif changes.get("useDesign") is True and "designDraft" in meta:
            meta["design"] = meta["designDraft"]
        known_models = [m["path"] for m in meta.get("bundledModels", [])] + [
            m["path"] for m in meta.get("models", [])
        ]
        spec_after = demo.form_for(
            files,
            meta.get("entry"),
            meta.get("sampleImage"),
            known_models=known_models,
        )
        if "design" in meta and meta["design"]["entry"] != spec_after["entry"]:
            meta.pop("design")
        if recompute_doctor:
            meta["doctor"] = _compute_doctor(files, spec=spec_after)
        meta.pop("designDraft", None)
        meta.pop("designError", None)
        tags = meta["tags"]
        pub = changes.get("published", bool(pub))
        if (
            type(pub) is not bool
            or meta["category"] not in CATEGORIES
            or meta["cover"] not in [""] + list(map(str, range(meta["images"])))
            or not isinstance(tags, list)
            or len(tags) > 10
            or any(not isinstance(t, str) or len(t) > 50 for t in tags)
        ):
            raise ImportProblem("Check your category, cover and up to 10 tags.")
        with db():
            db().execute(
                "update projects set meta=?,published=? where id=?",
                (json.dumps(meta), pub, pid),
            )
        _invalidate_caches(pid)
    return _build_project_detail(pid, record_view=False, include_traffic=False)


@app.post("/api/projects/<pid>/design")
def regenerate(pid):
    _rate_limit("ai", session["uid"], 15, 300)
    _, _, _, meta, files = load_project(pid, edit=True)
    if not isinstance(request.json, dict):
        abort(400)
    spec = demo.form_for(
        files,
        request.json.get("entry"),
        meta.get("sampleImage"),
        known_models=_known_models(meta),
    )
    page = designer.generate(
        gemini_key(), files, meta, spec, str(request.json.get("hint", ""))
    )
    page.pop("suggested", None)
    ai_review = page.pop("ai_review", None)
    with db():
        if isinstance(ai_review, dict):
            db().execute(
                "update projects set meta=json_set(meta,'$.designDraft',json(?),'$.ai_review',json(?)) where id=?",
                (json.dumps(page), json.dumps(ai_review), pid),
            )
        else:
            db().execute(
                "update projects set meta=json_set(meta,'$.designDraft',json(?)) where id=?",
                (json.dumps(page), pid),
            )
    _invalidate_caches(pid)
    return page


@app.post("/api/projects/<pid>/ai-review")
def ai_review_project(pid):
    _rate_limit("ai", session["uid"], 15, 300)
    _, _, _, meta, files = load_project(pid, edit=True)
    user = current_user()
    is_owner = session.get("is_owner") is True
    byok_header = request.headers.get("X-Gemini-Key")
    using_byok = byok_header is not None

    if using_byok:
        token = gemini_key(user)
    elif is_owner:
        token = designer.key(DATA)
        if not token:
            raise ImportProblem("Add a Gemini API key in Studio to run AI Judge review.")
    elif user["plan"] == "pro":
        token = designer.key(DATA)
        if not token:
            raise ImportProblem("Add a Gemini API key in Studio to run AI Judge review.")
    else:
        # Free creator using hosted AI review: enforce verified email, 1 free review per project, and global Free AI guard.
        if user.get("emailVerified") is not True:
            return {
                "error": "Verify your email address to use the free AI Judge review, or pass your own Gemini API key.",
                "code": "EMAIL_UNVERIFIED",
            }, 403
        if meta.get("ai_review_used") is True:
            return {
                "error": "This project has already used its free AI Judge review. Add your own Gemini API key to run unlimited reviews.",
                "code": "AI_REVIEW_LIMIT",
            }, 402
        state = traffic_state()
        if (
            state["pauseFreeAi"]
            or state["globalFreeAiSetupsUsed"] >= state["globalFreeAiSetupsCap"]
        ):
            return {
                "error": "Hosted Free AI is temporarily paused due to high load. Try again later or add your own Gemini API key.",
                "code": "HIGH_LOAD",
            }, 503
        token = designer.key(DATA)
        if not token:
            raise ImportProblem(
                "Add your own Gemini API key in Studio to run an AI Judge review."
            )
        # Atomically claim this project's 1 free review slot before reserving global quota.
        with db():
            db().execute("begin immediate")
            cur = db().execute(
                "update projects set meta=json_set(meta,'$.ai_review_used',json('true')) "
                "where id=? and coalesce(json_extract(meta,'$.ai_review_used'),0)=0",
                (pid,),
            )
            claimed_project = cur.rowcount == 1
        if not claimed_project:
            return {
                "error": "This project has already used its free AI Judge review. Add your own Gemini API key to run unlimited reviews.",
                "code": "AI_REVIEW_LIMIT",
            }, 402
        # Reserve against the global Free AI guard via auth.py.
        reserved_global = False
        try:
            reserved_global = bool(
                users._update(
                    user["uid"],
                    lambda _u, tx: True if users.guard.reserve(tx) else None,
                )
            )
        except auth.GUARD_STORAGE_ERRORS:
            reserved_global = False
        if not reserved_global:
            with db():
                db().execute(
                    "update projects set meta=json_set(meta,'$.ai_review_used',json('false')) where id=?",
                    (pid,),
                )
            _invalidate_caches(pid)
            return {
                "error": "Hosted Free AI is temporarily paused due to high load. Try again later or add your own Gemini API key.",
                "code": "HIGH_LOAD",
            }, 503
        users.guard.invalidate()
        meta["ai_review_used"] = True

    spec = demo.form_for(
        files,
        meta.get("entry"),
        meta.get("sampleImage"),
        known_models=_known_models(meta),
    )
    doctor_report = meta.get("doctor") or _compute_doctor(files, spec=spec)
    review = designer.review_project_with_ai(files, doctor_report, token)
    meta["ai_review"] = review
    if not using_byok:
        meta["ai_review_used"] = True
    ai_review_used = bool(meta.get("ai_review_used", False))
    with db():
        db().execute(
            "update projects set meta=json_set(meta,'$.ai_review',json(?),'$.ai_review_used',json(?)) where id=?",
            (json.dumps(review), "true" if ai_review_used else "false", pid),
        )
    _invalidate_caches(pid)
    return {"ok": True, "ai_review": review, "ai_review_used": ai_review_used}


@app.get("/api/projects/<pid>/bundle")
def project_bundle(pid):
    # Authorization & hosting-expiry check ALWAYS runs before any cache hit.
    _, _, _, meta, files, spec = load_project_with_spec(pid)
    data_key = str(DATA)
    sig = _db_sig()
    ck = (data_key, sig, pid)
    with _CACHE_LOCK:
        hit = _BUNDLE_CACHE.get(ck)
        if hit is not None:
            _BUNDLE_CACHE.move_to_end(ck)
            return hit
    entry_file = next(
        (f for f in files if f["path"] == spec["entry"]),
        files[0] if files else {"path": "demo.py", "text": ""},
    )
    blocks = demo.sources(entry_file)
    doctor_report = meta.get("doctor") or _compute_doctor(files, spec=spec)

    needed_img_idxs = {f["image"] for f in files if "image" in f}
    img_blobs = {}
    if needed_img_idxs:
        placeholders = ",".join("?" for _ in needed_img_idxs)
        img_blobs = {
            str(i): blob
            for i, blob in db().execute(
                f"select idx,image from images where pid=? and idx in ({placeholders})",
                (pid, *[int(x) for x in needed_img_idxs]),
            )
        }

    bundle_files = []
    seen_paths: set[str] = set()
    binary_budget = 0
    for f in files:
        path = f["path"]
        seen_paths.add(path)
        if "text" in f:
            bundle_files.append({"path": path, "content": f["text"], "binary": False})
        elif "cells" in f:
            nb_obj = {
                "cells": [
                    {"cell_type": c.get("kind", "code"), "source": c.get("source", "")}
                    for c in f["cells"]
                    if isinstance(c, dict)
                ]
            }
            bundle_files.append(
                {"path": path, "content": json.dumps(nb_obj), "binary": False}
            )
        elif "image" in f:
            raw = img_blobs.get(str(f["image"]))
            if (
                raw
                and len(raw) <= MAX_BUNDLE_BINARY_BYTES
                and binary_budget + len(raw) <= MAX_BUNDLE_TOTAL_BINARY_BYTES
            ):
                binary_budget += len(raw)
                bundle_files.append(
                    {
                        "path": path,
                        "content": base64.b64encode(raw).decode("ascii"),
                        "binary": True,
                    }
                )

    assets_dir = STORAGE / "assets" / pid
    if assets_dir.is_dir():
        for p in sorted(assets_dir.rglob("*")):
            if p.is_symlink() or not p.is_file() or p.name.startswith(".dl-"):
                continue
            rel = p.relative_to(assets_dir).as_posix()
            if rel in seen_paths:
                continue
            size = p.stat().st_size
            if (
                size > MAX_BUNDLE_BINARY_BYTES
                or binary_budget + size > MAX_BUNDLE_TOTAL_BINARY_BYTES
            ):
                continue
            raw = p.read_bytes()
            binary_budget += len(raw)
            seen_paths.add(rel)
            bundle_files.append(
                {
                    "path": rel,
                    "content": base64.b64encode(raw).decode("ascii"),
                    "binary": True,
                }
            )

    rev = meta.get("revision") or {}
    result = {
        "blocks": blocks,
        "files": bundle_files,
        "packages": list(doctor_report.get("engine", {}).get("pyodide_packages", [])),
        "revision": rev.get("hash", ""),
        "revision_number": rev.get("number", 1),
        "api_requirements": list(meta.get("api_requirements", [])),
        "api_mode": meta.get("api_mode", "saved"),
        "controls": spec,
        "notebook": "cells" in entry_file,
    }
    with _CACHE_LOCK:
        if sig == _db_sig():
            _BUNDLE_CACHE[ck] = result
            _BUNDLE_CACHE.move_to_end(ck)
            while len(_BUNDLE_CACHE) > _BUNDLE_MAX:
                _BUNDLE_CACHE.popitem(last=False)
    return result


def _validate_revision_path(raw_path: str) -> str:
    if not isinstance(raw_path, str):
        raise ImportProblem("Enter a valid relative file path.")
    cleaned = raw_path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    p = PurePosixPath(cleaned)
    if (
        not cleaned
        or len(cleaned) > 300
        or p.is_absolute()
        or ".." in p.parts
        or not p.name
        or any(ord(c) < 32 for c in cleaned)
        or any(
            part.startswith(".")
            or part in IMPORTER_SKIP
            or IMPORTER_PRIVATE.search(part)
            for part in p.parts
        )
    ):
        raise ImportProblem("Invalid file path in project revision.")
    if p.suffix.lower() not in IMPORTER_TEXT:
        raise ImportProblem(
            "Single-file edits only support text and code files (.py, .ipynb, .md, .txt, .json, .csv, .yml, .toml)."
        )
    return str(p)


def _dir_total_bytes(folder: Path) -> int:
    if not folder.is_dir():
        return 0
    total = 0
    for p in folder.rglob("*"):
        if p.is_file() and not p.is_symlink():
            total += p.stat().st_size
    return total


@app.post("/api/projects/<pid>/revisions")
def create_revision(pid):
    _rate_limit("revisions", session["uid"], 20, 300)
    _, _, _, meta, files = load_project(pid, edit=True)
    new_images = None
    new_assets = None
    bundle_meta = None
    confirm_warn = False

    if request.is_json:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or payload.get("mode") != "file":
            abort(400)
        rel_path = _validate_revision_path(payload.get("path", ""))
        content = payload.get("content")
        if not isinstance(content, str):
            raise ImportProblem("File content must be text.")
        max_one = (16 if rel_path.lower().endswith(".ipynb") else 2) * 1024 * 1024
        if len(content.encode("utf-8", "replace")) > max_one:
            raise ImportProblem("File exceeds the single-file size limit.")
        if _IMPORT_CREDENTIAL_RE.search(content):
            raise ImportProblem(
                "Possible credential detected. Remove sensitive values from source before saving."
            )
        confirm_warn = bool(payload.get("confirm_warn", False))
        new_files = copy.deepcopy(files)
        if rel_path.lower().endswith(".ipynb"):
            skipped_local = {}
            extra_imgs = []

            def add_nb_img(raw):
                idx = int(meta.get("images", 0)) + len(extra_imgs)
                if idx >= 100:
                    raise ImportProblem("Include up to 100 images, counting notebook outputs.")
                extra_imgs.append(raster(raw))
                return str(idx)

            try:
                cells = parse_notebook(content, add_nb_img, skipped_local)
            except (ValueError, KeyError, TypeError) as exc:
                if isinstance(exc, ImportProblem):
                    raise
                raise ImportProblem("Unreadable Jupyter notebook JSON.") from None
            updated_entry = {"path": rel_path, "cells": cells}
            for cell in updated_entry["cells"]:
                if cell.get("kind") == "code":
                    _, _, _, steps = inspect_code(cell.get("source", ""))
                    if steps:
                        cell["steps"] = steps
            if extra_imgs:
                new_images = []
                old_imgs = db().execute(
                    "select idx,image from images where pid=? order by idx", (pid,)
                ).fetchall()
                new_images = [b for _, b in old_imgs] + extra_imgs
        else:
            updated_entry = {"path": rel_path, "text": content}
            if rel_path.lower().endswith(".py"):
                _, _, symbols, steps = inspect_code(content)
                updated_entry["symbols"] = symbols
                if steps:
                    updated_entry["steps"] = steps
        replaced = False
        for i, existing in enumerate(new_files):
            if existing["path"] == rel_path:
                new_files[i] = updated_entry
                replaced = True
                break
        if not replaced:
            if len(new_files) >= 250:
                raise ImportProblem("Limit the project to 250 supported files.")
            new_files.append(updated_entry)
        if not any(f["path"].lower().endswith((".py", ".ipynb")) for f in new_files):
            raise ImportProblem("Keep at least one .py or .ipynb file in the project.")
    elif "files" in request.files:
        confirm_warn = request.form.get("confirm_warn", "").lower() in (
            "1",
            "true",
            "yes",
        )
        entries = [
            (f.filename, f.read()) for f in request.files.getlist("files")
        ]
        bundle_meta, new_files, new_images, new_assets = analyze_bundle(entries)
    else:
        abort(400)

    new_meta_preview = copy.deepcopy(meta)
    new_meta_preview["count"] = len(new_files)
    if bundle_meta is not None:
        new_meta_preview["images"] = bundle_meta["images"]
        new_meta_preview["skipped"] = bundle_meta["skipped"]
        new_meta_preview["bundledModels"] = bundle_meta["bundledModels"]
        new_meta_preview["format"] = bundle_meta["format"]
        if bundle_meta["images"] > 0:
            new_meta_preview["cover"] = bundle_meta["cover"]
        else:
            new_meta_preview["cover"] = ""
    elif new_images is not None:
        new_meta_preview["images"] = len(new_images)

    identity = doctor.check_revision_identity(
        files, new_files, old_meta=meta, new_meta=new_meta_preview
    )
    new_known = _known_models(new_meta_preview)
    candidate_entry = (
        meta.get("entry")
        if any(f["path"] == meta.get("entry") for f in new_files)
        else None
    )
    new_spec = demo.form_for(
        new_files,
        candidate_entry,
        new_meta_preview.get("sampleImage") if bundle_meta is None else None,
        known_models=new_known,
    )
    new_doctor = _compute_doctor(new_files, spec=new_spec)

    if identity["verdict"] == "block" and session.get("is_owner") is not True:
        return {
            "error": identity["message"],
            "code": "PROJECT_SWAP_BLOCKED",
            "identity": identity,
        }, 409

    if identity["verdict"] == "warn" and not confirm_warn:
        return {
            "needs_confirmation": True,
            "identity": identity,
            "doctor": new_doctor,
        }, 200

    # Prepare bounded 1-slot rollback snapshot (enforcing storage size limit).
    snapshot_meta_keys = (
        "title",
        "summary",
        "category",
        "tags",
        "cover",
        "entry",
        "count",
        "images",
        "skipped",
        "bundledModels",
        "format",
        "sampleImage",
        "design",
        "doctor",
        "api_requirements",
        "api_mode",
        "engine_mode",
        "revision",
        "identity_fp",
    )
    snapshot_obj = {
        "files": files,
        "meta_subset": {k: copy.deepcopy(meta[k]) for k in snapshot_meta_keys if k in meta},
        "has_images": new_images is not None,
        "has_assets": new_assets is not None,
    }
    if new_images is not None:
        old_img_rows = db().execute(
            "select idx,image from images where pid=? order by idx", (pid,)
        ).fetchall()
        snapshot_obj["images_b64"] = [
            [idx, base64.b64encode(blob).decode("ascii")] for idx, blob in old_img_rows
        ]
    snapshot_json = json.dumps(snapshot_obj)
    snapshot_bytes = len(snapshot_json.encode("utf-8"))
    if snapshot_bytes > MAX_ROLLBACK_BYTES:
        raise ImportProblem("Revision snapshot exceeds storage quota.")

    assets_base = (STORAGE / "assets" / pid).resolve()
    rollback_assets_dir = (STORAGE / "rollbacks" / pid).resolve()
    if new_assets is not None:
        old_assets_bytes = _dir_total_bytes(assets_base)
        new_assets_bytes = sum(len(b) for b in new_assets.values())
        if old_assets_bytes + new_assets_bytes > LIMIT:
            raise ImportProblem(
                "Revision plus rollback snapshot exceeds the 50 MB project storage limit."
            )
        validated_new_assets = []
        for rel, raw in new_assets.items():
            target = (assets_base / models.clean_relpath(rel)).resolve()
            if assets_base != target and assets_base not in target.parents:
                raise ImportProblem("Invalid bundled asset path.")
            validated_new_assets.append((target, raw))
        # Stage rollback copy of old assets and replace active assets directory.
        shutil.rmtree(rollback_assets_dir, ignore_errors=True)
        if assets_base.is_dir():
            shutil.copytree(assets_base, rollback_assets_dir)
            shutil.rmtree(assets_base, ignore_errors=True)
        if validated_new_assets:
            assets_base.mkdir(parents=True, exist_ok=True)
            for target, raw in validated_new_assets:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
        models.bump_storage_generation()

    prev_rev = meta.get("revision") or {}
    prev_hash = prev_rev.get("hash") or doctor.project_fingerprint(files, meta=meta)["digest"][:8]
    prev_num = int(prev_rev.get("number", 1))
    new_fp = doctor.project_fingerprint(new_files, meta=new_meta_preview)

    new_meta_preview["entry"] = new_spec["entry"]
    if (
        "design" in new_meta_preview
        and new_meta_preview["design"].get("entry") != new_spec["entry"]
    ):
        new_meta_preview.pop("design", None)
    if bundle_meta is not None:
        new_meta_preview.pop("sampleImage", None)
    new_meta_preview["doctor"] = new_doctor
    new_meta_preview["api_requirements"] = list(new_doctor["api_requirements"])
    if new_meta_preview["api_requirements"] and new_meta_preview.get("api_mode") not in (
        "visitor",
        "saved",
    ):
        new_meta_preview["api_mode"] = "visitor"
    new_meta_preview["revision"] = {
        "number": prev_num + 1,
        "hash": new_fp["digest"][:8],
        "updated_at": _now_iso(),
        "can_rollback": True,
        "previous_hash": prev_hash,
        "last_verdict": identity["verdict"],
    }
    new_meta_preview["identity_fp"] = _compact_fp(new_fp)

    with db():
        db().execute("begin immediate")
        db().execute(
            "insert into project_rollbacks(pid,snapshot,size_bytes) values(?,?,?) "
            "on conflict(pid) do update set snapshot=excluded.snapshot, size_bytes=excluded.size_bytes",
            (pid, snapshot_json, snapshot_bytes),
        )
        db().execute(
            "update projects set meta=?, files=? where id=?",
            (json.dumps(new_meta_preview), json.dumps(new_files), pid),
        )
        if new_images is not None:
            db().execute("delete from images where pid=?", (pid,))
            db().executemany(
                "insert into images values(?,?,?)",
                [(pid, i, blob) for i, blob in enumerate(new_images)],
            )
    demo.clear_caches()
    _invalidate_caches(pid, evict_images=(new_images is not None))
    return {
        "ok": True,
        "project": _build_project_detail(pid, record_view=False, include_traffic=False),
        "identity": identity,
        "doctor": new_doctor,
    }


@app.post("/api/projects/<pid>/revisions/rollback")
def rollback_revision(pid):
    _rate_limit("revisions", session["uid"], 20, 300)
    _, _, _, meta, _ = load_project(pid, edit=True)
    row = (
        db()
        .execute("select snapshot from project_rollbacks where pid=?", (pid,))
        .fetchone()
    )
    if not row or not (meta.get("revision") or {}).get("can_rollback"):
        raise ImportProblem("No previous revision snapshot is available to roll back.")
    snapshot = json.loads(row[0])
    restored_files = snapshot["files"]
    meta_subset = snapshot.get("meta_subset", {})

    restored_meta = copy.deepcopy(meta)
    for key in (
        "entry",
        "sampleImage",
        "design",
        "skipped",
        "bundledModels",
        "format",
    ):
        restored_meta.pop(key, None)
    restored_meta.update(meta_subset)

    if snapshot.get("has_assets"):
        assets_base = (STORAGE / "assets" / pid).resolve()
        rollback_assets_dir = (STORAGE / "rollbacks" / pid).resolve()
        shutil.rmtree(assets_base, ignore_errors=True)
        if rollback_assets_dir.is_dir():
            shutil.move(str(rollback_assets_dir), str(assets_base))
        models.bump_storage_generation()

    restored_spec = demo.form_for(
        restored_files,
        restored_meta.get("entry"),
        restored_meta.get("sampleImage"),
        known_models=_known_models(restored_meta),
    )
    restored_doctor = _compute_doctor(restored_files, spec=restored_spec)
    restored_fp = doctor.project_fingerprint(restored_files, meta=restored_meta)
    prev_rev = restored_meta.get("revision") or {}
    restored_meta["doctor"] = restored_doctor
    restored_meta["identity_fp"] = _compact_fp(restored_fp)
    restored_meta["revision"] = {
        "number": int(prev_rev.get("number", 1)),
        "hash": restored_fp["digest"][:8],
        "updated_at": _now_iso(),
        "can_rollback": False,
        "previous_hash": None,
        "last_verdict": "rollback",
    }

    with db():
        db().execute("begin immediate")
        db().execute(
            "update projects set meta=?, files=? where id=?",
            (json.dumps(restored_meta), json.dumps(restored_files), pid),
        )
        if snapshot.get("has_images") and isinstance(snapshot.get("images_b64"), list):
            db().execute("delete from images where pid=?", (pid,))
            db().executemany(
                "insert into images values(?,?,?)",
                [
                    (pid, int(idx), base64.b64decode(b64))
                    for idx, b64 in snapshot["images_b64"]
                ],
            )
        db().execute("delete from project_rollbacks where pid=?", (pid,))

    demo.clear_caches()
    _invalidate_caches(pid, evict_images=bool(snapshot.get("has_images")))
    return {
        "ok": True,
        "project": _build_project_detail(pid, record_view=False, include_traffic=False),
    }


@app.post("/api/projects/<pid>/pins")
def add_pin(pid):
    _rate_limit("pins", session["uid"], 20, 300)
    _, _, _, meta, _ = load_project(pid, edit=True)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        abort(400)
    label = payload.get("label")
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 100:
        raise ImportProblem("Enter a pin label of 1–100 characters.")
    label = label.strip()
    values = payload.get("values")
    if not isinstance(values, dict):
        raise ImportProblem("Pin values must be an object.")
    outputs = payload.get("outputs")
    if not isinstance(outputs, list) or not 1 <= len(outputs) <= 16:
        raise ImportProblem("Include 1–16 outputs to pin a result.")
    for item in outputs:
        if not isinstance(item, dict):
            raise ImportProblem("Each pinned output must be an object.")
    raw_receipt = payload.get("receipt")
    if raw_receipt is not None and not isinstance(raw_receipt, dict):
        raise ImportProblem("Receipt must be an object.")

    pins = list(meta.get("pinned_runs", []))
    if len(pins) >= MAX_PIN_COUNT:
        raise ImportProblem(
            f"You can pin up to {MAX_PIN_COUNT} golden results per project. Remove one first."
        )

    clean_values = _strip_secrets(values)
    clean_outputs = _strip_secrets(outputs)
    clean_receipt_src = _strip_secrets(raw_receipt or {})
    clean_receipt = {
        k: clean_receipt_src[k]
        for k in ("engine", "runtime", "packages", "elapsed_ms", "revision", "cached")
        if k in clean_receipt_src
    }
    clean_receipt["provenance"] = "recorded"

    pin = {
        "id": secrets.token_hex(6),
        "label": label,
        "values": clean_values,
        "outputs": clean_outputs,
        "receipt": clean_receipt,
        "created_at": _now_iso(),
    }
    if len(json.dumps(pin).encode("utf-8")) > MAX_PIN_BYTES:
        raise ImportProblem("Pinned result exceeds the 256 KB limit.")

    pins.append(pin)
    meta["pinned_runs"] = pins
    with db():
        db().execute(
            "update projects set meta=json_set(meta,'$.pinned_runs',json(?)) where id=?",
            (json.dumps(pins), pid),
        )
    _invalidate_caches(pid)
    return {"ok": True, "pin": pin, "pinned_runs": pins}


@app.delete("/api/projects/<pid>/pins/<pin_id>")
def delete_pin(pid, pin_id):
    _rate_limit("pins", session["uid"], 30, 300)
    _, _, _, meta, _ = load_project(pid, edit=True)
    pins = list(meta.get("pinned_runs", []))
    remaining = [p for p in pins if isinstance(p, dict) and p.get("id") != pin_id]
    if len(remaining) == len(pins):
        abort(404)
    meta["pinned_runs"] = remaining
    with db():
        db().execute(
            "update projects set meta=json_set(meta,'$.pinned_runs',json(?)) where id=?",
            (json.dumps(remaining), pid),
        )
    _invalidate_caches(pid)
    return {"ok": True, "pinned_runs": remaining}


@app.get("/badge/<pid>.svg")
@app.get("/api/projects/<pid>/badge.svg")
def project_badge(pid):
    data_key = str(DATA)
    sig = _db_sig()
    ck = (data_key, sig, pid)
    now = time.time()
    with _CACHE_LOCK:
        cached = _BADGE_CACHE.get(ck)
        if cached is not None:
            expires_ts, svg_bytes = cached
            if expires_ts > now:
                _BADGE_CACHE.move_to_end(ck)
                resp = Response(svg_bytes, mimetype="image/svg+xml")
                resp.headers["Cache-Control"] = "public, max-age=300"
                return resp
            _BADGE_CACHE.pop(ck, None)
    is_pub, expires_ts = _is_project_public_with_expiry(pid)
    if not is_pub:
        abort(404)
    svg_bytes = _render_badge_svg()
    with _CACHE_LOCK:
        if sig == _db_sig():
            _BADGE_CACHE[ck] = (expires_ts, svg_bytes)
            _BADGE_CACHE.move_to_end(ck)
            while len(_BADGE_CACHE) > _BADGE_MAX:
                _BADGE_CACHE.popitem(last=False)
    resp = Response(svg_bytes, mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "public, max-age=300"
    return resp


@app.get("/cover/<pid>.png")
def project_cover_png(pid):
    data_key = str(DATA)
    sig = _db_sig()
    ck = (data_key, sig, pid)
    now = time.time()
    with _CACHE_LOCK:
        cached = _COVER_PNG_CACHE.get(ck)
        if cached is not None:
            expires_ts, png_bytes = cached
            if expires_ts > now:
                _COVER_PNG_CACHE.move_to_end(ck)
                resp = Response(png_bytes, mimetype="image/png")
                resp.headers["Cache-Control"] = "public, max-age=300"
                return resp
            _COVER_PNG_CACHE.pop(ck, None)
    is_pub, expires_ts = _is_project_public_with_expiry(pid)
    if not is_pub:
        abort(404)
    row = (
        db()
        .execute("select json_extract(meta,'$.cover') from projects where id=?", (pid,))
        .fetchone()
    )
    png_bytes = None
    cover_idx = row[0] if row else None
    if isinstance(cover_idx, str) and cover_idx.isdigit():
        img_row = (
            db()
            .execute(
                "select image from images where pid=? and idx=?", (pid, int(cover_idx))
            )
            .fetchone()
        )
        if img_row and img_row[0]:
            try:
                with Image.open(io.BytesIO(img_row[0])) as im:
                    buf = io.BytesIO()
                    im.convert("RGB").save(buf, format="PNG", optimize=True)
                    png_bytes = buf.getvalue()
            except OSError:
                png_bytes = None
    if png_bytes is None:
        png_bytes = _fallback_cover_png()
    with _CACHE_LOCK:
        if sig == _db_sig():
            _COVER_PNG_CACHE[ck] = (expires_ts, png_bytes)
            _COVER_PNG_CACHE.move_to_end(ck)
            while len(_COVER_PNG_CACHE) > _COVER_PNG_MAX:
                _COVER_PNG_CACHE.popitem(last=False)
    resp = Response(png_bytes, mimetype="image/png")
    resp.headers["Cache-Control"] = "public, max-age=300"
    return resp


@app.post("/api/projects/<pid>/cover")
def generate_cover(pid):
    _rate_limit("ai", session["uid"], 15, 300)
    _, _, _, meta, _ = load_project(pid, edit=True)
    prompt = ""
    if isinstance(request.json, dict):
        prompt = str(request.json.get("prompt", "")).strip()[:360]
    if not prompt:
        prompt = f"{meta.get('title', 'Machine learning project')} — {meta.get('summary', '')}"
    raw = designer.generate_image(gemini_key(), prompt, photo=False)
    idx = add_image(pid, meta, raw)
    meta["cover"] = idx
    with db():
        db().execute("update projects set meta=? where id=?", (json.dumps(meta), pid))
    _invalidate_caches(pid)
    return {"cover": idx, "images": meta["images"]}


@app.post("/api/projects/<pid>/cover/upload")
def upload_cover(pid):
    _rate_limit("cover_upload", session["uid"], 20, 300)
    _, _, _, meta, _ = load_project(pid, edit=True)
    file = request.files.get("cover")
    if not file or not file.filename:
        raise ImportProblem("Choose a PNG, JPG, or WebP cover image.")
    raw = file.read(8 * 1024**2 + 1)
    if not raw or len(raw) > 8 * 1024**2:
        raise ImportProblem("Use a cover image smaller than 8 MB.")
    idx = add_image(pid, meta, raw)
    meta["cover"] = idx
    with db():
        db().execute("update projects set meta=? where id=?", (json.dumps(meta), pid))
    _invalidate_caches(pid)
    return {"cover": idx, "images": meta["images"]}


@app.post("/api/projects/<pid>/models/download")
def download_models(pid):
    _rate_limit("download", _client_ip(), 10, 300)
    uid, _, _, meta, _ = load_project(pid)
    if not can_edit(uid) and not meta.get("live", False):
        abort(403)
    configs = meta.get("models", [])
    if not configs:
        return {"models": []}
    return {"models": models.ensure_models(STORAGE, pid, configs)}


@app.post("/api/projects/<pid>/run")
def run_demo(pid):
    _rate_limit("run", _client_ip(), 45, 60)
    uid, _, _, meta, files, cached_spec = load_project_with_spec(pid)
    editable = can_edit(uid)
    if not editable and not meta.get("live", False):
        abort(403)
    linked = meta.get("models", [])
    if linked and not models.all_cached(STORAGE, pid, linked):
        return {
            "error": "Download the required model weights before running this demo."
        }, 409
    if linked:
        models.touch_cached(STORAGE, pid, linked)
    if request.content_length and request.content_length > 9 * 1024**2:
        raise ImportProblem("Use an image smaller than 8 MB.")
    override_entry = request.form.get("entry") if editable else None
    if override_entry and override_entry != meta.get("entry"):
        spec = demo.form_for(
            files,
            override_entry,
            meta.get("sampleImage"),
            known_models=_known_models(meta),
        )
    else:
        spec = cached_spec
    try:
        values = json.loads(request.form.get("values", "{}"))
    except (ValueError, RecursionError):
        abort(400)
    visitor_env = _parse_visitor_api_keys(meta)
    photo = None
    if spec.get("media") and "photo" in request.files:
        raw = request.files["photo"].read(8 * 1024**2 + 1)
        if len(raw) > 8 * 1024**2:
            raise ImportProblem("Use an image smaller than 8 MB.")
        photo = raster(raw)
    needed_idxs = {f["image"] for f in files if "image" in f}
    if spec.get("example") is not None:
        needed_idxs.add(str(spec["example"]))
    images = {}
    if needed_idxs:
        placeholders = ",".join("?" for _ in needed_idxs)
        images = {
            str(i): img_blob
            for i, img_blob in db().execute(
                f"select idx,image from images where pid=? and idx in ({placeholders})",
                (pid, *[int(x) for x in needed_idxs]),
            )
        }
    t0 = time.monotonic()
    meta_out = {}
    try:
        items = demo.run(
            files,
            spec,
            values,
            images,
            photo,
            asset_dir=STORAGE / "assets" / pid,
            model_dir=models.project_model_dir(STORAGE, pid),
            extra_env=visitor_env or None,
            meta_out=meta_out,
        )
    finally:
        elapsed = time.monotonic() - t0
        if not meta_out.get("cached") and not meta_out.get("skip_compute"):
            users.guard.record_compute(max(elapsed, 0.001))
    _record_stat("runs", pid)
    cached = bool(meta_out.get("cached", False))
    rev = meta.get("revision") or {}
    receipt = {
        "provenance": "cached_server" if cached else "live_server",
        "engine": "Vault Sandbox",
        "runtime": "Python 3.13 · CPU",
        "elapsed_ms": int(round(elapsed * 1000)),
        "revision": rev.get("hash", ""),
        "cached": cached,
    }
    return {"items": items, "receipt": receipt}


@app.get("/api/projects/<pid>/form")
def preview_form(pid):
    _, _, _, meta, files = load_project(pid, edit=True)
    return demo.form_for(
        files,
        request.args.get("entry"),
        meta.get("sampleImage"),
        known_models=_known_models(meta),
    )


@app.get("/")
@app.get("/<path:path>")
def site(path=""):
    base = os.getenv("VAULT_SUBDOMAIN_BASE", "").strip(".").lower()
    if not path and base:
        host = request.host.split(":")[0].lower()
        handle = request.headers.get("X-Vault-Handle")
        if not handle and host.endswith("." + base):
            handle = host.removesuffix("." + base)
        if (
            handle
            and auth.HANDLE.fullmatch(handle)
            and handle not in auth.RESERVED - {"admin-vault"}
        ):
            return redirect("/@" + handle)
    if path.startswith("api/"):
        abort(404)
    if path.startswith("assets/") or path in (
        "vault.svg",
        "pyodide-worker.js",
        "pyodide-sandbox.html",
    ):
        response = send_from_directory(ROOT / "dist", path)
        if re.fullmatch(r"assets/[^/]+-[A-Za-z0-9_-]{8,}\.[a-zA-Z0-9]+", path):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            response.vary.add("Accept-Encoding")
        return response
    return send_from_directory(ROOT / "dist", "index.html")


if __name__ == "__main__":
    if not os.getenv("VAULT_ADMIN_KEY"):
        print(f"Local admin key stored in {DATA / 'admin-key'}")
    app.run(port=int(os.getenv("PORT", "5080")), host="127.0.0.1")
