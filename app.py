import base64
import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
from datetime import timedelta
from pathlib import Path

from flask import Flask, Response, abort, g, request, send_from_directory, session
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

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
    SESSION_COOKIE_SECURE=os.getenv("VAULT_HTTPS") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    MAX_FORM_PARTS=1600,
)


_MEM_LOCK = threading.Lock()
_PROJECT_CACHE: dict[str, tuple[float, bool, dict, list, str]] = {}
_LIST_CACHE: dict[bool, list] = {}
_IMG_CACHE: dict[tuple[str, int], tuple[bytes, str, bool]] = {}
_REVISION = 0


def _invalidate_cache(pid=None):
    global _REVISION
    with _MEM_LOCK:
        _REVISION += 1
        _LIST_CACHE.clear()
        if pid is None:
            _PROJECT_CACHE.clear()
            _IMG_CACHE.clear()
        else:
            _PROJECT_CACHE.pop(pid, None)
            for k in [k for k in _IMG_CACHE if k[0] == pid]:
                _IMG_CACHE.pop(k, None)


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


def store(pid, data, published=False, created=None, assets=None):
    meta, files, images = data
    if assets:
        base = (STORAGE / "assets" / pid).resolve()
        base.mkdir(parents=True, exist_ok=True)
        for rel, raw in assets.items():
            target = (base / models.clean_relpath(rel)).resolve()
            if base != target and base not in target.parents:
                raise ImportProblem("Invalid bundled asset path.")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
    with db():
        db().execute(
            "insert into projects values(?,?,?,?,?)",
            (
                pid,
                created or time.time(),
                published,
                json.dumps(meta),
                json.dumps(files),
            ),
        )
        db().executemany(
            "insert into images values(?,?,?)",
            [(pid, i, blob) for i, blob in enumerate(images)],
        )
    _invalidate_cache(pid)


def init():
    db().execute("pragma journal_mode=wal")
    db().executescript("""
    create table if not exists projects (id text primary key, created real, published integer, meta text, files text);
    create table if not exists images (pid text references projects on delete cascade, idx integer, image blob, primary key(pid,idx));
    create table if not exists settings (key text primary key);
    create index if not exists idx_projects_pub_created on projects(published, created desc);
    """)
    if db().execute("select 1 from settings where key='initialized'").fetchone():
        return
    with db():
        db().execute("insert into settings values ('initialized')")


with app.app_context():
    init()


@app.before_request
def guard():
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.headers.get("X-Vault") != "1":
            abort(403)
        if (
            not session.get("admin")
            and request.path != "/api/login"
            and request.endpoint not in ("run_demo", "download_models")
        ):
            abort(401)


@app.after_request
def headers(response):
    response.headers.update(
        {
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:",
        }
    )
    if request.path.startswith("/api/") and "Cache-Control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"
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
    if not isinstance(request.json, dict):
        abort(400)
    value = request.json.get("key")
    if (
        not isinstance(value, str)
        or not ADMIN
        or not secrets.compare_digest(value.encode(), ADMIN.encode())
    ):
        return {"error": "That admin key doesn’t match."}, 401
    session.clear()
    session["admin"] = True
    session.permanent = True
    return {"ok": True}


@app.post("/api/logout")
def logout():
    session.clear()
    return {"ok": True}


def _load_project(pid, admin):
    with _MEM_LOCK:
        cached = _PROJECT_CACHE.get(pid)
    if cached is not None:
        created, pub, meta, files, rev = cached
        if not pub and not admin:
            return None
        return created, pub, meta, files, rev
    row = (
        db()
        .execute(
            "select created,published,meta,files from projects where id=? and (published or ?)",
            (pid, admin),
        )
        .fetchone()
    )
    if not row:
        return None
    created, pub, meta_s, files_s = row
    meta = json.loads(meta_s)
    files = json.loads(files_s)
    rev = hashlib.sha256((meta_s + files_s).encode()).hexdigest()[:16]
    with _MEM_LOCK:
        if len(_PROJECT_CACHE) >= 128:
            _PROJECT_CACHE.pop(next(iter(_PROJECT_CACHE)))
        _PROJECT_CACHE[pid] = (created, bool(pub), meta, files, rev)
    return created, bool(pub), meta, files, rev


