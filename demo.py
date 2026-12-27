"""Build an input form from approved project code and run it in a separate namespace."""

import ast
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path

import models
from importer import ASSETS, ImportProblem

ROOT = Path(__file__).resolve().parent
SLOTS = threading.BoundedSemaphore(2)
# Root container workers share the nobody uid. Keep their temporary files separate in time.
_CONTAINER_SLOT = threading.BoundedSemaphore(1)
SLOT_WAIT_SECONDS = 0.4
_CACHE_LOCK = threading.Lock()
_RUN_CACHE: OrderedDict[str, list[dict]] = OrderedDict()
_RUN_CACHE_MAX = 256
_INFLIGHT: dict[str, tuple[threading.Event, dict]] = {}
_FORM_CACHE: OrderedDict[str, dict] = OrderedDict()
_FORM_CACHE_MAX = 256
_DET_CACHE: OrderedDict[str, bool] = OrderedDict()
_DET_CACHE_MAX = 512
_FP_CACHE: OrderedDict[tuple[str, int], str] = OrderedDict()
_FP_CACHE_MAX = 256


class RunnerBusy(Exception):
    """Raised when all sandbox execution slots remain busy past the short wait window."""


ENV_VAR_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_BLOCKED_ENV_EXACT = frozenset(
    {
        "PATH",
        "PYTHONPATH",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "MPLBACKEND",
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "USER",
        "SHELL",
        "PWD",
    }
)
_BLOCKED_ENV_PREFIXES = (
    "VAULT_",
    "GOOGLE_",
    "FIREBASE_",
    "GCLOUD_",
    "PYTHON",
    "LD_",
)


def is_blocked_env_var(name: str) -> bool:
    """Return True if an environment variable name is security-sensitive and forbidden."""
    if not isinstance(name, str) or not name:
        return True
    upper = name.upper()
    if upper in _BLOCKED_ENV_EXACT:
        return True
    return any(upper.startswith(prefix) for prefix in _BLOCKED_ENV_PREFIXES)


def sanitize_extra_env(extra_env, allowed_names=None) -> dict[str, str]:
    """Validate and filter visitor-supplied API key environment variables."""
    if extra_env is None:
        return {}
    if not isinstance(extra_env, dict):
        raise ImportProblem("Invalid visitor API keys payload.")
    if len(extra_env) > 20:
        raise ImportProblem("Too many API keys supplied.")
    allowed = set(allowed_names) if allowed_names is not None else None
    cleaned: dict[str, str] = {}
    for k, v in extra_env.items():
        if not isinstance(k, str) or not ENV_VAR_NAME_RE.fullmatch(k):
            raise ImportProblem(f"Invalid environment variable name: {str(k)[:40]}")
        if is_blocked_env_var(k):
            raise ImportProblem(f"Environment variable {k} is not permitted.")
        if allowed is not None and k not in allowed:
            continue
        if not isinstance(v, str):
            raise ImportProblem(f"API key value for {k} must be a string.")
        val = v.strip()
        if not val:
            continue
        if len(val) > 512 or any(ord(c) < 32 or ord(c) == 127 for c in val):
            raise ImportProblem(f"Invalid API key value for {k}.")
        cleaned[k] = val
    return cleaned


def _redact_secrets(text: str, secret_values) -> str:
    if not text or not secret_values:
        return text
    out = text
    for val in secret_values:
        if isinstance(val, str) and len(val) >= 6:
            out = out.replace(val, "[redacted]")
    return out


def clear_caches():
    with _CACHE_LOCK:
        _RUN_CACHE.clear()
        _FORM_CACHE.clear()
        _DET_CACHE.clear()
        _FP_CACHE.clear()


def _dir_fingerprint(folder):
    if not folder:
        return ""
    key = (str(folder), models.storage_generation())
    with _CACHE_LOCK:
        cached = _FP_CACHE.get(key)
        if cached is not None:
            _FP_CACHE.move_to_end(key)
            return cached
    if not Path(folder).is_dir():
        fp = ""
    else:
        parts = []
        for p in sorted(Path(folder).rglob("*")):
            if p.is_file() and not p.name.startswith(".dl-"):
                st = p.stat()
                parts.append(f"{p.relative_to(folder)}:{st.st_size}:{st.st_mtime_ns}")
        fp = "|".join(parts)
    with _CACHE_LOCK:
        _FP_CACHE[key] = fp
        _FP_CACHE.move_to_end(key)
        while len(_FP_CACHE) > _FP_CACHE_MAX:
            _FP_CACHE.popitem(last=False)
    return fp


