"""Firebase authentication and transactional Vault profile storage."""

import json
import os
import re
import sqlite3
import threading
import time
from collections import OrderedDict

from google.api_core.exceptions import Aborted, GoogleAPICallError, RetryError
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
    "owner",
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
        "emailVerified": claims.get("email_verified") is True,
        "isOwner": owner,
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


def free_limit(name, default, *, global_limit=False):
    prefix = "VAULT_GLOBAL_FREE_" if global_limit else "VAULT_FREE_"
    try:
        return max(0, int(os.getenv(prefix + name, default)))
    except ValueError:
        return default


def free_hosting_days():
    return free_limit("HOSTING_DAYS", 90)


def with_entitlements(record, created_at=None):
    user = dict(record)
    legacy = int(bool(user.pop("freeSetupUsed", False)))
    for key in ("freeAiSetupsUsed", "freeCoversUsed"):
        user[key] = max(int(user.get(key, 0)), legacy)
    created = user.setdefault("createdAt", created_at or time.time())
    if "freeHostingUntil" not in user:
        user["freeHostingUntil"] = created + free_hosting_days() * 86400
    return user


def validate_admin_changes(uid, changes):
    if (
        not isinstance(changes, dict)
        or not changes
        or set(changes) - {"plan", "extendHostingDays", "resetAiCredits", "name"}
    ):
        raise BadRequest("Choose a plan, name, hosting extension or AI credit reset.")
    if "plan" in changes and changes["plan"] not in ("free", "pro"):
        raise BadRequest("Unknown plan.")
    if uid == LOCAL["uid"] and changes.get("plan") == "free":
        raise BadRequest("The local admin must stay on Pro.")
    if "name" in changes:
        name = changes["name"]
        if (
            not isinstance(name, str)
            or not 1 <= len(name.strip()) <= 80
            or not name.isprintable()
        ):
            raise BadRequest("Enter a display name of 1–80 characters.")
    days = changes.get("extendHostingDays", 1)
    if type(days) is not int or not 1 <= days <= 365:
        raise BadRequest("Extend hosting by 1–365 days.")
    if type(changes.get("resetAiCredits", False)) is not bool:
        raise BadRequest("Choose whether to reset AI credits.")


def profile(uid, old, taken, identity, changes):
    """Compute the new record while holding the transaction's read locks."""
    if identity is not None:
        user = {**(old or {}), **identity}
        user.pop("isOwner", None)
        if old:
            user.update(name=old["name"], handle=old["handle"])
            if old.get("plan") == "pro":
                user["plan"] = "pro"
        elif uid != LOCAL["uid"]:
            user["handle"] = handle_for(user["email"], taken)
            user["name"] = user["name"] or user["handle"]
        return with_entitlements(user)
    if not old:
        raise Unauthorized()
    user = with_entitlements(old)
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


GUARD_STORAGE_ERRORS = (GoogleAPICallError, RetryError, sqlite3.OperationalError)


class HighLoad(Exception):
    pass


