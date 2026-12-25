"""On-demand external model downloader with SSRF protection and LRU disk cache."""

import hashlib
import ipaddress
import os
import re
import shutil
import socket
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, quote, urljoin, urlsplit

import httpx

from importer import ImportProblem

MAX_MODEL_BYTES = int(os.getenv("VAULT_MAX_MODEL_MB", "500")) * 1024 * 1024
CACHE_LIMIT_BYTES = int(os.getenv("VAULT_MODEL_CACHE_MB", "2048")) * 1024 * 1024
MAX_MODELS_PER_PROJECT = 5
MODEL_EXTS = {
    ".onnx",
    ".pt",
    ".pth",
    ".safetensors",
    ".joblib",
    ".pkl",
    ".h5",
    ".keras",
    ".npy",
    ".npz",
    ".bin",
    ".weights",
    ".cfg",
    ".names",
    ".pb",
    ".tflite",
}

_locks_guard = threading.Lock()
_project_locks: dict[str, threading.Lock] = {}
_in_progress: set[tuple[str, str]] = set()
_storage_gen = 0


def storage_generation() -> int:
    with _locks_guard:
        return _storage_gen


def bump_storage_generation() -> None:
    global _storage_gen
    with _locks_guard:
        _storage_gen += 1


def _lock_for(pid: str) -> threading.Lock:
    with _locks_guard:
        lock = _project_locks.get(pid)
        if lock is None:
            lock = threading.Lock()
            _project_locks[pid] = lock
        return lock


def clean_relpath(name: str) -> str:
    if not isinstance(name, str):
        raise ImportProblem("Enter a valid model filename.")
    raw = name.strip().replace("\\", "/")
    p = PurePosixPath(raw)
    if (
        not raw
        or p.is_absolute()
        or ".." in p.parts
        or not p.name
        or len(raw) > 200
        or any(ord(c) < 32 for c in raw)
        or any(part.startswith(".") for part in p.parts)
    ):
        raise ImportProblem(
            "Use a safe relative path for the model filename (e.g. model.onnx)."
        )
    return str(p)


def normalize_model_url(link: str) -> tuple[str, str]:
    """Normalize Google Drive, Hugging Face, GitHub, or generic HTTPS model links.

    Returns (download_url, display_host).
    """
    if not isinstance(link, str) or len(link.strip()) > 2000:
        raise ImportProblem("Enter a valid public HTTPS model URL.")
    raw = link.strip()
    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise ImportProblem("Invalid model URL.") from exc
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
    ):
        raise ImportProblem("Use a public HTTPS URL without embedded credentials.")
    if any(c in raw for c in ("\n", "\r", "\x00")):
        raise ImportProblem("Invalid characters in model URL.")
    host = parts.hostname.lower()
    path = parts.path

    # Google Drive share links -> direct download with virus-scan bypass confirm=t
    if host in ("drive.google.com", "drive.usercontent.google.com"):
        file_id = ""
        m = re.match(r"^/file/d/([\w-]+)", path)
        if m:
            file_id = m.group(1)
        else:
            qs = parse_qs(parts.query)
            file_id = qs.get("id", [""])[0]
        if not file_id or not re.fullmatch(r"[\w-]+", file_id):
            raise ImportProblem(
                "Paste a Google Drive file link (e.g. https://drive.google.com/file/d/<id>/view)."
            )
        rk = parse_qs(parts.query).get("resourcekey", [""])[0]
        url = (
            "https://drive.usercontent.google.com/download?export=download&confirm=t&id="
            + quote(file_id)
            + ("&resourcekey=" + quote(rk) if rk else "")
        )
        return url, "drive.google.com"

    # Hugging Face blob -> resolve
    if host == "huggingface.co" and "/blob/" in path:
        fixed = parts._replace(path=path.replace("/blob/", "/resolve/", 1)).geturl()
        return fixed, "huggingface.co"

    # GitHub blob -> raw.githubusercontent.com
    if host == "github.com" and "/blob/" in path:
        raw_path = re.sub(r"^(/[^/]+/[^/]+)/blob/", r"\1/", path)
        return "https://raw.githubusercontent.com" + raw_path, "github.com"

    return raw, host


def validate_models_config(items) -> list[dict]:
    if not isinstance(items, list) or len(items) > MAX_MODELS_PER_PROJECT:
        raise ImportProblem(
            f"Attach up to {MAX_MODELS_PER_PROJECT} external model links."
        )
    out = []
    seen = set()
    for entry in items:
        if not isinstance(entry, dict):
            raise ImportProblem("Each model entry must include a filename and URL.")
        rel = clean_relpath(entry.get("path", ""))
        if rel in seen:
            raise ImportProblem(f"Duplicate model path: {rel}")
        seen.add(rel)
        url, host = normalize_model_url(entry.get("url", ""))
        out.append({"path": rel, "url": url, "host": host})
    return out