def is_deterministic(blocks):
    """Conservatively classify whether code blocks are safe to cache by input hash."""
    key = hashlib.sha256("\x00".join(blocks).encode("utf-8", "replace")).hexdigest()
    with _CACHE_LOCK:
        hit = _DET_CACHE.get(key)
        if hit is not None:
            _DET_CACHE.move_to_end(key)
            return hit
    result = _classify_deterministic(blocks)
    with _CACHE_LOCK:
        _DET_CACHE[key] = result
        _DET_CACHE.move_to_end(key)
        while len(_DET_CACHE) > _DET_CACHE_MAX:
            _DET_CACHE.popitem(last=False)
    return result


def _classify_deterministic(blocks):
    for src in blocks:
        try:
            tree = ast.parse(re.sub(r"(?m)^[ \t]*[%!].*$", "", src))
        except (SyntaxError, ValueError, RecursionError):
            return False
        uses_random = False
        has_seed = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in ("time", "datetime", "secrets", "uuid"):
                        return False
                    if root == "random":
                        uses_random = True
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                if root in ("time", "datetime", "secrets", "uuid"):
                    return False
                if root == "random":
                    uses_random = True
            elif isinstance(node, ast.Call):
                fn = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
                if fn in ("urandom", "randbytes", "SystemRandom"):
                    return False
                if fn in ("seed", "default_rng", "manual_seed"):
                    has_seed = True
                if fn in (
                    "random",
                    "randint",
                    "randrange",
                    "choice",
                    "shuffle",
                    "uniform",
                    "normal",
                    "randn",
                    "rand",
                ):
                    uses_random = True
        if uses_random and not has_seed:
            return False
    return True


# Names with a natural, safe range get a slider. Other numbers stay editable.
RANGES = {
    "n_clusters": (2, 10, 1, "Number of groups"),
    "n_neighbors": (1, 30, 1, "Neighbors to compare"),
    "colors": (2, 32, 1, "Number of colors"),
    "confidence": (0.05, 0.99, 0.01, "Minimum confidence"),
    "noise": (0, 1, 0.01, "Noise level"),
    "test_size": (0.05, 0.8, 0.05, "Fraction for testing"),
    "max_depth": (1, 30, 1, "Tree depth"),
    "epochs": (1, 100, 1, "Training rounds"),
    "threshold": (0, 255, 1, "Threshold"),
}


def sources(f):
    return (
        [c["source"] for c in f["cells"] if c["kind"] == "code"]
        if "cells" in f
        else [f.get("text", "")]
    )


def detect_missing_models(files, known_paths=()):
    """Find model filenames referenced in code that are not yet bundled or linked."""
    present = {f["path"] for f in files} | {Path(f["path"]).name for f in files}
    for p in known_paths:
        present.add(p)
        present.add(Path(p).name)
    found = []
    for f in files:
        if not f["path"].lower().endswith((".py", ".ipynb")):
            continue
        for src in sources(f):
            try:
                tree = ast.parse(re.sub(r"(?m)^[ \t]*[%!].*$", "", src))
            except (SyntaxError, ValueError, RecursionError):
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Constant) or not isinstance(
                    node.value, str
                ):
                    continue
                val = node.value.strip()
                if (
                    not val
                    or len(val) > 160
                    or val.startswith(("http://", "https://", "/"))
                    or ".." in val
                    or any(c in val for c in ("\n", "\r", "\t", " "))
                ):
                    continue
                if Path(val).suffix.lower() in ASSETS:
                    cleaned = val.lstrip("./")
                    if (
                        cleaned
                        and cleaned not in present
                        and Path(cleaned).name not in present
                        and cleaned not in found
                    ):
                        found.append(cleaned)
    return found[:8]