class PlatformGuard:
    """Cache display and runner state only. Reservations always read inside a transaction."""

    flags = ("pauseSignups", "pauseLiveRuns", "pauseFreeAi")
    defaults = dict.fromkeys(flags, False) | {
        "notice": "",
        "globalFreeAiSetupsUsed": 0,
        "globalComputeSecondsUsed": 0.0,
    }

    def __init__(self, *, db=None, client=None):
        self.db = db
        self.client = client
        self.doc = client.collection("platform").document("guard") if client else None
        self._lock = threading.Lock()
        self._cached = None
        self.claim_lock = threading.Lock() if client else None

    def invalidate(self):
        with self._lock:
            self._cached = None

    def _read(self, tx=None):
        if self.doc is not None:
            state = self.doc.get(transaction=tx).to_dict() or {}
        else:
            row = (
                (tx or self.db())
                .execute("select value from settings where key='guard'")
                .fetchone()
            )
            state = json.loads(row[0]) if row else {}
        return self.defaults | state

    def _write(self, tx, state):
        if self.doc is not None:
            tx.set(self.doc, state)
        else:
            tx.execute(
                "insert into settings(key,value) values('guard',?) "
                "on conflict(key) do update set value=excluded.value",
                (json.dumps(state),),
            )

    def get(self):
        with self._lock:
            now = time.monotonic()
            if not self._cached or self._cached[0] <= now:
                self._cached = (now + 15, self._read())
            state = self._cached[1]
        return state | global_caps()

    def update(self, changes):
        if not isinstance(changes, dict) or not changes:
            raise BadRequest("Choose a guard setting to update.")
        for key, value in changes.items():
            if key == "notice":
                if (
                    not isinstance(value, str)
                    or len(value) > 240
                    or not value.isprintable()
                ):
                    raise BadRequest(
                        "Enter a banner of up to 240 printable characters."
                    )
            elif (
                key not in (*self.flags, "resetGlobalAiCounters", "resetComputeCounter")
                or type(value) is not bool
            ):
                raise BadRequest("Unknown or invalid guard setting.")

        def apply(tx):
            cleaned = {
                k: (v.strip() if k == "notice" else v) for k, v in changes.items()
            }
            state = self._read(tx) | cleaned
            if state.pop("resetGlobalAiCounters", False):
                state.update(globalFreeAiSetupsUsed=0)
            if state.pop("resetComputeCounter", False):
                state.update(globalComputeSecondsUsed=0.0)
            self._write(tx, state)
            return state

        if self.doc is not None:
            from google.cloud import firestore

            saved = firestore.transactional(apply)(self.client.transaction())
        else:
            with self.db() as conn:
                conn.execute("begin immediate")
                saved = apply(conn)
        self.invalidate()
        return saved | global_caps()

    def check_signup(self, tx, old, identity):
        if (
            old
            or not identity
            or identity["uid"] == LOCAL["uid"]
            or identity.get("isOwner") is True
        ):
            return
        try:
            paused = self._read(tx)["pauseSignups"]
        except GUARD_STORAGE_ERRORS:
            paused = True
        if paused:
            raise HighLoad(
                "Vault is experiencing high demand right now. New signups are temporarily "
                "paused while we scale capacity — please check back shortly."
            )

    def reserve(self, tx):
        state = self._read(tx)
        caps = global_caps()
        if (
            state["pauseFreeAi"]
            or state["globalFreeAiSetupsUsed"] >= caps["globalFreeAiSetupsCap"]
        ):
            return False
        state["globalFreeAiSetupsUsed"] += 1
        self._write(tx, state)
        return True

    def record_compute(self, seconds: float):
        if seconds <= 0:
            return
        added = round(min(float(seconds), 60.0), 3)

        def apply(tx):
            state = self._read(tx)
            state["globalComputeSecondsUsed"] = round(
                float(state.get("globalComputeSecondsUsed", 0.0)) + added, 3
            )
            self._write(tx, state)
            return state

        try:
            if self.doc is not None:
                from google.cloud import firestore

                firestore.transactional(apply)(self.client.transaction())
            else:
                with self.db() as conn:
                    conn.execute("begin immediate")
                    apply(conn)
            self.invalidate()
        except GUARD_STORAGE_ERRORS:
            pass