@app.get("/api/projects")
def projects():
    admin = bool(session.get("admin"))
    with _MEM_LOCK:
        cached = _LIST_CACHE.get(admin)
    if cached is None:
        rows = db().execute(
            "select id, created, published, json_remove(meta,'$.design','$.designDraft','$.designError') from projects where published or ? order by created desc",
            (admin,),
        )
        cached = [
            dict(json.loads(meta), id=pid, created=created, published=bool(pub))
            for pid, created, pub, meta in rows
        ]
        with _MEM_LOCK:
            _LIST_CACHE[admin] = cached
    return {
        "admin": admin,
        "designer": bool(designer.key(DATA)) if admin else False,
        "projects": cached,
    }


def add_image(pid, meta, raw):
    idx = int(meta.get("images", 0))
    blob = raster(raw)
    with db():
        db().execute("insert into images values(?,?,?)", (pid, idx, blob))
    meta["images"] = idx + 1
    _invalidate_cache(pid)
    return str(idx)


@app.post("/api/import")
def upload():
    link = request.form.get("url", "").strip()
    if link:
        data = [fetch_notebook(link)]
    else:
        data = ((file.filename, file.read()) for file in request.files.getlist("files"))
    meta, files, images, assets = analyze_bundle(data)
    meta["live"] = True
    pid = secrets.token_hex(8)
    store(pid, (meta, files, images), assets=assets)
    known = [m["path"] for m in meta.get("bundledModels", [])]
    spec = demo.form_for(files, known_models=known)
    changed = False
    if designer.key(DATA) and request.form.get("design", "yes") != "no":
        try:
            page = designer.generate(DATA, files, meta, spec)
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
                        DATA, suggested["samplePhotoPrompt"], photo=True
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
                            DATA, suggested["coverPrompt"], photo=False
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
        _invalidate_cache(pid)
    return {"id": pid}, 201


@app.get("/api/projects/<pid>/images/<int:idx>")
def image(pid, idx):
    admin = bool(session.get("admin"))
    with _MEM_LOCK:
        hit = _IMG_CACHE.get((pid, idx))
    if hit is not None:
        blob, etag, pub = hit
        if not pub and not admin:
            abort(404)
    else:
        row = (
            db()
            .execute(
                "select image, published from images join projects on pid=id where pid=? and idx=? and (published or ?)",
                (pid, idx, admin),
            )
            .fetchone()
        )
        if not row:
            abort(404)
        blob, pub = row[0], bool(row[1])
        etag = '"' + hashlib.sha256(blob).hexdigest()[:16] + '"'
        with _MEM_LOCK:
            if len(_IMG_CACHE) >= 128:
                _IMG_CACHE.pop(next(iter(_IMG_CACHE)))
            _IMG_CACHE[(pid, idx)] = (blob, etag, pub)
    if pub and request.headers.get("If-None-Match") == etag:
        return Response(
            status=304,
            headers={
                "ETag": etag,
                "Cache-Control": "public, max-age=31536000, immutable",
            },
        )
    cache_hdr = "public, max-age=31536000, immutable" if pub else "no-store"
    return Response(
        blob,
        status=200,
        headers={
            "Content-Type": "image/webp",
            "ETag": etag,
            "Cache-Control": cache_hdr,
        },
    )


@app.route("/api/projects/<pid>", methods=["GET", "PATCH", "DELETE"])
def detail(pid):
    admin = bool(session.get("admin"))
    if request.method == "GET":
        loaded = _load_project(pid, admin)
        if not loaded:
            abort(404)
        created, pub, orig_meta, files, _ = loaded
        meta = dict(orig_meta)
    else:
        row = (
            db()
            .execute(
                "select created,published,meta,files from projects where id=? and (published or ?)",
                (pid, admin),
            )
            .fetchone()
        )
        if not row:
            abort(404)
        created, pub, meta, files = row
        meta = json.loads(meta)
        files = json.loads(files)
    if request.method == "DELETE":
        with db():
            db().execute("delete from projects where id=?", (pid,))
        models.clear_project_storage(STORAGE, pid)
        _invalidate_cache(pid)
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
        _invalidate_cache(pid)
    known_models = [m["path"] for m in meta.get("bundledModels", [])] + [
        m["path"] for m in meta.get("models", [])
    ]
    spec = demo.form_for(
        files, meta.get("entry"), meta.get("sampleImage"), known_models=known_models
    )
    model_status = models.status_for(STORAGE, pid, meta.get("models", []))
    meta.pop("designDraft", None)
    if not session.get("admin"):
        meta.pop("designError", None)
        meta.pop("models", None)
    return dict(
        meta,
        id=pid,
        created=created,
        published=bool(pub),
        files=files,
        demo=spec,
        modelStatus=model_status,
        available=demo.available(),
    )