def _is_public_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def assert_public_url(url: str) -> None:
    """Resolve hostname and reject private, loopback, or cloud-metadata IP ranges."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ImportProblem("Model downloads require public HTTPS URLs.")
    host = parts.hostname.lower()
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        raise ImportProblem("Private or local network URLs are not allowed.")
    try:
        infos = socket.getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ImportProblem(f"Could not resolve model host {host}.") from exc
    if not infos:
        raise ImportProblem(f"Could not resolve model host {host}.")
    for info in infos:
        addr = info[4][0]
        if not _is_public_ip(addr):
            raise ImportProblem("Model URL points to a restricted network address.")


def cache_root(data: Path) -> Path:
    root = data / "models"
    root.mkdir(parents=True, exist_ok=True)
    return root


def project_model_dir(data: Path, pid: str) -> Path:
    return cache_root(data) / pid


def cached_file(data: Path, pid: str, relpath: str) -> Path:
    root = project_model_dir(data, pid).resolve()
    target = (root / relpath).resolve()
    if root != target and root not in target.parents:
        raise ImportProblem("Invalid model path.")
    return target


def status_for(data: Path, pid: str, configs: list[dict]) -> list[dict]:
    with _locks_guard:
        active = set(_in_progress)
    items = []
    for cfg in configs or []:
        rel = cfg["path"]
        f = cached_file(data, pid, rel)
        exists = f.is_file()
        items.append(
            {
                "path": rel,
                "host": cfg.get("host") or urlsplit(cfg["url"]).hostname or "",
                "cached": exists,
                "sizeBytes": f.stat().st_size if exists else 0,
                "downloading": (pid, rel) in active,
            }
        )
    return items


def all_cached(data: Path, pid: str, configs: list[dict]) -> bool:
    return all(cached_file(data, pid, cfg["path"]).is_file() for cfg in (configs or []))


def touch_cached(data: Path, pid: str, configs: list[dict]) -> None:
    now = time.time()
    for cfg in configs or []:
        f = cached_file(data, pid, cfg["path"])
        if f.is_file():
            try:
                os.utime(f, (now, now))
            except OSError:
                pass


def evict_lru(data: Path, protect_pid: str = "") -> None:
    """Keep total cached model size under CACHE_LIMIT_BYTES by removing least-recently-used files."""
    root = cache_root(data)
    files = []
    total = 0
    for f in root.rglob("*"):
        if not f.is_file() or f.name.startswith(".dl-"):
            continue
        try:
            st = f.stat()
        except OSError:
            continue
        total += st.st_size
        pid = f.relative_to(root).parts[0] if f != root else ""
        files.append((st.st_mtime, st.st_size, pid, f))
    if total <= CACHE_LIMIT_BYTES:
        return
    files.sort(key=lambda item: item[0])
    for _, size, pid, f in files:
        if total <= CACHE_LIMIT_BYTES:
            break
        if pid == protect_pid:
            continue
        try:
            f.unlink()
            total -= size
        except OSError:
            pass


def _download_one(data: Path, pid: str, cfg: dict) -> dict:
    rel = cfg["path"]
    dest = cached_file(data, pid, rel)
    if dest.is_file():
        touch_cached(data, pid, [cfg])
        return {"path": rel, "cached": True, "sizeBytes": dest.stat().st_size}

    dest.parent.mkdir(parents=True, exist_ok=True)
    url = cfg["url"]
    with _locks_guard:
        _in_progress.add((pid, rel))
    tmp_path = None
    try:
        with httpx.Client(timeout=httpx.Timeout(20.0, read=120.0)) as client:
            for _ in range(6):
                assert_public_url(url)
                with client.stream(
                    "GET",
                    url,
                    follow_redirects=False,
                    headers={"User-Agent": "Vault-Model-Fetcher/1.0"},
                ) as response:
                    if response.is_redirect and "location" in response.headers:
                        url = urljoin(url, response.headers["location"])
                        continue
                    response.raise_for_status()
                    ctype = response.headers.get("content-type", "").lower()
                    if "text/html" in ctype:
                        raise ImportProblem(
                            f"Could not download {rel}: the link returned a web page instead of a file. Make sure the link is publicly shared."
                        )
                    length = response.headers.get("content-length")
                    if length and length.isdigit() and int(length) > MAX_MODEL_BYTES:
                        raise ImportProblem(
                            f"{rel} exceeds the {MAX_MODEL_BYTES // (1024 * 1024)} MB per-model limit."
                        )
                    fd, tmp_name = tempfile.mkstemp(prefix=".dl-", dir=dest.parent)
                    tmp_path = Path(tmp_name)
                    size = 0
                    digest = hashlib.sha256()
                    with os.fdopen(fd, "wb") as handle:
                        for chunk in response.iter_bytes(262144):
                            size += len(chunk)
                            if size > MAX_MODEL_BYTES:
                                raise ImportProblem(
                                    f"{rel} exceeds the {MAX_MODEL_BYTES // (1024 * 1024)} MB per-model limit."
                                )
                            digest.update(chunk)
                            handle.write(chunk)
                    if size == 0:
                        raise ImportProblem(f"Downloaded {rel} was empty.")
                    os.replace(tmp_path, dest)
                    tmp_path = None
                    evict_lru(data, protect_pid=pid)
                    bump_storage_generation()
                    return {
                        "path": rel,
                        "cached": True,
                        "sizeBytes": size,
                        "sha256": digest.hexdigest(),
                    }
            raise ImportProblem(f"Too many redirects while downloading {rel}.")
    except httpx.HTTPStatusError as exc:
        raise ImportProblem(
            f"Could not download {rel} (HTTP {exc.response.status_code}). Check that the link is public."
        ) from None
    except httpx.HTTPError:
        raise ImportProblem(
            f"Network error while downloading {rel}. Check the link and try again."
        ) from None
    finally:
        with _locks_guard:
            _in_progress.discard((pid, rel))
        if tmp_path and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def ensure_models(data: Path, pid: str, configs: list[dict]) -> list[dict]:
    """Download all uncached external models for a project under a per-project lock."""
    with _lock_for(pid):
        for cfg in configs or []:
            _download_one(data, pid, cfg)
    return status_for(data, pid, configs)


def clear_project_storage(data: Path, pid: str) -> None:
    for folder in (data / "models" / pid, data / "assets" / pid):
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)
    with _locks_guard:
        _project_locks.pop(pid, None)
    bump_storage_generation()