def global_caps():
    try:
        compute_cap = max(0, int(os.getenv("VAULT_GLOBAL_COMPUTE_SECONDS", "180000")))
    except ValueError:
        compute_cap = 180000
    return {
        "globalFreeAiSetupsCap": free_limit("AI_SETUPS", 500, global_limit=True),
        "globalComputeSecondsCap": compute_cap,
    }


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

    def claim_free_ai(self, uid, max_setups) -> bool:
        def claim(user, tx):
            if (
                user["plan"] != "free"
                or user.get("emailVerified") is not True
                or user["freeAiSetupsUsed"] >= max_setups
            ):
                return None
            if not self.guard.reserve(tx):
                return None
            user["freeAiSetupsUsed"] += 1
            return True

        # Avoid making local workers compete to upgrade the same Firestore
        # document lock. The transaction still arbitrates across instances.
        # A draft is already saved, so skip paid work if storage is overloaded.
        lock = self.guard.claim_lock
        if lock and not lock.acquire(timeout=1):
            return False
        try:
            result = self._update(uid, claim)
        except GUARD_STORAGE_ERRORS:
            return False
        except ValueError as error:
            # Firestore wraps Aborted when its transaction retries run out.
            if not isinstance(error.__cause__, Aborted):
                raise
            return False
        finally:
            if lock:
                lock.release()
        if result:
            self.guard.invalidate()
        return bool(result)

    def admin_update(self, uid, changes):
        validate_admin_changes(uid, changes)

        def apply(user, tx):
            if "plan" in changes:
                user["plan"] = changes["plan"]
            if "name" in changes:
                user["name"] = changes["name"].strip()
            if days := changes.get("extendHostingDays"):
                user["freeHostingUntil"] = (
                    max(time.time(), user["freeHostingUntil"]) + days * 86400
                )
            if changes.get("resetAiCredits"):
                user.update(freeAiSetupsUsed=0, freeCoversUsed=0)
            return user

        updated = self._update(uid, apply)
        if updated is None:
            raise NotFound()
        return updated


class SQLiteUsers(Users):
    def __init__(self, db):
        self.db = db
        self.guard = PlatformGuard(db=db)
        self._lock = threading.Lock()
        self._users: dict[str, dict] = {}
        self._handles: dict[str, str] = {}
        db().executescript("""
        create table if not exists users (uid text primary key, profile text not null);
        create table if not exists handles (handle text primary key, uid text unique not null references users(uid));
        """)

        # Legacy SQLite profiles have no registration timestamp. Start their window once.
        with db() as conn:
            conn.execute("begin immediate")
            legacy = conn.execute("""select uid,profile from users where
                json_type(profile,'$.createdAt') is null or json_type(profile,'$.freeHostingUntil') is null
                or json_type(profile,'$.freeAiSetupsUsed') is null or json_type(profile,'$.freeCoversUsed') is null
                or json_type(profile,'$.freeSetupUsed') is not null""").fetchall()
            conn.executemany(
                "update users set profile=? where uid=?",
                [
                    (json.dumps(with_entitlements(json.loads(raw))), uid)
                    for uid, raw in legacy
                ],
            )

    def clear_cache(self):
        with self._lock:
            self._users.clear()
            self._handles.clear()

    def lookup(self, handle):
        with self._lock:
            if handle not in self._handles:
                row = (
                    self.db()
                    .execute("select uid from handles where handle=?", (handle,))
                    .fetchone()
                )
                if not row:
                    return None
                self._handles[handle] = row[0]
            return self._handles[handle]

    def many(self, uids):
        with self._lock:
            wanted = set(uids)
            missing = list(wanted - self._users.keys())
            for start in range(0, len(missing), 500):
                batch = missing[start : start + 500]
                marks = ",".join("?" for _ in batch)
                for uid, value in self.db().execute(
                    f"select uid,profile from users where uid in ({marks})", batch
                ):
                    data = with_entitlements(json.loads(value))
                    self._users[uid] = data
                    self._handles[data["handle"]] = uid
            return {uid: dict(self._users[uid]) for uid in wanted if uid in self._users}

    def list_all(self):
        return [
            with_entitlements(json.loads(row[0]))
            for row in self.db().execute("select profile from users")
        ]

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

            self.guard.check_signup(conn, old, identity)
            user = profile(uid, old, db_taken, identity, changes)
            conn.execute(
                "insert into users values(?,?) on conflict(uid) do update set profile=excluded.profile",
                (uid, json.dumps(user)),
            )
            conn.execute(
                "insert into handles values(?,?) on conflict(uid) do update set handle=excluded.handle",
                (user["handle"], uid),
            )
        # Writers can finish in a different order than their commits.
        with self._lock:
            if old:
                self._handles.pop(old["handle"], None)
            self._users.pop(uid, None)
        return user

    def _update(self, uid, mutate):
        with self.db() as conn:
            conn.execute("begin immediate")
            row = conn.execute(
                "select profile from users where uid=?", (uid,)
            ).fetchone()
            if not row:
                return None
            user = with_entitlements(json.loads(row[0]))
            result = mutate(user, conn)
            if result is not None:
                conn.execute(
                    "update users set profile=? where uid=?", (json.dumps(user), uid)
                )
        with self._lock:
            self._users.pop(uid, None)
        return result


