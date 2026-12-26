import atexit
import base64
import copy
import gzip
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from collections import OrderedDict, deque
from datetime import timedelta
from pathlib import Path
from threading import Lock
from urllib.parse import unquote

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
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

import auth
import demo
import designer
import models
from importer import (
    CATEGORIES,
    LIMIT,
    ImportProblem,
    analyze_bundle,
    fetch_notebook,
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
        else:
            for k in [k for k in _PROJECT_CACHE if k[2] == pid]:
                _PROJECT_CACHE.pop(k, None)
            for k in [k for k in _ACCESS_CACHE if k[2] == pid]:
                _ACCESS_CACHE.pop(k, None)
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


@app.after_request
def headers(response):
    auth_host = "https://" + FIREBASE["authDomain"] if FIREBASE else ""
    response.headers.update(
        {
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' data: https://*.googleusercontent.com; font-src 'self' data:; "
                "script-src 'self' https://apis.google.com; "
                f"frame-src 'self' {auth_host}; connect-src 'self' {auth_host} "
                "https://identitytoolkit.googleapis.com https://securetoken.googleapis.com https://www.googleapis.com"
            ),
        }
    )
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
    for folder in ("assets", "models"):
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
            "select id,created,published,owner_uid,json_remove(meta,'$.design','$.designDraft','$.designError','$.models','$.previewOutputs') "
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
    known = [m["path"] for m in meta.get("bundledModels", [])]
    spec = demo.form_for(files, known_models=known)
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
                    try:
                        img_map = {str(i): b for i, b in enumerate(images)}
                        run_items = demo.run(
                            files,
                            spec,
                            {},
                            img_map,
                            asset_dir=STORAGE / "assets" / pid,
                        )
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
                    except ImportProblem:
                        pass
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


@app.route("/api/projects/<pid>", methods=["GET", "PATCH", "DELETE"])
def detail(pid):
    if request.method in ("GET", "HEAD"):
        uid, created, pub, meta, files, spec = load_project_with_spec(pid)
        model_status = models.status_for(STORAGE, pid, meta.get("models", []))
        meta.pop("designDraft", None)
        editable = can_edit(uid)
        if not editable:
            meta.pop("designError", None)
            meta.pop("models", None)
        owner = users.get(uid)
        if not owner:
            abort(404)
        if not editable and request.method == "GET":
            _record_stat("views", pid)
        return dict(
            meta,
            **public_traffic(),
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
    uid, created, pub, meta, files = load_project(pid, edit=True)
    if request.method == "DELETE":
        with db():
            db().execute("delete from projects where id=?", (pid,))
        with _STATS_LOCK:
            _PENDING_VIEWS.pop((str(DATA), pid), None)
            _PENDING_RUNS.pop((str(DATA), pid), None)
        _invalidate_caches(pid, evict_images=True)
        models.clear_project_storage(STORAGE, pid)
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
        if "live" in changes:
            if type(changes["live"]) is not bool:
                abort(400)
            meta["live"] = changes["live"]
        if "entry" in changes:
            if not any(
                changes["entry"] == f["path"]
                and f["path"].lower().endswith((".py", ".ipynb"))
                for f in files
            ):
                abort(400)
            meta["entry"] = changes["entry"]
        if changes.get("useDesign") is False:
            meta.pop("design", None)
        elif changes.get("useDesign") is True and "designDraft" in meta:
            meta["design"] = meta["designDraft"]
        known_models = [m["path"] for m in meta.get("bundledModels", [])] + [
            m["path"] for m in meta.get("models", [])
        ]
        if (
            "design" in meta
            and meta["design"]["entry"]
            != demo.form_for(
                files,
                meta.get("entry"),
                meta.get("sampleImage"),
                known_models=known_models,
            )["entry"]
        ):
            meta.pop("design")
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
    known_models = [m["path"] for m in meta.get("bundledModels", [])] + [
        m["path"] for m in meta.get("models", [])
    ]
    spec = demo.form_for(
        files, meta.get("entry"), meta.get("sampleImage"), known_models=known_models
    )
    model_status = models.status_for(STORAGE, pid, meta.get("models", []))
    meta.pop("designDraft", None)
    if not can_edit(uid):
        meta.pop("designError", None)
        meta.pop("models", None)
    owner = users.get(uid)
    if not owner:
        abort(404)
    return dict(
        meta,
        id=pid,
        created=created,
        published=bool(pub),
        files=files,
        demo=spec,
        modelStatus=model_status,
        available=demo.available(),
        canEdit=can_edit(uid),
        **creator(owner),
    )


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
    with db():
        db().execute(
            "update projects set meta=json_set(meta,'$.designDraft',json(?)) where id=?",
            (json.dumps(page), pid),
        )
    _invalidate_caches(pid)
    return page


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
    started = time.monotonic()
    items = demo.run(
        files,
        spec,
        values,
        images,
        photo,
        asset_dir=STORAGE / "assets" / pid,
        model_dir=models.project_model_dir(STORAGE, pid),
    )
    elapsed = time.monotonic() - started
    if elapsed >= 0.05:
        users.guard.record_compute(elapsed)
    _record_stat("runs", pid)
    return {"items": items}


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
    if path.startswith("assets/") or path == "vault.svg":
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
