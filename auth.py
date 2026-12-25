"""Firebase authentication and transactional Vault profile storage."""

import json
import os
import re
import threading
import time
from collections import OrderedDict

from google.auth import exceptions
from google.auth.transport.requests import Request
from google.oauth2 import id_token
from werkzeug.exceptions import BadRequest, Conflict, NotFound, Unauthorized

LOCAL = {
    "uid": "local-admin",
    "email": "",
    "name": "Vault Admin",
    "photo": "",
    "handle": "admin-vault",
    "plan": "pro",
}
HANDLE = re.compile(r"[a-z0-9][a-z0-9-]{2,29}")
RESERVED = {
    "admin",
    "studio",
    "api",
    "project",
    "projects",
    "assets",
    "login",
    "logout",
    "pricing",
    "vault",
    "www",
    "explore",
    "u",
    "me",
    "settings",
    "auth",
    "admin-vault",
}


def web_config(data):
    raw = os.getenv("FIREBASE_WEB_CONFIG")
    path = data / "firebase-web.json"
    if raw is None and path.is_file():
        raw = path.read_text()
    if not raw:
        return None
    config = json.loads(raw)
    # A service account or other private configuration must never reach the browser.
    fields = (
        "apiKey",
        "authDomain",
        "projectId",
        "appId",
        "storageBucket",
        "messagingSenderId",
        "databaseURL",
        "measurementId",
    )
    public = {k: config[k] for k in fields if isinstance(config.get(k), str)}
    if not all(public.get(k) for k in ("apiKey", "projectId", "authDomain")):
        raise ValueError("Invalid Firebase web configuration")
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", public["authDomain"]):
        raise ValueError("Invalid Firebase authentication domain")
    return public


def verify(token, config):
    if not config or not isinstance(token, str) or not 0 < len(token) <= 16384:
        raise Unauthorized()
    try:
        claims = id_token.verify_firebase_token(
            token, Request(), audience=config["projectId"]
        )
    except (ValueError, TypeError, exceptions.GoogleAuthError):
        raise Unauthorized() from None
    uid = claims.get("sub")
    provider = claims.get("firebase", {}).get("sign_in_provider")
    if (
        not isinstance(uid, str)
        or not 1 <= len(uid) <= 128
        or "/" in uid
        or uid in (".", "..", LOCAL["uid"])
        or re.fullmatch("__.*__", uid)
        or provider not in ("google.com", "password")
    ):
        raise Unauthorized()
    email = (claims.get("email") or "").strip().lower()
    owners = {
        s.strip().lower()
        for s in os.getenv("VAULT_OWNER_EMAILS", "sumedhnavuda007@gmail.com").split(",")
    }
    owner = bool(email and claims.get("email_verified") is True and email in owners)
    photo = claims.get("picture") or ""
    raw_name = claims.get("name")
    clean_name = (
        "".join(ch for ch in raw_name.strip() if ch.isprintable())[:80]
        if isinstance(raw_name, str)
        else ""
    )
    return {
        "uid": uid,
        "email": email,
        "plan": "pro" if owner else "free",
        "name": clean_name,
        "photo": photo
        if isinstance(photo, str)
        and photo.startswith("https://")
        and len(photo) <= 2048
        else "",
    }


def handle_for(email, taken):
    prefix = email.partition("@")[0].partition("+")[0].lower()
    base = re.sub("[^a-z0-9]+", "-", prefix).strip("-")[:30].rstrip("-")
    if len(base) < 3:
        base = (base + "-vault").strip("-") if base else "creator"
    candidate = base
    number = 1
    while candidate in RESERVED or taken(candidate):
        number += 1
        suffix = str(number)
        candidate = base[: 30 - len(suffix)] + suffix
    return candidate