@app.post("/api/projects/<pid>/design")
def regenerate(pid):
    row = db().execute("select meta,files from projects where id=?", (pid,)).fetchone()
    if not row:
        abort(404)
    if not isinstance(request.json, dict):
        abort(400)
    meta, files = map(json.loads, row)
    spec = demo.form_for(files, request.json.get("entry"), meta.get("sampleImage"))
    page = designer.generate(DATA, files, meta, spec, str(request.json.get("hint", "")))
    page.pop("suggested", None)
    with db():
        db().execute(
            "update projects set meta=json_set(meta,'$.designDraft',json(?)) where id=?",
            (json.dumps(page), pid),
        )
    _invalidate_cache(pid)
    return page


@app.post("/api/projects/<pid>/cover")
def generate_cover(pid):
    row = db().execute("select meta from projects where id=?", (pid,)).fetchone()
    if not row:
        abort(404)
    meta = json.loads(row[0])
    prompt = ""
    if isinstance(request.json, dict):
        prompt = str(request.json.get("prompt", "")).strip()[:360]
    if not prompt:
        prompt = f"{meta.get('title', 'Machine learning project')} — {meta.get('summary', '')}"
    raw = designer.generate_image(DATA, prompt, photo=False)
    idx = add_image(pid, meta, raw)
    meta["cover"] = idx
    with db():
        db().execute("update projects set meta=? where id=?", (json.dumps(meta), pid))
    _invalidate_cache(pid)
    return {"cover": idx, "images": meta["images"]}


@app.post("/api/projects/<pid>/models/download")
def download_models(pid):
    admin = bool(session.get("admin"))
    row = (
        db()
        .execute(
            "select meta from projects where id=? and (published or ?)", (pid, admin)
        )
        .fetchone()
    )
    if not row:
        abort(404)
    meta = json.loads(row[0])
    if not admin and not meta.get("live", False):
        abort(403)
    configs = meta.get("models", [])
    if not configs:
        return {"models": []}
    return {"models": models.ensure_models(STORAGE, pid, configs)}


@app.post("/api/projects/<pid>/run")
def run_demo(pid):
    admin = bool(session.get("admin"))
    loaded = _load_project(pid, admin)
    if not loaded:
        abort(404)
    _, _, meta, files, rev = loaded
    if not admin and not meta.get("live", False):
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
    entry = meta.get("entry")
    if admin and request.form.get("entry"):
        entry = request.form["entry"]
    known_models = [m["path"] for m in meta.get("bundledModels", [])] + [
        m["path"] for m in linked
    ]
    spec = demo.form_for(
        files, entry, meta.get("sampleImage"), known_models=known_models
    )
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
    return {
        "items": demo.run(
            files,
            spec,
            values,
            images,
            photo,
            asset_dir=STORAGE / "assets" / pid,
            model_dir=models.project_model_dir(STORAGE, pid),
        )
    }


@app.get("/api/projects/<pid>/form")
def preview_form(pid):
    if not session.get("admin"):
        abort(401)
    row = db().execute("select meta,files from projects where id=?", (pid,)).fetchone()
    if not row:
        abort(404)
    meta, files = map(json.loads, row)
    return demo.form_for(files, request.args.get("entry"), meta.get("sampleImage"))


@app.get("/")
@app.get("/<path:path>")
def site(path=""):
    if path.startswith("api/"):
        abort(404)
    if path.startswith("assets/") or path == "vault.svg":
        return send_from_directory(ROOT / "dist", path)
    return send_from_directory(ROOT / "dist", "index.html")


if __name__ == "__main__":
    if not os.getenv("VAULT_ADMIN_KEY"):
        print(f"Local admin key stored in {DATA / 'admin-key'}")
    app.run(port=int(os.getenv("PORT", "5080")), host="127.0.0.1")