def firestore_profile(snap):
    created = getattr(snap, "create_time", None)
    return with_entitlements(snap.to_dict(), created.timestamp() if created else None)


class FirestoreUsers(Users):
    _CACHE_TTL = 60.0
    _CACHE_MAX = 2048
    _generation = 0
    _directory = None

    def __init__(self, project_id):
        from google.cloud import firestore

        self.client = firestore.Client(project=project_id)
        self.guard = PlatformGuard(client=self.client)
        self.users = self.client.collection("users")
        self.handles = self.client.collection("handles")
        self._lock = threading.Lock()
        self._generation = 0
        self._directory = None
        self._user_cache: OrderedDict[str, tuple[float, dict]] = OrderedDict()
        self._handle_cache: OrderedDict[str, tuple[float, str]] = OrderedDict()

    def _invalidate(self, uid, old_handle=None):
        with self._lock:
            self._generation += 1
            self._directory = None
            self._user_cache.pop(uid, None)
            if old_handle:
                self._handle_cache.pop(old_handle, None)

    def _cache_user(
        self, uid: str, user: dict, old_handle: str | None = None, generation=None
    ):
        exp = time.monotonic() + self._CACHE_TTL
        with self._lock:
            if generation is not None and generation != self._generation:
                return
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
            generation = self._generation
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
                if generation != self._generation:
                    return uid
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
            generation = self._generation
            for uid in set(uids):
                hit = self._user_cache.get(uid)
                if hit and hit[0] > now:
                    self._user_cache.move_to_end(uid)
                    found[uid] = dict(hit[1])
                else:
                    self._user_cache.pop(uid, None)
                    missing.append(uid)
        for start in range(0, len(missing), 100):
            docs = [self.users.document(uid) for uid in missing[start : start + 100]]
            for s in self.client.get_all(docs):
                if s.exists:
                    data = firestore_profile(s)
                    found[s.id] = data
                    self._cache_user(s.id, data, generation=generation)
        return found

    def list_all(self):
        with self._lock:
            generation = self._generation
            if self._directory and self._directory[0] > time.monotonic():
                return [dict(user) for user in self._directory[1]]
        records = [firestore_profile(snap) for snap in self.users.stream()]
        with self._lock:
            if generation == self._generation and len(records) <= self._CACHE_MAX:
                self._directory = (
                    time.monotonic() + 30,
                    [dict(user) for user in records],
                )
        return records

    def save(self, uid, identity=None, changes=None):
        from google.cloud import firestore

        previous = {"handle": None}

        @firestore.transactional
        def reserve(tx):
            doc = self.users.document(uid)
            snap = doc.get(transaction=tx)
            old = firestore_profile(snap) if snap.exists else None
            previous["handle"] = old["handle"] if old else None

            def taken(handle):
                return self.handles.document(handle).get(transaction=tx).exists

            self.guard.check_signup(tx, old, identity)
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
        self._invalidate(uid, previous["handle"])
        return saved

    def _update(self, uid, mutate):
        from google.cloud import firestore

        @firestore.transactional
        def update(tx):
            doc = self.users.document(uid)
            snap = doc.get(transaction=tx)
            if not snap.exists:
                return None
            user = firestore_profile(snap)
            result = mutate(user, tx)
            if result is not None:
                tx.set(doc, user)
            return result

        result = update(self.client.transaction())
        if result is not None:
            self._invalidate(uid)
        return result


def user_store(db, config):
    if os.getenv("VAULT_USE_FIRESTORE") == "1":
        store = FirestoreUsers(config["projectId"] if config else None)
    else:
        store = SQLiteUsers(db)
    store.sign_in(LOCAL)
    return store