def form_for(files, entry=None, fallback_example=None, known_models=()):
    cache_key = hashlib.sha256(
        json.dumps(
            {
                "entry": entry,
                "fallback": fallback_example,
                "known": sorted(known_models),
                "files": [
                    (
                        f["path"],
                        f.get("image"),
                        f.get("text"),
                        [
                            c.get("source")
                            for c in f.get("cells", [])
                            if c.get("kind") == "code"
                        ]
                        if "cells" in f
                        else None,
                    )
                    for f in files
                ],
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    with _CACHE_LOCK:
        cached = _FORM_CACHE.get(cache_key)
        if cached is not None:
            _FORM_CACHE.move_to_end(cache_key)
            return json.loads(json.dumps(cached))
    choices = [f for f in files if f["path"].lower().endswith((".py", ".ipynb"))]
    default = next(
        (f for f in choices if Path(f["path"]).name == "demo.py"), choices[0]
    )
    f = next((f for f in choices if f["path"] == entry), default)
    fields = []
    spec = dict(entry=f["path"], fields=fields)

    def add(name, value, kind="variable", **extra):
        if (
            len(fields) >= 10
            or name.startswith("_")
            or any(field["name"] == name for field in fields)
        ):
            return
        label = name.replace("_", " ").strip().capitalize()
        item = dict(name=name, label=label, value=value, kind=kind, **extra)
        if type(value) in (int, float):
            if not abs(value) <= 1e9:
                return
            item["type"] = "number"
            if name.lower() in RANGES:
                lo, hi, step, title = RANGES[name.lower()]
                if lo <= value <= hi and (step < 1 or type(value) == int):
                    item.update(type="range", min=lo, max=hi, step=step, label=title)
        elif isinstance(value, bool):
            item["type"] = "checkbox"
        elif isinstance(value, str) and len(value) <= 600:
            item.setdefault("type", "text")
        else:
            return
        fields.append(item)

    blocks = []
    for source in sources(f):
        try:
            blocks.append(ast.parse(re.sub(r"(?m)^[ \t]*[%!].*$", "", source)))
        except (SyntaxError, ValueError, RecursionError):
            continue
    # An explicit demo function takes priority over inferred notebook inputs.
    funcs = [
        node
        for tree in blocks
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
    ]
    func = next((n for n in funcs if n.name == "demo"), None)
    if (
        not func
        and len(funcs) == 1
        and all(
            isinstance(n, (ast.FunctionDef, ast.Import, ast.ImportFrom, ast.Expr))
            and not isinstance(getattr(n, "value", None), ast.Call)
            for tree in blocks
            for n in tree.body
        )
    ):
        func = funcs[0]
    if func and not func.args.posonlyargs:
        spec["function"] = func.name
        args = func.args.args
        defs = [None] * (len(args) - len(func.args.defaults)) + func.args.defaults
        for arg, val in zip(args, defs):
            typ = getattr(arg.annotation, "id", "")
            name = arg.arg
            if name in ("image", "img", "image_path", "drawing"):
                spec["media"] = "drawing" if name == "drawing" else "image"
                spec["imageArg"] = name
                continue
            if val is None:
                add(
                    name,
                    {"int": 1, "float": 1.0, "bool": False, "str": ""}.get(
                        typ, 1 if name in ("x", "y", "a", "b", "n") else ""
                    ),
                    "argument",
                )
            elif isinstance(val, ast.Constant):
                add(name, val.value, "argument")
        spec["help"] = (ast.get_docstring(func) or "")[:500]
    else:
        for ci, tree in enumerate(blocks):
            for n in tree.body:
                if isinstance(n, (ast.Assign, ast.AnnAssign)):
                    name = getattr(
                        n.targets[0] if isinstance(n, ast.Assign) else n.target,
                        "id",
                        "",
                    )
                    if not name:
                        continue
                    if isinstance(n.value, ast.Constant):
                        v = n.value.value
                        if isinstance(v, str) and (
                            "/" in v or re.search(r"\.\w{1,6}$", v) or len(v) > 180
                        ):
                            continue
                        if name.lower() not in (
                            "seed",
                            "random_state",
                            "device",
                            "path",
                            "filename",
                            "model_name",
                        ):
                            add(name, v)
            for n in ast.walk(tree):
                if not isinstance(n, ast.Call):
                    continue
                method = getattr(n.func, "attr", None)
                if method == "imread" or (
                    method == "open" and getattr(n.func.value, "id", "") == "Image"
                ):
                    spec["media"] = "image"
                    if (
                        n.args
                        and isinstance(n.args[0], ast.Constant)
                        and isinstance(n.args[0].value, str)
                    ):
                        spec.setdefault("imageName", n.args[0].value)
                if isinstance(n.func, ast.Name) and n.func.id == "input":
                    label = getattr(n.args[0], "value", "") if n.args else ""
                    add(
                        f"input_{len(fields) + 1}",
                        "",
                        "prompt",
                        prompt=str(label)[:100].strip(": "),
                    )
                for kw in n.keywords:
                    if kw.arg in RANGES and isinstance(kw.value, ast.Constant):
                        add(kw.arg, kw.value.value, "keyword")
    if spec.get("media") == "image":
        photos = [file for file in files if "image" in file]
        order = [
            spec.get("imageName"),
            "street.png",
            "input.png",
            "input.jpg",
            "cover.png",
        ]
        for photo in sorted(
            photos,
            key=lambda x: (
                order.index(Path(x["path"]).name)
                if Path(x["path"]).name in order
                else 99
            ),
        ):
            spec["example"] = photo["image"]
            break
        if "example" not in spec and fallback_example is not None:
            spec["example"] = str(fallback_example)
    missing = detect_missing_models(files, known_models)
    if missing:
        spec["missingModels"] = missing
    with _CACHE_LOCK:
        _FORM_CACHE[cache_key] = json.loads(json.dumps(spec))
        if len(_FORM_CACHE) > _FORM_CACHE_MAX:
            _FORM_CACHE.popitem(last=False)
    return spec


def sandbox_mode():
    mode = os.getenv("VAULT_SANDBOX", "auto").lower()
    if mode in ("bwrap", "container"):
        return mode
    return "bwrap" if shutil.which("bwrap") else "container"


_AVAIL_CACHE: dict[tuple[str, str], bool] = {}


def available():
    if sys.platform != "linux":
        return False
    run_flag = os.getenv("VAULT_RUN", "1")
    if run_flag != "1":
        return False
    mode = sandbox_mode()
    key = (run_flag, mode)
    hit = _AVAIL_CACHE.get(key)
    if hit is not None:
        return hit
    ok = (ROOT / ".runtime" / "numpy").is_dir() and (
        bool(shutil.which("bwrap")) if mode == "bwrap" else True
    )
    _AVAIL_CACHE[key] = ok
    return ok


def command(asset_dir=None, model_dir=None, extra_env=None):
    clean_extra = sanitize_extra_env(extra_env)
    args = [
        "bwrap",
        "--unshare-all",
        "--unshare-user",
        "--new-session",
        "--die-with-parent",
        "--disable-userns",
        "--cap-drop",
        "ALL",
        "--clearenv",
        "--ro-bind",
        sys.base_prefix,
        "/python",
        "--ro-bind",
        str(ROOT / ".runtime"),
        "/packages",
        "--ro-bind",
        str(ROOT / "worker.py"),
        "/worker.py",
        "--ro-bind",
        "/usr/lib64",
        "/usr/lib64",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--ro-bind",
        "/usr/lib",
        "/usr/lib",
        "--symlink",
        "usr/lib",
        "/lib",
        "--ro-bind-try",
        "/etc/ld.so.cache",
        "/etc/ld.so.cache",
        "--ro-bind-try",
        str(model_dir or (ROOT / ".models")),
        "/models",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--size",
        "134217728",
        "--tmpfs",
        "/tmp",
        "--remount-ro",
        "/",
        "--remount-ro",
        "/dev",
        "--chdir",
        "/tmp",
    ]
    if asset_dir and Path(asset_dir).is_dir():
        idx = args.index("--proc")
        args[idx:idx] = ["--ro-bind", str(asset_dir), "/assets"]
    base_env = dict(
        HOME="/tmp",
        MPLBACKEND="Agg",
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        NUMEXPR_NUM_THREADS="1",
        LANG="C.UTF-8",
        VAULT_MODEL_DIR="/models",
    )
    for key, value in base_env.items():
        args.extend(["--setenv", key, value])
    for key, value in clean_extra.items():
        args.extend(["--setenv", key, value])
    return [*args, "/python/bin/python3", "-ISB", "/worker.py"]


def container_env(asset_dir=None, model_dir=None, work_dir="/tmp", extra_env=None):
    clean_extra = sanitize_extra_env(extra_env)
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(work_dir),
        "TMPDIR": str(work_dir),
        "MPLBACKEND": "Agg",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "LANG": "C.UTF-8",
        "VAULT_PACKAGES_DIR": str(ROOT / ".runtime"),
        "VAULT_WORK_DIR": str(work_dir),
    }
    if asset_dir and Path(asset_dir).is_dir():
        env["VAULT_ASSET_DIR"] = str(asset_dir)
    if model_dir and Path(model_dir).is_dir():
        env["VAULT_MODEL_DIR"] = str(model_dir)
    env.update(clean_extra)
    return env


def stage_files(source, destination):
    """Give the worker read-only copies without opening up the database directory."""
    if not source or not Path(source).is_dir():
        return None
    source = Path(source)
    copied = False
    for path in source.rglob("*"):
        if path.is_symlink() or not path.is_file() or path.name.startswith(".dl-"):
            continue
        target = destination / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        target.chmod(0o444)
        copied = True
    if not copied:
        return None
    # Ensure nobody can always traverse staged directories regardless of process umask.
    for root, dirs, _ in os.walk(destination):
        os.chmod(root, 0o555)
        for d in dirs:
            os.chmod(os.path.join(root, d), 0o555)
    return destination


def run(
    files,
    spec,
    values,
    images,
    photo=None,
    asset_dir=None,
    model_dir=None,
    extra_env=None,
    meta_out=None,
):
    if not available():
        raise ImportProblem("Live runs are disabled on this server.")
    if not isinstance(values, dict):
        raise ImportProblem("Invalid inputs.")
    clean_extra_env = sanitize_extra_env(extra_env)
    params = {}
    for field in spec["fields"]:
        name = field["name"]
        v = values.get(name, field["value"])
        if field["type"] in ("number", "range"):
            if type(v) not in (int, float) or not field.get(
                "min", -1e9
            ) <= v <= field.get("max", 1e9):
                raise ImportProblem("Check the number for " + field["label"] + ".")
            if type(field["value"]) is int and field.get("step", 1) >= 1:
                if isinstance(v, float):
                    if not v.is_integer():
                        raise ImportProblem(
                            "Enter a whole number for " + field["label"] + "."
                        )
                    v = int(v)
        elif type(v) != type(field["value"]) or (isinstance(v, str) and len(v) > 2000):
            raise ImportProblem("Check the value for " + field["label"] + ".")
        params[name] = v

    target = next(f for f in files if f["path"] == spec["entry"])
    blocks = sources(target)
    photo_bytes = photo or images.get(spec.get("example"))
    # Visitor BYOK runs MUST bypass both _RUN_CACHE and _INFLIGHT coalescing.
    cacheable = is_deterministic(blocks) and not clean_extra_env
    run_key = None
    inflight_event = None
    inflight_holder = None
    is_leader = False

    if cacheable:
        h = hashlib.sha256()
        h.update(
            json.dumps(
                {
                    "entry": spec["entry"],
                    "project_dir": str(asset_dir),
                    "params": params,
                    "project": {f["path"]: f["text"] for f in files if "text" in f},
                    "blocks": blocks,
                    "assets": _dir_fingerprint(asset_dir),
                    "models": _dir_fingerprint(model_dir),
                },
                sort_keys=True,
            ).encode()
        )
        if photo_bytes:
            h.update(hashlib.sha256(photo_bytes).digest())
        for f in files:
            if "image" in f and f["image"] in images:
                h.update(f["path"].encode())
                h.update(hashlib.sha256(images[f["image"]]).digest())
        run_key = h.hexdigest()
        with _CACHE_LOCK:
            hit = _RUN_CACHE.get(run_key)
            if hit is not None:
                _RUN_CACHE.move_to_end(run_key)
                if meta_out is not None:
                    meta_out["cached"] = True
                return [dict(item) for item in hit]
            existing = _INFLIGHT.get(run_key)
            if existing is not None:
                inflight_event, inflight_holder = existing
            else:
                inflight_event = threading.Event()
                inflight_holder = {"items": None, "error": None}
                _INFLIGHT[run_key] = (inflight_event, inflight_holder)
                is_leader = True

        if not is_leader:
            if not inflight_event.wait(timeout=30):
                raise ImportProblem(
                    "Timed out waiting for an identical demo run to finish. Please try again."
                )
            if inflight_holder["error"] is not None:
                raise inflight_holder["error"]
            if inflight_holder["items"] is not None:
                if meta_out is not None:
                    meta_out["cached"] = True
                return [dict(item) for item in inflight_holder["items"]]
            raise ImportProblem("The demo runner did not produce a readable result.")

    try:
        container_root = sandbox_mode() == "container" and os.geteuid() == 0
        slots = _CONTAINER_SLOT if container_root else SLOTS
        if not slots.acquire(timeout=SLOT_WAIT_SECONDS):
            if meta_out is not None:
                meta_out["skip_compute"] = True
            raise RunnerBusy(
                "The demo runner is busy with another visitor right now. Your inputs are saved — try again in a few seconds."
            )
        try:

            def encode(raw):
                return base64.b64encode(raw).decode() if raw else None

            project = {f["path"]: f["text"] for f in files if "text" in f}
            media = {
                f["path"]: encode(images[f["image"]])
                for f in files
                if "image" in f and f["image"] in images
            }
            payload = dict(
                project=project,
                media=media,
                spec=spec,
                params=params,
                blocks=blocks,
                notebook="cells" in target,
                photo=encode(photo_bytes),
            )
            with (
                tempfile.TemporaryFile() as out,
                tempfile.TemporaryDirectory(prefix="vault-run-") as work_dir,
            ):
                try:
                    privileges = {}
                    if sandbox_mode() == "bwrap":
                        cmd = command(
                            asset_dir=asset_dir,
                            model_dir=model_dir,
                            extra_env=clean_extra_env or None,
                        )
                        proc_env = {"PATH": "/usr/bin:/bin"}
                        cwd = None
                    else:
                        cmd = [sys.executable, "-ISB", str(ROOT / "worker.py")]
                        if container_root:
                            privileges = dict(
                                user="nobody", group=65534, extra_groups=[]
                            )
                            work = Path(work_dir)
                            asset_dir = stage_files(asset_dir, work / "assets")
                            model_dir = stage_files(model_dir, work / "models")
                            work.chmod(0o777)
                        proc_env = container_env(
                            asset_dir,
                            model_dir,
                            work_dir,
                            extra_env=clean_extra_env or None,
                        )
                        cwd = work_dir
                    result = subprocess.run(
                        cmd,
                        input=json.dumps(payload).encode(),
                        stdout=out,
                        stderr=subprocess.DEVNULL,
                        env=proc_env,
                        cwd=cwd,
                        timeout=24,
                        **privileges,
                    )
                except subprocess.TimeoutExpired:
                    raise ImportProblem(
                        "This project exceeded the 24 second limit. Try a smaller input."
                    ) from None
                if result.returncode or out.tell() > 8 * 1024 * 1024:
                    raise ImportProblem(
                        "The isolated run stopped. Check the runtime and project size."
                    )
                out.seek(0)
                try:
                    report = json.load(out)
                    if not isinstance(report, dict):
                        raise ValueError
                    secret_vals = list(clean_extra_env.values())
                    if isinstance(report.get("error"), str):
                        err_msg = _redact_secrets(report["error"][:350], secret_vals)
                        raise ImportProblem(err_msg)
                    items = report["items"]
                    if not isinstance(items, list):
                        raise ValueError
                    cleaned = [
                        {"text": _redact_secrets(o["text"][:10000], secret_vals)}
                        if isinstance(o.get("text"), str)
                        else {"png": o["png"]}
                        for o in items[:16]
                        if isinstance(o, dict)
                        and (
                            isinstance(o.get("text"), str)
                            or isinstance(o.get("png"), str)
                        )
                    ]
                    if run_key is not None and not clean_extra_env:
                        with _CACHE_LOCK:
                            _RUN_CACHE[run_key] = [dict(item) for item in cleaned]
                            if len(_RUN_CACHE) > _RUN_CACHE_MAX:
                                _RUN_CACHE.popitem(last=False)
                        if is_leader and inflight_holder is not None:
                            inflight_holder["items"] = [dict(item) for item in cleaned]
                    if meta_out is not None:
                        meta_out["cached"] = False
                    return cleaned
                except (KeyError, ValueError, RecursionError) as e:
                    if isinstance(e, ImportProblem):
                        raise
                    raise ImportProblem(
                        "This run did not produce a readable result."
                    ) from None
        finally:
            slots.release()
    except BaseException as exc:
        if is_leader and inflight_holder is not None:
            inflight_holder["error"] = exc
        raise
    finally:
        if is_leader and inflight_event is not None:
            with _CACHE_LOCK:
                _INFLIGHT.pop(run_key, None)
            inflight_event.set()