def profile(uid, old, taken, identity, changes):
    """Compute the new record while holding the transaction's read locks."""
    if identity is not None:
        user = dict(identity)
        if old:
            user.update(name=old["name"], handle=old["handle"])
            if old.get("plan") == "pro":
                user["plan"] = "pro"
            if old.get("freeSetupUsed"):
                user["freeSetupUsed"] = True
        elif uid != LOCAL["uid"]:
            user["handle"] = handle_for(user["email"], taken)
            user["name"] = user["name"] or user["handle"]
        return user
    if not old:
        raise Unauthorized()
    user = dict(old)
    if "name" in changes:
        name = changes["name"]
        if (
            not isinstance(name, str)
            or not 1 <= len(name.strip()) <= 80
            or not name.isprintable()
        ):
            raise BadRequest("Enter a display name of 1–80 characters.")
        user["name"] = name.strip()
    if "handle" in changes and changes["handle"] != user["handle"]:
        handle = changes["handle"]
        if uid == LOCAL["uid"]:
            raise BadRequest("The local admin handle is fixed.")
        if (
            not isinstance(handle, str)
            or not HANDLE.fullmatch(handle)
            or handle in RESERVED
        ):
            raise BadRequest(
                "Choose an available handle of 3–30 lowercase letters, digits or hyphens. Start with a letter or digit."
            )
        if taken(handle):
            raise Conflict("That handle is already taken.")
        user["handle"] = handle
    return user


class Users:
    def sign_in(self, identity):
        return self.save(identity["uid"], identity=identity)

    def get(self, uid):
        return self.many([uid]).get(uid)

    def by_handle(self, handle):
        if not HANDLE.fullmatch(handle):
            raise NotFound()
        uid = self.lookup(handle)
        user = self.get(uid) if uid else None
        if not user or user["handle"] != handle:
            raise NotFound()
        return user


class SQLiteUsers(Users):
    def __init__(self, db):
        self.db = db
        self._lock = threading.Lock()
        self._users: dict[str, dict] = {}
        self._handles: dict[str, str] = {}
        db().executescript("""
        create table if not exists users (uid text primary key, profile text not null);
        create table if not exists handles (handle text primary key, uid text unique not null references users(uid));
        """)

    def clear_cache(self):
        with self._lock:
            self._users.clear()
            self._handles.clear()

    def lookup(self, handle):
        with self._lock:
            uid = self._handles.get(handle)
            if uid is not None:
                return uid
        row = (
            self.db()
            .execute("select uid from handles where handle=?", (handle,))
            .fetchone()
        )
        if row:
            with self._lock:
                self._handles[handle] = row[0]
            return row[0]
        return None

    def many(self, uids):
        if not uids:
            return {}
        found = {}
        missing = []
        with self._lock:
            for uid in set(uids):
                hit = self._users.get(uid)
                if hit is not None:
                    found[uid] = dict(hit)
                else:
                    missing.append(uid)
        if missing:
            marks = ",".join("?" for _ in missing)
            rows = self.db().execute(
                f"select uid,profile from users where uid in ({marks})", tuple(missing)
            )
            with self._lock:
                for uid, value in rows:
                    data = json.loads(value)
                    self._users[uid] = data
                    self._handles[data["handle"]] = uid
                    found[uid] = dict(data)
        return found

    def save(self, uid, identity=None, changes=None):
        with self.db() as conn:
            conn.execute("begin immediate")
            old_row = conn.execute(
                "select profile from users where uid=?", (uid,)
            ).fetchone()
            old = json.loads(old_row[0]) if old_row else None

            def db_taken(handle):
                return (
                    conn.execute(
                        "select 1 from handles where handle=?", (handle,)
                    ).fetchone()
                    is not None
                )

            user = profile(uid, old, db_taken, identity, changes)
            conn.execute(
                "insert into users values(?,?) on conflict(uid) do update set profile=excluded.profile",
                (uid, json.dumps(user)),
            )
            conn.execute(
                "insert into handles values(?,?) on conflict(uid) do update set handle=excluded.handle",
                (user["handle"], uid),
            )
        with self._lock:
            if old and old["handle"] != user["handle"]:
                self._handles.pop(old["handle"], None)
            self._users[uid] = dict(user)
            self._handles[user["handle"]] = uid
        return user

    def claim_free_setup(self, uid) -> bool:
        with self.db() as conn:
            conn.execute("begin immediate")
            row = conn.execute(
                "select profile from users where uid=?", (uid,)
            ).fetchone()
            if not row:
                return False
            user = json.loads(row[0])
            if user.get("plan") == "pro" or user.get("freeSetupUsed"):
                return False
            user["freeSetupUsed"] = True
            conn.execute(
                "update users set profile=? where uid=?", (json.dumps(user), uid)
            )
        with self._lock:
            self._users[uid] = dict(user)
        return True


class FirestoreUsers(Users):
    _CACHE_TTL = 60.0
    _CACHE_MAX = 2048

    def __init__(self, project_id):
        from google.cloud import firestore

        self.client = firestore.Client(project=project_id)
        self.users = self.client.collection("users")
        self.handles = self.client.collection("handles")
        self._lock = threading.Lock()
        self._user_cache: OrderedDict[str, tuple[float, dict]] = OrderedDict()
        self._handle_cache: OrderedDict[str, tuple[float, str]] = OrderedDict()

    def _cache_user(self, uid: str, user: dict, old_handle: str | None = None):
        exp = time.monotonic() + self._CACHE_TTL
        with self._lock:
            if old_handle and old_handle != user["handle"]:
                self._handle_cache.pop(old_handle, None)
            self._user_cache[uid] = (exp, dict(user))
            self._user_cache.move_to_end(uid)
            while len(self._user_cache) > self._CACHE_MAX:
                self._user_cache.popitem(last=False)
            self._handle_cache[user["handle"]] = (exp, uid)
            self._handle_cache.move_to_end(user["handle"])
            while len(self._handle_cache) > self._CACHE_MAX:
                self._handle_cache.popitem(last=False)

    def lookup(self, handle):
        now = time.monotonic()
        with self._lock:
            hit = self._handle_cache.get(handle)
            if hit and hit[0] > now:
                self._handle_cache.move_to_end(handle)
                return hit[1]
            self._handle_cache.pop(handle, None)
        snap = self.handles.document(handle).get()
        if not snap.exists:
            return None
        uid = snap.get("uid")
        if uid:
            with self._lock:
                self._handle_cache[handle] = (now + self._CACHE_TTL, uid)
                self._handle_cache.move_to_end(handle)
                while len(self._handle_cache) > self._CACHE_MAX:
                    self._handle_cache.popitem(last=False)
        return uid

    def many(self, uids):
        if not uids:
            return {}
        now = time.monotonic()
        found = {}
        missing = []
        with self._lock:
            for uid in set(uids):
                hit = self._user_cache.get(uid)
                if hit and hit[0] > now:
                    self._user_cache.move_to_end(uid)
                    found[uid] = dict(hit[1])
                else:
                    self._user_cache.pop(uid, None)
                    missing.append(uid)
        if missing:
            docs = [self.users.document(uid) for uid in missing]
            for s in self.client.get_all(docs):
                if s.exists:
                    data = s.to_dict()
                    found[s.id] = data
                    self._cache_user(s.id, data)
        return found

    def save(self, uid, identity=None, changes=None):
        from google.cloud import firestore

        previous = {"handle": None}

        @firestore.transactional
        def reserve(tx):
            doc = self.users.document(uid)
            old = doc.get(transaction=tx).to_dict()
            previous["handle"] = old["handle"] if old else None

            def taken(handle):
                return self.handles.document(handle).get(transaction=tx).exists

            user = profile(uid, old, taken, identity, changes)
            handle = user["handle"]
            if not old or old["handle"] != handle:
                # create also rejects conflicts at commit, even for the fixed local handle.
                tx.create(self.handles.document(handle), {"uid": uid})
                if old:
                    tx.delete(self.handles.document(old["handle"]))
            tx.set(doc, user)
            return user

        saved = reserve(self.client.transaction())
        self._cache_user(uid, saved, old_handle=previous["handle"])
        return saved

    def claim_free_setup(self, uid) -> bool:
        from google.cloud import firestore

        @firestore.transactional
        def claim(tx):
            doc = self.users.document(uid)
            snap = doc.get(transaction=tx)
            if not snap.exists:
                return None
            user = snap.to_dict()
            if user.get("plan") == "pro" or user.get("freeSetupUsed"):
                return None
            user["freeSetupUsed"] = True
            tx.set(doc, user)
            return user

        updated = claim(self.client.transaction())
        if not updated:
            return False
        self._cache_user(uid, updated)
        return True


def user_store(db, config):
    if os.getenv("VAULT_USE_FIRESTORE") == "1":
        store = FirestoreUsers(config["projectId"] if config else None)
    else:
        store = SQLiteUsers(db)
    store.sign_in(LOCAL)
    return store
