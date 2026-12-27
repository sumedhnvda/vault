"""Static Demo Doctor diagnostics, Pyodide browser eligibility, and revision identity guard.

Pure stdlib, zero-network, zero-AI-cost, deterministic analysis built to align
with Vault's importer/demo/worker data structures.
"""

from __future__ import annotations

import ast
import functools
import hashlib
import json
import re
import sys
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parent

# Mirror importer.SKIP and importer.ASSETS without importing heavy runtime deps (httpx/PIL).
SKIP_DIRS = frozenset(
    {
        ".git",
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        "__MACOSX",
        "dist",
        "build",
    }
)

WEIGHT_EXTS = frozenset(
    {
        ".pt",
        ".pth",
        ".onnx",
        ".h5",
        ".keras",
        ".pkl",
        ".joblib",
        ".safetensors",
        ".weights",
        ".pb",
        ".tflite",
    }
)

BINARY_MODEL_EXTS = WEIGHT_EXTS | frozenset({".bin", ".npy", ".npz"})
MAX_BROWSER_BINARY_BYTES = 10 * 1024 * 1024  # 10 MB

# Pip distribution name (lowercase, hyphen-normalized) -> top-level import names.
DIST_TO_IMPORTS: dict[str, tuple[str, ...]] = {
    "scikit-learn": ("sklearn",),
    "pillow": ("PIL",),
    "opencv-python": ("cv2",),
    "opencv-python-headless": ("cv2",),
    "opencv-contrib-python": ("cv2",),
    "opencv-contrib-python-headless": ("cv2",),
    "pyyaml": ("yaml",),
    "beautifulsoup4": ("bs4",),
    "python-dateutil": ("dateutil",),
    "typing-extensions": ("typing_extensions",),
    "fonttools": ("fontTools",),
    "matplotlib": ("matplotlib", "pylab", "mpl_toolkits"),
    "scikit-image": ("skimage",),
    "setuptools": ("setuptools", "pkg_resources"),
    "python-dotenv": ("dotenv",),
    "pymupdf": ("fitz",),
    "pycryptodome": ("Crypto",),
    "pycryptodomex": ("Cryptodome",),
    "huggingface-hub": ("huggingface_hub",),
    "google-genai": ("google",),
    "google-generativeai": ("google",),
}

# Strict verified Pyodide package allowlist: top-level import name -> exact Pyodide package name.
PYODIDE_IMPORT_TO_PKG: dict[str, str] = {
    "numpy": "numpy",
    "scipy": "scipy",
    "sklearn": "scikit-learn",
    "pandas": "pandas",
    "matplotlib": "matplotlib",
    "pylab": "matplotlib",
    "mpl_toolkits": "matplotlib",
    "PIL": "pillow",
    "sympy": "sympy",
    "networkx": "networkx",
    "nltk": "nltk",
    "statsmodels": "statsmodels",
    "mpmath": "mpmath",
    "yaml": "pyyaml",
    "bs4": "beautifulsoup4",
    "joblib": "joblib",
    "cloudpickle": "cloudpickle",
    "dateutil": "python-dateutil",
    "packaging": "packaging",
    "pyparsing": "pyparsing",
    "jinja2": "jinja2",
    "markupsafe": "markupsafe",
    "cycler": "cycler",
    "kiwisolver": "kiwisolver",
    "contourpy": "contourpy",
    "fontTools": "fonttools",
    "tzdata": "tzdata",
}

# Modules that require the server sandbox (native ML, OS/process, networking, external SDKs).
SERVER_ONLY_IMPORTS: dict[str, str] = {
    "torch": "Uses PyTorch native runtime",
    "torchvision": "Uses Torchvision native runtime",
    "torchaudio": "Uses Torchaudio native runtime",
    "tensorflow": "Uses TensorFlow native runtime",
    "keras": "Uses Keras native runtime",
    "cv2": "Uses OpenCV native binary extension",
    "ultralytics": "Uses Ultralytics YOLO native runtime",
    "onnxruntime": "Uses ONNX Runtime native extension",
    "onnx": "Uses ONNX binary model tooling",
    "transformers": "Uses Hugging Face Transformers native/model runtime",
    "xgboost": "Uses XGBoost native C++ extension",
    "lightgbm": "Uses LightGBM native C++ extension",
    "catboost": "Uses CatBoost native C++ extension",
    "jax": "Uses JAX native XLA runtime",
    "spacy": "Uses spaCy native extension",
    "subprocess": "Spawns OS subprocesses",
    "multiprocessing": "Uses OS multiprocessing",
    "ctypes": "Uses native C FFI (ctypes)",
    "socket": "Uses low-level network sockets",
    "requests": "Makes outbound HTTP requests (requests)",
    "httpx": "Makes outbound HTTP requests (httpx)",
    "urllib3": "Makes outbound HTTP requests (urllib3)",
    "aiohttp": "Makes outbound HTTP requests (aiohttp)",
    "openai": "Uses OpenAI API SDK",
    "anthropic": "Uses Anthropic API SDK",
    "google": "Uses Google SDK / Colab runtime",
    "groq": "Uses Groq API SDK",
    "cohere": "Uses Cohere API SDK",
    "mistralai": "Uses Mistral API SDK",
    "huggingface_hub": "Uses Hugging Face Hub API SDK",
    "together": "Uses Together AI SDK",
    "replicate": "Uses Replicate API SDK",
    "pinecone": "Uses Pinecone API SDK",
    "tavily": "Uses Tavily API SDK",
    "pty": "Uses OS pseudo-terminals",
    "fcntl": "Uses OS file-descriptor controls",
    "resource": "Uses OS process resource limits",
    "paramiko": "Uses SSH networking",
}

# SDK module prefix -> (env_var, label, provider, hint_url)
API_SDK_REGISTRY: dict[str, tuple[str, str, str, str]] = {
    "openai": (
        "OPENAI_API_KEY",
        "OpenAI API Key",
        "OpenAI",
        "https://platform.openai.com/api-keys",
    ),
    "anthropic": (
        "ANTHROPIC_API_KEY",
        "Anthropic API Key",
        "Anthropic",
        "https://console.anthropic.com/settings/keys",
    ),
    "google.genai": (
        "GEMINI_API_KEY",
        "Google Gemini API Key",
        "Google Gemini",
        "https://aistudio.google.com/apikey",
    ),
    "google.generativeai": (
        "GEMINI_API_KEY",
        "Google Gemini API Key",
        "Google Gemini",
        "https://aistudio.google.com/apikey",
    ),
    "groq": (
        "GROQ_API_KEY",
        "Groq API Key",
        "Groq",
        "https://console.groq.com/keys",
    ),
    "cohere": (
        "COHERE_API_KEY",
        "Cohere API Key",
        "Cohere",
        "https://dashboard.cohere.com/api-keys",
    ),
    "mistralai": (
        "MISTRAL_API_KEY",
        "Mistral API Key",
        "Mistral AI",
        "https://console.mistral.ai/api-keys",
    ),
    "huggingface_hub": (
        "HF_TOKEN",
        "Hugging Face Token",
        "Hugging Face",
        "https://huggingface.co/settings/tokens",
    ),
    "together": (
        "TOGETHER_API_KEY",
        "Together AI API Key",
        "Together AI",
        "https://api.together.xyz/settings/api-keys",
    ),
    "replicate": (
        "REPLICATE_API_TOKEN",
        "Replicate API Token",
        "Replicate",
        "https://replicate.com/account/api-tokens",
    ),
    "pinecone": (
        "PINECONE_API_KEY",
        "Pinecone API Key",
        "Pinecone",
        "https://app.pinecone.io/",
    ),
    "tavily": (
        "TAVILY_API_KEY",
        "Tavily API Key",
        "Tavily",
        "https://app.tavily.com/home",
    ),
}

# Known env vars -> (label, provider, hint_url)
API_ENV_REGISTRY: dict[str, tuple[str, str, str]] = {
    "OPENAI_API_KEY": (
        "OpenAI API Key",
        "OpenAI",
        "https://platform.openai.com/api-keys",
    ),
    "ANTHROPIC_API_KEY": (
        "Anthropic API Key",
        "Anthropic",
        "https://console.anthropic.com/settings/keys",
    ),
    "GEMINI_API_KEY": (
        "Google Gemini API Key",
        "Google Gemini",
        "https://aistudio.google.com/apikey",
    ),
    "GOOGLE_API_KEY": (
        "Google AI API Key",
        "Google",
        "https://aistudio.google.com/apikey",
    ),
    "GROQ_API_KEY": (
        "Groq API Key",
        "Groq",
        "https://console.groq.com/keys",
    ),
    "COHERE_API_KEY": (
        "Cohere API Key",
        "Cohere",
        "https://dashboard.cohere.com/api-keys",
    ),
    "MISTRAL_API_KEY": (
        "Mistral API Key",
        "Mistral AI",
        "https://console.mistral.ai/api-keys",
    ),
    "HF_TOKEN": (
        "Hugging Face Token",
        "Hugging Face",
        "https://huggingface.co/settings/tokens",
    ),
    "HUGGINGFACE_TOKEN": (
        "Hugging Face Token",
        "Hugging Face",
        "https://huggingface.co/settings/tokens",
    ),
    "HUGGINGFACE_HUB_TOKEN": (
        "Hugging Face Token",
        "Hugging Face",
        "https://huggingface.co/settings/tokens",
    ),
    "HUGGING_FACE_HUB_TOKEN": (
        "Hugging Face Token",
        "Hugging Face",
        "https://huggingface.co/settings/tokens",
    ),
    "TOGETHER_API_KEY": (
        "Together AI API Key",
        "Together AI",
        "https://api.together.xyz/settings/api-keys",
    ),
    "REPLICATE_API_TOKEN": (
        "Replicate API Token",
        "Replicate",
        "https://replicate.com/account/api-tokens",
    ),
    "PINECONE_API_KEY": (
        "Pinecone API Key",
        "Pinecone",
        "https://app.pinecone.io/",
    ),
    "TAVILY_API_KEY": (
        "Tavily API Key",
        "Tavily",
        "https://app.tavily.com/home",
    ),
    "DEEPSEEK_API_KEY": (
        "DeepSeek API Key",
        "DeepSeek",
        "https://platform.deepseek.com/api_keys",
    ),
    "OPENROUTER_API_KEY": (
        "OpenRouter API Key",
        "OpenRouter",
        "https://openrouter.ai/keys",
    ),
    "PERPLEXITY_API_KEY": (
        "Perplexity API Key",
        "Perplexity",
        "https://www.perplexity.ai/settings/api",
    ),
    "XAI_API_KEY": (
        "xAI API Key",
        "xAI",
        "https://console.x.ai/",
    ),
    "ELEVENLABS_API_KEY": (
        "ElevenLabs API Key",
        "ElevenLabs",
        "https://elevenlabs.io/app/settings/api-keys",
    ),
    "STABILITY_API_KEY": (
        "Stability AI API Key",
        "Stability AI",
        "https://platform.stability.ai/account/keys",
    ),
    "FIREWORKS_API_KEY": (
        "Fireworks AI API Key",
        "Fireworks AI",
        "https://fireworks.ai/account/api-keys",
    ),
}

_API_ENV_RE = re.compile(
    r"^[A-Z][A-Z0-9_]*(?:_API_KEY|_ACCESS_KEY|_SECRET_KEY|_KEY|_API_TOKEN|_ACCESS_TOKEN|_AUTH_TOKEN|_TOKEN)$"
    r"|^(?:API_KEY|API_TOKEN|ACCESS_TOKEN|AUTH_TOKEN|HF_TOKEN)$"
)

_IGNORED_ENV_VARS = frozenset(
    {
        "VAULT_ADMIN_KEY",
        "VAULT_SESSION_SECRET",
        "PRIMARY_KEY",
        "CACHE_KEY",
        "SORT_KEY",
        "HASH_KEY",
        "FOREIGN_KEY",
        "PUBLIC_KEY",
    }
)

_NON_PYTHON_CELL_MAGIC_RE = re.compile(
    r"^\s*%%(?:bash|sh|shell|html|javascript|js|latex|markdown|svg|perl|ruby|script|cmd|powershell)\b",
    re.IGNORECASE,
)

_MAGIC_LINE_RE = re.compile(r"(?m)^[ \t]*[%!].*$")

_CONTROL_RANGES = frozenset(
    {
        "n_clusters",
        "n_neighbors",
        "colors",
        "confidence",
        "noise",
        "test_size",
        "max_depth",
        "epochs",
        "threshold",
    }
)

_STDLIB_MODULES: frozenset[str] = frozenset(sys.stdlib_module_names) | frozenset(
    {"__future__", "builtins"}
)

_BLOCKED_OS_CALLS = frozenset(
    {
        "system",
        "popen",
        "fork",
        "forkpty",
        "execv",
        "execve",
        "execl",
        "execlp",
        "execvp",
        "execvpe",
        "spawnl",
        "spawnv",
        "spawnve",
        "kill",
        "killpg",
    }
)

_HOST_FS_PREFIXES = ("/content/", "/mnt/", "/etc/", "/var/", "/proc/", "/sys/", "/usr/")

# Trivial names excluded from revision identity symbols.
TRIVIAL_SYMBOLS = frozenset(
    {
        "x",
        "y",
        "z",
        "i",
        "j",
        "k",
        "n",
        "m",
        "a",
        "b",
        "c",
        "d",
        "f",
        "g",
        "h",
        "p",
        "q",
        "r",
        "s",
        "t",
        "u",
        "v",
        "w",
        "df",
        "res",
        "ret",
        "out",
        "ans",
        "val",
        "tmp",
        "temp",
        "data",
        "main",
        "demo",
        "run",
        "app",
        "fig",
        "ax",
        "plt",
        "np",
        "pd",
        "nn",
        "tf",
        "cv",
        "img",
        "image",
        "model",
        "clf",
        "result",
        "results",
        "output",
        "outputs",
        "input",
        "inputs",
        "args",
        "kwargs",
        "self",
        "cls",
        "path",
        "file",
        "filename",
        "config",
        "params",
        "device",
        "seed",
        "epochs",
        "lr",
        "batch_size",
        "loss",
        "acc",
        "score",
        "scores",
        "pred",
        "preds",
        "label",
        "labels",
        "text",
        "prompt",
        "client",
        "response",
        "__name__",
        "__all__",
        "__version__",
        "__file__",
    }
)

GENERIC_FILENAMES = frozenset(
    {
        "app.py",
        "main.py",
        "demo.py",
        "run.py",
        "script.py",
        "model.py",
        "train.py",
        "index.py",
        "notebook.ipynb",
        "untitled.ipynb",
    }
)

_IMPORT_ALTERNATIVES: dict[str, str] = {
    "seaborn": "Use matplotlib directly or bundle pure-Python plotting helpers.",
    "plotly": "Use matplotlib figures, which render natively in Vault.",
    "tensorflow": "Convert the model to PyTorch (CPU) or ONNX, or bundle inference weights.",
    "keras": "Convert the model to PyTorch (CPU) or ONNX for Vault's runtime.",
    "ultralytics": "Export your YOLO model to ONNX and run inference with OpenCV DNN or PyTorch.",
    "transformers": "Export the model or call a hosted inference API with BYOK.",
    "xgboost": "Use scikit-learn's HistGradientBoostingClassifier/Regressor or GradientBoosting.",
    "lightgbm": "Use scikit-learn's HistGradientBoostingClassifier/Regressor.",
    "catboost": "Use scikit-learn's HistGradientBoostingClassifier/Regressor.",
    "IPython": "Use print() or return values/figures directly instead of IPython.display.",
}


def _normalize_path(raw: str) -> str:
    cleaned = str(raw or "").strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    p = PurePosixPath(cleaned)
    return str(p) if cleaned else ""


def _is_hidden_or_skipped(path: str) -> bool:
    if not path:
        return True
    p = PurePosixPath(path)
    return any(part.startswith(".") or part in SKIP_DIRS for part in p.parts)


def _strip_magics(src: str) -> str:
    if not src:
        return ""
    if _NON_PYTHON_CELL_MAGIC_RE.match(src):
        return ""
    return _MAGIC_LINE_RE.sub("", src)


def _join_cell_source(val: Any) -> str:
    if isinstance(val, list) and all(isinstance(x, str) for x in val):
        return "".join(val)
    return val if isinstance(val, str) else ""


def _extract_ipynb_code_cells(raw_text: str) -> list[str]:
    try:
        obj = json.loads(raw_text)
    except (ValueError, TypeError):
        return []
    if not isinstance(obj, dict) or not isinstance(obj.get("cells"), list):
        return []
    out: list[str] = []
    for cell in obj["cells"]:
        if not isinstance(cell, dict):
            continue
        kind = cell.get("kind") or cell.get("cell_type")
        if kind == "code":
            out.append(_join_cell_source(cell.get("source", "")))
    return out


def _normalize_files(files: Any) -> list[dict[str, Any]]:
    """Accept list[{'path', 'content'|'text'|'cells'}] or {path: content} mapping."""
    if not files:
        return []
    entries: list[dict[str, Any]] = []
    if isinstance(files, dict):
        for path, val in files.items():
            norm = _normalize_path(path)
            if not norm:
                continue
            item: dict[str, Any] = {"path": norm}
            if isinstance(val, dict) and "cells" in val:
                item["cells"] = val["cells"]
            elif isinstance(val, bytes):
                item["sizeBytes"] = len(val)
                try:
                    item["content"] = val.decode("utf-8-sig")
                except UnicodeDecodeError:
                    item["binary"] = True
            else:
                item["content"] = str(val) if val is not None else ""
                item["sizeBytes"] = len(item["content"].encode("utf-8", "replace"))
            entries.append(item)
        return entries

    for raw in files:
        if not isinstance(raw, dict):
            continue
        norm = _normalize_path(raw.get("path", ""))
        if not norm:
            continue
        item = dict(raw)
        item["path"] = norm
        if "content" not in item and "text" in item and isinstance(item["text"], str):
            item["content"] = item["text"]
        if "sizeBytes" not in item:
            if isinstance(item.get("size"), int):
                item["sizeBytes"] = item["size"]
            elif isinstance(item.get("content"), bytes):
                item["sizeBytes"] = len(item["content"])
            elif isinstance(item.get("content"), str):
                item["sizeBytes"] = len(item["content"].encode("utf-8", "replace"))
        entries.append(item)
    return entries


def _extract_code_blocks(
    norm_files: list[dict[str, Any]], blocks: list[str] | None = None
) -> list[tuple[str, str]]:
    """Return list of (file_path, python_source) pairs."""
    if blocks is not None:
        primary = next(
            (
                f["path"]
                for f in norm_files
                if f["path"].lower().endswith((".py", ".ipynb"))
            ),
            norm_files[0]["path"] if norm_files else "script.py",
        )
        return [(primary, str(b)) for b in blocks if isinstance(b, str)]

    out: list[tuple[str, str]] = []
    for f in norm_files:
        path = f["path"]
        lower = path.lower()
        if lower.endswith(".py"):
            src = f.get("content")
            if isinstance(src, bytes):
                try:
                    src = src.decode("utf-8-sig")
                except UnicodeDecodeError:
                    continue
            if isinstance(src, str):
                out.append((path, src))
        elif lower.endswith(".ipynb"):
            if isinstance(f.get("cells"), list):
                for cell in f["cells"]:
                    if not isinstance(cell, dict):
                        continue
                    kind = cell.get("kind") or cell.get("cell_type")
                    if kind == "code":
                        out.append((path, _join_cell_source(cell.get("source", ""))))
            else:
                raw = f.get("content")
                if isinstance(raw, bytes):
                    try:
                        raw = raw.decode("utf-8-sig")
                    except UnicodeDecodeError:
                        raw = ""
                if isinstance(raw, str):
                    for cell_src in _extract_ipynb_code_cells(raw):
                        out.append((path, cell_src))
    return out


def _local_module_names(norm_files: list[dict[str, Any]]) -> set[str]:
    names: set[str] = set()
    for f in norm_files:
        path = f["path"]
        p = PurePosixPath(path)
        if p.suffix.lower() == ".py":
            if p.stem and p.stem != "__init__":
                names.add(p.stem)
            if len(p.parts) > 1:
                names.add(p.parts[0])
                # Also allow importing sibling modules when nested in the same folder
                for part in p.parts[:-1]:
                    if part and not part.startswith("."):
                        names.add(part)
    return names


def _dist_name_to_imports(dist: str) -> set[str]:
    name = dist.strip()
    if not name or name.startswith(("-", "#")):
        return set()
    # Strip version specifiers / extras / environment markers
    base = re.split(r"[=<>!~;\[\s@]", name, maxsplit=1)[0].strip()
    if not base:
        return set()
    key = base.lower().replace("_", "-")
    if key in DIST_TO_IMPORTS:
        return set(DIST_TO_IMPORTS[key])
    return {base, base.replace("-", "_"), key.replace("-", "_")}


@functools.lru_cache(maxsize=4)
def _load_runtime_manifest(req_path_str: str) -> frozenset[str]:
    req_path = Path(req_path_str)
    imports: set[str] = set()
    if req_path.is_file():
        for line in req_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith(("#", "-")):
                continue
            imports.update(_dist_name_to_imports(line))
    return frozenset(imports)


def _resolve_runtime_imports(runtime_packages: Any) -> set[str]:
    if runtime_packages is None:
        return set(_load_runtime_manifest(str(ROOT / "runtime-requirements.txt")))
    out: set[str] = set()
    for pkg in runtime_packages:
        if isinstance(pkg, str) and pkg.strip():
            out.update(_dist_name_to_imports(pkg))
            out.add(pkg.strip())
    return out


def _humanize_env_var(env_var: str) -> tuple[str, str, str]:
    if env_var in API_ENV_REGISTRY:
        return API_ENV_REGISTRY[env_var]
    cleaned = re.sub(
        r"_(?:API_KEY|ACCESS_KEY|SECRET_KEY|API_TOKEN|ACCESS_TOKEN|AUTH_TOKEN|KEY|TOKEN)$",
        "",
        env_var,
    )
    provider = (
        " ".join(w.capitalize() for w in cleaned.split("_") if w)
        if cleaned and cleaned != env_var
        else "External API"
    )
    suffix = "Token" if env_var.endswith("_TOKEN") else "API Key"
    label = f"{provider} {suffix}" if provider != "External API" else env_var
    return label, provider, ""


def _is_cuda_string(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        v = node.value.strip().lower()
        return v == "cuda" or v.startswith("cuda:")
    return False


def _is_cuda_device_call(node: ast.AST) -> bool:
    if isinstance(node, ast.Call):
        fn = node.func
        is_device_ctor = (isinstance(fn, ast.Name) and fn.id == "device") or (
            isinstance(fn, ast.Attribute) and fn.attr == "device"
        )
        if is_device_ctor:
            if node.args and _is_cuda_string(node.args[0]):
                return True
            for kw in node.keywords:
                if kw.arg in ("type", "device") and _is_cuda_string(kw.value):
                    return True
    return False


def _expr_checks_cuda_available(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Attribute) and sub.attr == "is_available":
            return True
        if isinstance(sub, ast.Name) and "cuda" in sub.id.lower() and "avail" in sub.id.lower():
            return True
    return False


def _is_main_guard(node: ast.If) -> bool:
    test = node.test
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq):
        sides = [test.left, *test.comparators]
        has_name = any(isinstance(s, ast.Name) and s.id == "__name__" for s in sides)
        has_main = any(isinstance(s, ast.Constant) and s.value == "__main__" for s in sides)
        return has_name and has_main
    return False


def _get_source_line(lines: list[str], lineno: int | None) -> str | None:
    if not lineno or lineno < 1 or lineno > len(lines):
        return None
    text = lines[lineno - 1].strip()
    return text[:160] if text else None


class _BlockAnalyzer(ast.NodeVisitor):
    """Single-pass AST collector for Demo Doctor findings and engine checks."""

    def __init__(self, path: str, source: str) -> None:
        self.path = path
        self.lines = source.splitlines()
        self.imports: list[tuple[str, str, int]] = []  # (top_level, full_module, lineno)
        self.colab_hits: list[tuple[int, str]] = []
        self.cuda_hits: list[tuple[int, str]] = []
        self.top_level_fits: list[tuple[int, str]] = []
        self.weight_refs: list[tuple[str, int]] = []
        self.api_env_hits: list[tuple[str, int]] = []
        self.api_sdk_hits: list[tuple[str, str, int]] = []  # (sdk_key, env_var, lineno)
        self.os_api_blocks: list[str] = []
        self.sqlite_external: bool = False
        self.host_fs_paths: list[str] = []
        self.has_demo_func: bool = False
        self.top_level_funcs: list[tuple[str, list[str]]] = []
        self.has_inferred_controls: bool = False

        # Scope tracking stacks
        self._in_func_or_class = 0
        self._in_main_guard = 0
        self._cuda_guard_depth = 0
        self._os_aliases: set[str] = {"os"}
        self._getenv_aliases: set[str] = set()
        self._environ_aliases: set[str] = set()
        self._sqlite_aliases: set[str] = set()

    def _detect_top_level_controls(self, tree: ast.Module) -> None:
        funcs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for fn in funcs:
            arg_names = [a.arg for a in fn.args.args]
            self.top_level_funcs.append((fn.name, arg_names))
            if fn.name == "demo":
                self.has_demo_func = True
                self.has_inferred_controls = True
        if (
            not self.has_demo_func
            and len(funcs) == 1
            and all(
                isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Import, ast.ImportFrom, ast.Expr))
                and not isinstance(getattr(n, "value", None), ast.Call)
                for n in tree.body
            )
        ):
            self.has_inferred_controls = True

        for n in tree.body:
            if isinstance(n, (ast.Assign, ast.AnnAssign)):
                target = n.targets[0] if isinstance(n, ast.Assign) else n.target
                name = getattr(target, "id", "")
                if (
                    name
                    and not name.startswith("_")
                    and isinstance(n.value, ast.Constant)
                    and name.lower() not in ("seed", "random_state", "device", "path", "filename", "model_name")
                ):
                    v = n.value.value
                    if type(v) in (int, float, bool) or (
                        isinstance(v, str)
                        and "/" not in v
                        and not re.search(r"\.\w{1,6}$", v)
                        and len(v) <= 180
                    ):
                        self.has_inferred_controls = True

    def analyze(self, tree: ast.Module) -> None:
        self._detect_top_level_controls(tree)
        self.visit(tree)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            full = alias.name
            top = full.split(".")[0]
            self.imports.append((top, full, node.lineno))
            if full == "google.colab" or full.startswith("google.colab."):
                self.colab_hits.append((node.lineno, full))
            if full == "os":
                self._os_aliases.add(alias.asname or "os")
            if full == "sqlite3":
                self._sqlite_aliases.add(alias.asname or "sqlite3")
            self._check_sdk_import(full, node.lineno)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:
            return
        mod = node.module or ""
        if not mod:
            return
        top = mod.split(".")[0]
        if mod == "google":
            for alias in node.names:
                sub = f"google.{alias.name}"
                self.imports.append((top, sub, node.lineno))
                if alias.name == "colab":
                    self.colab_hits.append((node.lineno, "google.colab"))
                elif alias.name in ("genai", "generativeai"):
                    self._check_sdk_import(sub, node.lineno)
        else:
            self.imports.append((top, mod, node.lineno))
            if mod == "google.colab" or mod.startswith("google.colab."):
                self.colab_hits.append((node.lineno, mod))
        if mod == "os":
            for alias in node.names:
                local = alias.asname or alias.name
                if alias.name == "getenv":
                    self._getenv_aliases.add(local)
                elif alias.name == "environ":
                    self._environ_aliases.add(local)
                elif alias.name in _BLOCKED_OS_CALLS:
                    self.os_api_blocks.append(f"os.{alias.name}")
        if mod == "sqlite3":
            self._sqlite_aliases.add("sqlite3")
        self._check_sdk_import(mod, node.lineno)

    def _check_sdk_import(self, full_mod: str, lineno: int) -> None:
        for prefix, (env_var, _label, _provider, _url) in API_SDK_REGISTRY.items():
            if full_mod == prefix or full_mod.startswith(prefix + "."):
                self.api_sdk_hits.append((prefix, env_var, lineno))
                break

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._in_func_or_class += 1
        self.generic_visit(node)
        self._in_func_or_class -= 1

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._in_func_or_class += 1
        self.generic_visit(node)
        self._in_func_or_class -= 1

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._in_func_or_class += 1
        self.generic_visit(node)
        self._in_func_or_class -= 1

    def visit_If(self, node: ast.If) -> None:
        is_main = self._in_func_or_class == 0 and _is_main_guard(node)
        is_cuda_guard = _expr_checks_cuda_available(node.test)
        self.visit(node.test)
        if is_main:
            self._in_main_guard += 1
        if is_cuda_guard:
            self._cuda_guard_depth += 1
        for stmt in node.body:
            self.visit(stmt)
        for stmt in node.orelse:
            self.visit(stmt)
        if is_cuda_guard:
            self._cuda_guard_depth -= 1
        if is_main:
            self._in_main_guard -= 1

    def visit_IfExp(self, node: ast.IfExp) -> None:
        is_cuda_guard = _expr_checks_cuda_available(node.test)
        self.visit(node.test)
        if is_cuda_guard:
            self._cuda_guard_depth += 1
        self.visit(node.body)
        self.visit(node.orelse)
        if is_cuda_guard:
            self._cuda_guard_depth -= 1

    def visit_Try(self, node: ast.Try) -> None:
        self._cuda_guard_depth += 1
        for stmt in node.body:
            self.visit(stmt)
        self._cuda_guard_depth -= 1
        for handler in node.handlers:
            self.visit(handler)
        for stmt in node.orelse:
            self.visit(stmt)
        for stmt in node.finalbody:
            self.visit(stmt)

    def visit_Assign(self, node: ast.Assign) -> None:
        if self._cuda_guard_depth == 0 and _is_cuda_string(node.value):
            for tgt in node.targets:
                name = getattr(tgt, "id", "")
                if name and (name.lower() == "device" or name.lower().endswith("_device")):
                    self.cuda_hits.append((node.lineno, f'{name} = "{node.value.value}"'))
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if self._cuda_guard_depth == 0 and node.value is not None and _is_cuda_string(node.value):
            name = getattr(node.target, "id", "")
            if name and (name.lower() == "device" or name.lower().endswith("_device")):
                self.cuda_hits.append((node.lineno, f'{name} = "{node.value.value}"'))
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        # Detect os.environ["OPENAI_API_KEY"]
        if self._is_environ_expr(node.value):
            key = self._const_str(node.slice)
            if key and self._looks_like_api_env(key):
                self.api_env_hits.append((key, node.lineno))
        self.generic_visit(node)

    def _is_environ_expr(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name) and node.id in self._environ_aliases:
            return True
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "environ"
            and isinstance(node.value, ast.Name)
            and node.value.id in self._os_aliases
        ):
            return True
        return False

    @staticmethod
    def _const_str(node: ast.AST) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value.strip()
        return None

    @staticmethod
    def _looks_like_api_env(name: str) -> bool:
        if not name or name in _IGNORED_ENV_VARS:
            return False
        if name in API_ENV_REGISTRY:
            return True
        return bool(_API_ENV_RE.match(name))

    def visit_Call(self, node: ast.Call) -> None:
        fn = node.func
        attr = fn.attr if isinstance(fn, ast.Attribute) else None
        fn_name = fn.id if isinstance(fn, ast.Name) else None

        # Controls detection (matches demo.py heuristics)
        if attr == "imread" or (
            attr == "open"
            and isinstance(fn, ast.Attribute)
            and getattr(fn.value, "id", "") == "Image"
        ):
            self.has_inferred_controls = True
        if fn_name == "input":
            self.has_inferred_controls = True
        for kw in node.keywords:
            if kw.arg in _CONTROL_RANGES and isinstance(kw.value, ast.Constant):
                self.has_inferred_controls = True

        # Blocked OS calls
        if (
            isinstance(fn, ast.Attribute)
            and isinstance(fn.value, ast.Name)
            and fn.value.id in self._os_aliases
            and attr in _BLOCKED_OS_CALLS
        ):
            self.os_api_blocks.append(f"os.{attr}")

        # sqlite3 external file check
        if attr == "connect" and isinstance(fn, ast.Attribute):
            owner = getattr(fn.value, "id", "")
            if owner in self._sqlite_aliases:
                first_arg = self._const_str(node.args[0]) if node.args else None
                if first_arg != ":memory:":
                    self.sqlite_external = True

        # Environment variable API keys: os.getenv(...), os.environ.get(...), os.environ.setdefault(...)
        env_key: str | None = None
        if fn_name and fn_name in self._getenv_aliases and node.args:
            env_key = self._const_str(node.args[0])
        elif (
            isinstance(fn, ast.Attribute)
            and attr == "getenv"
            and isinstance(fn.value, ast.Name)
            and fn.value.id in self._os_aliases
            and node.args
        ):
            env_key = self._const_str(node.args[0])
        elif (
            isinstance(fn, ast.Attribute)
            and attr in ("get", "setdefault", "pop")
            and self._is_environ_expr(fn.value)
            and node.args
        ):
            env_key = self._const_str(node.args[0])
        if env_key and self._looks_like_api_env(env_key):
            self.api_env_hits.append((env_key, node.lineno))

        # Unconditional CUDA usage
        if self._cuda_guard_depth == 0:
            if attr == "cuda":
                self.cuda_hits.append((node.lineno, ".cuda()"))
            elif attr == "to":
                has_cuda_arg = any(
                    _is_cuda_string(a) or _is_cuda_device_call(a) for a in node.args
                )
                has_cuda_kw = any(
                    kw.arg == "device"
                    and (_is_cuda_string(kw.value) or _is_cuda_device_call(kw.value))
                    for kw in node.keywords
                )
                if has_cuda_arg or has_cuda_kw:
                    self.cuda_hits.append((node.lineno, '.to("cuda")'))
            elif _is_cuda_device_call(node):
                self.cuda_hits.append((node.lineno, 'torch.device("cuda")'))
            elif attr == "set_default_device" and node.args and _is_cuda_string(node.args[0]):
                self.cuda_hits.append((node.lineno, 'set_default_device("cuda")'))
            elif (
                attr == "set_device"
                and isinstance(fn, ast.Attribute)
                and isinstance(fn.value, ast.Attribute)
                and fn.value.attr == "cuda"
            ):
                self.cuda_hits.append((node.lineno, "torch.cuda.set_device(...)"))
            else:
                for kw in node.keywords:
                    if kw.arg in ("device", "map_location") and (
                        _is_cuda_string(kw.value) or _is_cuda_device_call(kw.value)
                    ):
                        self.cuda_hits.append((node.lineno, f'{kw.arg}="cuda"'))
                        break

        # Top-level .fit(...) / .train(...) outside functions/classes/__main__
        if self._in_func_or_class == 0 and self._in_main_guard == 0 and attr in ("fit", "train"):
            # Skip PyTorch eval mode toggle model.train(False)
            is_eval_toggle = (
                attr == "train"
                and len(node.args) == 1
                and not node.keywords
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value is False
            )
            if not is_eval_toggle:
                self.top_level_fits.append((node.lineno, f".{attr}(...)"))

        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if not isinstance(node.value, str):
            return
        val = node.value.strip()
        if not val or len(val) > 200 or any(c in val for c in ("\n", "\r", "\t")):
            return
        if val.startswith(_HOST_FS_PREFIXES):
            self.host_fs_paths.append(val)
        if (
            val.startswith(("http://", "https://", "/"))
            or ".." in val
            or " " in val
        ):
            return
        p = PurePosixPath(val)
        if p.suffix.lower() in WEIGHT_EXTS and p.stem not in ("", "*") and val != p.suffix:
            cleaned = val.lstrip("./")
            if cleaned:
                self.weight_refs.append((cleaned, node.lineno))


def _tailored_demo_snippet(imports: set[str], top_funcs: list[tuple[str, list[str]]]) -> str:
    vision = {"cv2", "PIL", "torchvision", "ultralytics"}
    ml = {"sklearn", "pandas", "numpy", "matplotlib", "scipy", "torch"}
    if top_funcs:
        fn_name, arg_names = top_funcs[0]
        if not fn_name.startswith("_"):
            if arg_names:
                sig = ", ".join(f"{a} = None" for a in arg_names[:3])
                call_args = ", ".join(arg_names[:3])
                return f"def demo({sig}):\n    return {fn_name}({call_args})"
            return f"def demo():\n    return {fn_name}()"
    if imports & vision:
        return (
            'def demo(image, confidence: float = 0.5):\n'
            '    """Run inference on an uploaded image and return the annotated result."""\n'
            '    return image'
        )
    if imports & ml:
        return (
            'def demo(n_samples: int = 100, threshold: float = 0.5):\n'
            '    """Run an interactive prediction and return text or a Matplotlib figure."""\n'
            '    return f"Processed {n_samples} samples at threshold={threshold}"'
        )
    return (
        'def demo(text: str = "Hello, Vault!"):\n'
        '    """Interactive entrypoint shown as controls on your project page."""\n'
        '    return text'
    )


def diagnose_project(
    files: Any,
    blocks: list[str] | None = None,
    *,
    missing_models: list[str] | tuple[str, ...] | None = None,
    runtime_packages: list[str] | set[str] | tuple[str, ...] | None = None,
    has_controls: bool | None = None,
) -> dict[str, Any]:
    """Run static Demo Doctor checks and classify browser (Pyodide) vs server execution."""
    norm_files = _normalize_files(files)
    code_blocks = _extract_code_blocks(norm_files, blocks=blocks)
    local_mods = _local_module_names(norm_files)
    runtime_imports = _resolve_runtime_imports(runtime_packages)
    runtime_imports_lower = {r.lower() for r in runtime_imports}
    pyodide_imports_lower = {k.lower() for k in PYODIDE_IMPORT_TO_PKG}

    present_paths: set[str] = set()
    large_binary_models: list[str] = []
    for f in norm_files:
        path = f["path"]
        present_paths.add(path)
        present_paths.add(PurePosixPath(path).name)
        ext = PurePosixPath(path).suffix.lower()
        size = f.get("sizeBytes")
        if ext in BINARY_MODEL_EXTS and isinstance(size, int) and size > MAX_BROWSER_BINARY_BYTES:
            large_binary_models.append(path)

    findings: list[dict[str, Any]] = []
    finding_seq = 0

    def add_finding(
        severity: str,
        code: str,
        file: str,
        line: int | None,
        title: str,
        detail: str,
        fix: str,
        snippet: str | None = None,
    ) -> None:
        nonlocal finding_seq
        finding_seq += 1
        findings.append(
            {
                "id": f"{code.lower()}-{finding_seq}",
                "severity": severity,
                "code": code,
                "file": file,
                "line": line,
                "title": title,
                "detail": detail,
                "fix": fix,
                "snippet": snippet,
            }
        )

    valid_parsed_blocks = 0
    syntax_errors: list[tuple[str, int | None, str]] = []
    all_imports_ordered: list[str] = []
    all_imports_seen: set[str] = set()
    import_first_loc: dict[str, tuple[str, int]] = {}
    import_full_by_top: dict[str, set[str]] = {}

    colab_seen: set[tuple[str, int]] = set()
    cuda_seen: set[tuple[str, int]] = set()
    fit_seen: set[tuple[str, int]] = set()
    weight_first_loc: dict[str, tuple[str, int]] = {}
    api_reqs_by_env: dict[str, dict[str, str]] = {}
    api_env_first_loc: dict[str, tuple[str, int]] = {}
    os_api_blocks: list[str] = []
    sqlite_external = False
    host_fs_paths: list[str] = []
    has_demo_func = False
    inferred_controls = False
    all_top_funcs: list[tuple[str, list[str]]] = []

    primary_file = code_blocks[0][0] if code_blocks else (norm_files[0]["path"] if norm_files else "script.py")

    for file_path, raw_src in code_blocks:
        stripped = _strip_magics(raw_src)
        if not stripped.strip():
            continue
        try:
            tree = ast.parse(stripped)
        except (SyntaxError, ValueError, RecursionError) as exc:
            lineno = getattr(exc, "lineno", None)
            syntax_errors.append((file_path, lineno, str(exc)))
            continue

        valid_parsed_blocks += 1
        analyzer = _BlockAnalyzer(file_path, raw_src)
        analyzer.analyze(tree)

        if analyzer.has_demo_func:
            has_demo_func = True
        if analyzer.has_inferred_controls:
            inferred_controls = True
        all_top_funcs.extend(analyzer.top_level_funcs)
        os_api_blocks.extend(analyzer.os_api_blocks)
        if analyzer.sqlite_external:
            sqlite_external = True
        host_fs_paths.extend(analyzer.host_fs_paths)

        for top, full, lineno in analyzer.imports:
            if top not in all_imports_seen:
                all_imports_seen.add(top)
                all_imports_ordered.append(top)
                import_first_loc[top] = (file_path, lineno)
            import_full_by_top.setdefault(top, set()).add(full)

        # 1. COLAB_IMPORT
        for lineno, mod_name in analyzer.colab_hits:
            if (file_path, lineno) in colab_seen:
                continue
            colab_seen.add((file_path, lineno))
            add_finding(
                "blocker",
                "COLAB_IMPORT",
                file_path,
                lineno,
                "Google Colab-only import detected",
                f"`{mod_name}` only exists inside Google Colab notebooks and fails in Vault's sandbox.",
                "Remove `google.colab` imports (like `drive.mount`, `files.upload`, `userdata.get`) and load bundled files or `demo(...)` arguments instead.",
                _get_source_line(analyzer.lines, lineno),
            )

        # 2. CUDA_DEVICE
        for lineno, expr_desc in analyzer.cuda_hits:
            if (file_path, lineno) in cuda_seen:
                continue
            cuda_seen.add((file_path, lineno))
            add_finding(
                "blocker",
                "CUDA_DEVICE",
                file_path,
                lineno,
                "Hardcoded CUDA device without CPU fallback",
                f"Found `{expr_desc}` without a CPU fallback. Vault runs on CPU-only workers, so unconditional CUDA calls crash at runtime.",
                'Use `device = "cuda" if torch.cuda.is_available() else "cpu"` and move tensors/models with `.to(device)` (or `map_location="cpu"` for `torch.load`).',
                'device = "cuda" if torch.cuda.is_available() else "cpu"\nmodel = model.to(device)',
            )

        # 3. TOP_LEVEL_FIT
        for lineno, call_desc in analyzer.top_level_fits:
            if (file_path, lineno) in fit_seen:
                continue
            fit_seen.add((file_path, lineno))
            add_finding(
                "warning",
                "TOP_LEVEL_FIT",
                file_path,
                lineno,
                "Model training runs at import / top level",
                f"Top-level `{call_desc}` executes on every demo run, which can make runs slow or exceed the timeout.",
                "Train offline and bundle or link the saved model weights, or wrap training inside `if __name__ == '__main__':` / a cached helper.",
                _get_source_line(analyzer.lines, lineno),
            )

        # Collect local weight references
        for rel_weight, lineno in analyzer.weight_refs:
            weight_first_loc.setdefault(rel_weight, (file_path, lineno))

        # Collect API keys from SDK imports and env vars (never touching literal secret values!)
        for _sdk_key, env_var, lineno in analyzer.api_sdk_hits:
            if env_var not in api_reqs_by_env:
                label, provider, hint_url = _humanize_env_var(env_var)
                api_reqs_by_env[env_var] = {
                    "env_var": env_var,
                    "label": label,
                    "provider": provider,
                    "hint_url": hint_url,
                    "detected_in": file_path,
                }
                api_env_first_loc[env_var] = (file_path, lineno)

        for env_var, lineno in analyzer.api_env_hits:
            if env_var not in api_reqs_by_env:
                label, provider, hint_url = _humanize_env_var(env_var)
                api_reqs_by_env[env_var] = {
                    "env_var": env_var,
                    "label": label,
                    "provider": provider,
                    "hint_url": hint_url,
                    "detected_in": file_path,
                }
                api_env_first_loc[env_var] = (file_path, lineno)

    # Syntax errors (reported clearly as blockers)
    for file_path, lineno, err_msg in syntax_errors:
        add_finding(
            "blocker",
            "SYNTAX_ERROR",
            file_path,
            lineno,
            "Python syntax error",
            f"Could not parse `{file_path}`: {err_msg[:180]}.",
            "Fix the Python syntax error so Vault can inspect and run this file.",
            None,
        )

    # 4. MISSING_WEIGHTS
    if missing_models is not None:
        detected_missing = list(dict.fromkeys(str(m).strip() for m in missing_models if str(m).strip()))
    else:
        detected_missing = [
            w
            for w in weight_first_loc
            if w not in present_paths and PurePosixPath(w).name not in present_paths
        ]

    for weight_path in detected_missing:
        loc_file, loc_line = weight_first_loc.get(weight_path, (primary_file, None))
        add_finding(
            "blocker",
            "MISSING_WEIGHTS",
            loc_file,
            loc_line,
            f"Missing model weights: {weight_path}",
            f"Code references `{weight_path}`, but that file is not bundled with the project or linked as an external model.",
            f"Bundle `{weight_path}` in the project upload (up to 50 MB) or attach a public Hugging Face / Google Drive link in External Models.",
            None,
        )

    # 5. UNSUPPORTED_IMPORT
    unsupported_mods: list[str] = []
    for top in all_imports_ordered:
        if top in _STDLIB_MODULES or top in local_mods:
            continue
        # Skip `google` when all `google.*` imports are strictly `google.colab` (already flagged as COLAB_IMPORT).
        if top == "google":
            fulls = import_full_by_top.get("google", set())
            if fulls and all(
                m == "google.colab" or m.startswith("google.colab.") or m == "google"
                for m in fulls
            ) and any(c[0] for c in colab_seen):
                # If google.genai or google.generativeai is also imported, fall through to check support.
                if not any(m.startswith(("google.genai", "google.generativeai")) for m in fulls):
                    continue
        if top in runtime_imports or top.lower() in runtime_imports_lower:
            continue
        if top in PYODIDE_IMPORT_TO_PKG or top.lower() in pyodide_imports_lower:
            continue
        unsupported_mods.append(top)
        loc_file, loc_line = import_first_loc[top]
        alt = _IMPORT_ALTERNATIVES.get(
            top,
            f"Remove `{top}`, bundle a pure-Python fallback, or replace it with a package installed in Vault's runtime.",
        )
        add_finding(
            "blocker",
            "UNSUPPORTED_IMPORT",
            loc_file,
            loc_line,
            f"Unsupported package import: {top}",
            f"`{top}` is not installed in Vault's default runtime or Pyodide allowlist.",
            alt,
            f"import {top}",
        )

    # 6. EXTERNAL_API_KEY (deduplicated by env_var, NEVER echoing any literal secret value)
    api_requirements = list(api_reqs_by_env.values())
    for req in api_requirements:
        env_var = req["env_var"]
        loc_file, loc_line = api_env_first_loc[env_var]
        hint_part = f" Visitors can generate one at {req['hint_url']}." if req["hint_url"] else ""
        add_finding(
            "warning",
            "EXTERNAL_API_KEY",
            loc_file,
            loc_line,
            f"Requires {req['label']} ({env_var})",
            f"This project relies on `{env_var}` ({req['provider']}). Never hardcode API keys in source files.{hint_part}",
            f'Read the key at runtime via `os.getenv("{env_var}")` so visitors can supply their own key safely.',
            f'api_key = os.getenv("{env_var}")',
        )

    # 7. NO_DEMO_ENTRYPOINT
    effective_has_controls = inferred_controls if has_controls is None else bool(has_controls)
    if valid_parsed_blocks > 0 and not has_demo_func and not effective_has_controls:
        add_finding(
            "tip",
            "NO_DEMO_ENTRYPOINT",
            primary_file,
            None,
            "Add a demo() entrypoint for interactive controls",
            "No `demo(...)` function or interactive controls were detected. Adding `def demo(...):` lets Vault automatically generate typed inputs and live output previews.",
            "Wrap your main inference or computation in a top-level `def demo(...):` function with typed default arguments.",
            _tailored_demo_snippet(all_imports_seen, all_top_funcs),
        )

    # Browser WASM (Pyodide) Eligibility Classifier
    server_reasons: list[str] = []
    pyodide_pkgs: set[str] = set()

    if valid_parsed_blocks == 0:
        server_reasons.append("No valid Python source code found")
    if syntax_errors:
        server_reasons.append("Contains Python syntax errors")

    for top in all_imports_ordered:
        if top in local_mods:
            continue
        if top in SERVER_ONLY_IMPORTS:
            reason = SERVER_ONLY_IMPORTS[top]
            if reason not in server_reasons:
                server_reasons.append(reason)
            continue
        if top in _STDLIB_MODULES:
            if top == "sqlite3" and sqlite_external:
                reason = "Uses sqlite3 with external database files"
                if reason not in server_reasons:
                    server_reasons.append(reason)
            continue
        if top in PYODIDE_IMPORT_TO_PKG:
            pyodide_pkgs.add(PYODIDE_IMPORT_TO_PKG[top])
        else:
            reason = f"Imports `{top}` which is not in the browser Pyodide allowlist"
            if reason not in server_reasons:
                server_reasons.append(reason)

    if colab_seen:
        reason = "Uses Google Colab-only APIs"
        if reason not in server_reasons:
            server_reasons.append(reason)
    if cuda_seen:
        reason = "Contains unconditional CUDA device calls"
        if reason not in server_reasons:
            server_reasons.append(reason)
    if detected_missing:
        server_reasons.append(
            f"Requires external model weights ({', '.join(detected_missing[:3])})"
        )
    if large_binary_models:
        server_reasons.append(
            f"Bundles large binary model files > 10 MB ({', '.join(large_binary_models[:3])})"
        )
    if os_api_blocks:
        unique_os = sorted(set(os_api_blocks))
        server_reasons.append(f"Uses blocked OS APIs ({', '.join(unique_os[:3])})")
    if host_fs_paths:
        server_reasons.append("References absolute host filesystem paths")
    if api_requirements:
        vars_str = ", ".join(r["env_var"] for r in api_requirements[:3])
        server_reasons.append(f"Requires external API credentials ({vars_str})")

    eligible_browser = len(server_reasons) == 0
    recommended = "browser" if eligible_browser else "server"
    pyodide_packages = sorted(pyodide_pkgs)

    if eligible_browser:
        pkg_text = ", ".join(pyodide_packages) if pyodide_packages else "Python standard library"
        engine_summary = f"Eligible for instant browser execution via Pyodide ({pkg_text})."
    else:
        engine_summary = f"Requires server sandbox: {'; '.join(server_reasons[:2])}."

    # Overall status & summary
    blockers = sum(1 for f in findings if f["severity"] == "blocker")
    warnings = sum(1 for f in findings if f["severity"] == "warning")
    tips = sum(1 for f in findings if f["severity"] == "tip")

    if blockers > 0:
        status = "needs_attention"
        summary = (
            f"{blockers} blocker{'s' if blockers != 1 else ''}"
            + (f" and {warnings} warning{'s' if warnings != 1 else ''}" if warnings else "")
            + " found before this demo can run reliably."
        )
    elif warnings > 0:
        status = "warnings"
        summary = (
            f"{warnings} warning{'s' if warnings != 1 else ''} found; "
            + ("browser execution available." if eligible_browser else "runs on server sandbox.")
        )
    else:
        status = "ready"
        if tips:
            summary = f"Ready to run ({'browser Pyodide' if eligible_browser else 'server sandbox'}) with {tips} optional tip{'s' if tips != 1 else ''}."
        else:
            summary = f"Ready to run ({'browser Pyodide' if eligible_browser else 'server sandbox'})."

    return {
        "status": status,
        "summary": summary,
        "findings": findings,
        "engine": {
            "recommended": recommended,
            "eligible_browser": eligible_browser,
            "pyodide_packages": pyodide_packages,
            "server_reasons": server_reasons,
            "summary": engine_summary,
        },
        "api_requirements": api_requirements,
        "imports": all_imports_ordered,
    }


# ---------------------------------------------------------------------------
# Revision Identity Guard
# ---------------------------------------------------------------------------

_MAX_TOKENS_PER_BLOCK = 8000


def _is_docstring_expr(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and isinstance(stmt.value.value, str)
    )


def _ast_tokens(tree: ast.Module) -> list[str]:
    """Produce a deterministic, whitespace- and comment-insensitive AST token stream."""
    tokens: list[str] = []

    def emit(tok: str) -> None:
        if len(tokens) < _MAX_TOKENS_PER_BLOCK:
            tokens.append(tok)

    def walk(node: ast.AST, skip_first_docstring: bool = False) -> None:
        if len(tokens) >= _MAX_TOKENS_PER_BLOCK:
            return
        if isinstance(node, ast.Module):
            body = node.body
            start = 1 if body and _is_docstring_expr(body[0]) else 0
            for stmt in body[start:]:
                walk(stmt)
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            emit(f"def:{node.name}")
            for a in node.args.args:
                emit(f"arg:{a.arg}")
            body = node.body
            start = 1 if body and _is_docstring_expr(body[0]) else 0
            for stmt in body[start:]:
                walk(stmt)
            return
        if isinstance(node, ast.ClassDef):
            emit(f"class:{node.name}")
            for base in node.bases:
                walk(base)
            body = node.body
            start = 1 if body and _is_docstring_expr(body[0]) else 0
            for stmt in body[start:]:
                walk(stmt)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                emit(f"imp:{alias.name.split('.')[0]}")
            return
        if isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".")[0]
            if mod:
                emit(f"from:{mod}")
            for alias in node.names:
                emit(f"sym:{alias.name}")
            return
        if isinstance(node, ast.Name):
            emit(f"id:{node.id}")
            return
        if isinstance(node, ast.Attribute):
            walk(node.value)
            emit(f"attr:{node.attr}")
            return
        if isinstance(node, ast.Call):
            emit("call")
            walk(node.func)
            for arg in node.args:
                walk(arg)
            for kw in node.keywords:
                if kw.arg:
                    emit(f"kw:{kw.arg}")
                walk(kw.value)
            return
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool):
                emit("const:bool")
            elif isinstance(node.value, (int, float)):
                emit("const:num")
            elif isinstance(node.value, str):
                emit("const:str")
            else:
                emit("const:other")
            return
        if isinstance(node, (ast.BinOp, ast.UnaryOp, ast.BoolOp)):
            emit(f"op:{type(node.op).__name__}")
            for child in ast.iter_child_nodes(node):
                if not isinstance(child, ast.operator) and not isinstance(child, ast.unaryop) and not isinstance(child, ast.boolop):
                    walk(child)
            return
        if isinstance(node, ast.Compare):
            walk(node.left)
            for op, comp in zip(node.ops, node.comparators):
                emit(f"cmp:{type(op).__name__}")
                walk(comp)
            return
        if isinstance(
            node,
            (
                ast.For,
                ast.AsyncFor,
                ast.While,
                ast.If,
                ast.With,
                ast.AsyncWith,
                ast.Return,
                ast.Yield,
                ast.Raise,
                ast.Try,
                ast.ListComp,
                ast.DictComp,
                ast.SetComp,
                ast.GeneratorExp,
            ),
        ):
            emit(f"stmt:{type(node).__name__}")
        for child in ast.iter_child_nodes(node):
            walk(child)

    walk(tree)
    return tokens


def _extract_symbols(tree: ast.Module) -> set[str]:
    symbols: set[str] = set()

    def add_sym(name: str) -> None:
        if (
            name
            and len(name) > 1
            and not (name.startswith("__") and name.endswith("__"))
            and name not in TRIVIAL_SYMBOLS
        ):
            symbols.add(name)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add_sym(node.name)
        elif isinstance(node, ast.ClassDef):
            add_sym(node.name)
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    add_sym(sub.name)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    add_sym(tgt.id)
                elif isinstance(tgt, (ast.Tuple, ast.List)):
                    for elt in tgt.elts:
                        if isinstance(elt, ast.Name):
                            add_sym(elt.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            add_sym(node.target.id)
    return symbols


def _count_non_empty_code_lines(src: str) -> int:
    count = 0
    for line in src.splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            count += 1
    return count


def project_fingerprint(files: Any, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compute a deterministic multi-signal identity fingerprint for a Vault project."""
    norm_files = _normalize_files(files)
    filenames = sorted(
        {f["path"] for f in norm_files if not _is_hidden_or_skipped(f["path"])}
    )

    file_hashes: dict[str, str] = {}
    py_file_hashes: dict[str, str] = {}
    for f in norm_files:
        path = f["path"]
        if _is_hidden_or_skipped(path):
            continue
        if "cells" in f and isinstance(f["cells"], list):
            payload = json.dumps(
                [
                    (c.get("kind") or c.get("cell_type"), _join_cell_source(c.get("source", "")))
                    for c in f["cells"]
                    if isinstance(c, dict)
                ],
                sort_keys=True,
            ).encode("utf-8", "replace")
        else:
            raw = f.get("content", "")
            payload = raw if isinstance(raw, bytes) else str(raw).encode("utf-8", "replace")
        digest = hashlib.sha256(payload).hexdigest()
        file_hashes[path] = digest
        if path.lower().endswith((".py", ".ipynb")):
            py_file_hashes[path] = digest

    code_blocks = _extract_code_blocks(
        [f for f in norm_files if not _is_hidden_or_skipped(f["path"])]
    )

    symbols: set[str] = set()
    imports: set[str] = set()
    shingles: set[str] = set()
    entrypoint_sig: list[str] = []
    line_count = 0

    for _path, raw_src in code_blocks:
        stripped = _strip_magics(raw_src)
        line_count += _count_non_empty_code_lines(stripped)
        if not stripped.strip():
            continue
        try:
            tree = ast.parse(stripped)
        except (SyntaxError, ValueError, RecursionError):
            # Fallback to identifier shingles on partial/broken edits
            toks = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", stripped)[:_MAX_TOKENS_PER_BLOCK]
            for i in range(max(0, len(toks) - 2)):
                shingles.add(f"{toks[i]}|{toks[i + 1]}|{toks[i + 2]}")
            continue

        symbols.update(_extract_symbols(tree))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top and top not in _STDLIB_MODULES:
                        imports.add(top)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                top = node.module.split(".")[0]
                if top and top not in _STDLIB_MODULES:
                    imports.add(top)

        if not entrypoint_sig:
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "demo":
                    entrypoint_sig = [a.arg for a in node.args.args]
                    break

        toks = _ast_tokens(tree)
        for i in range(max(0, len(toks) - 2)):
            shingles.add(f"{toks[i]}|{toks[i + 1]}|{toks[i + 2]}")

    sorted_symbols = sorted(symbols)
    sorted_imports = sorted(imports)
    sorted_shingles = sorted(shingles)

    fp_core = {
        "filenames": filenames,
        "symbols": sorted_symbols,
        "imports": sorted_imports,
        "shingles": sorted_shingles,
        "entrypoint_sig": entrypoint_sig,
        "line_count": line_count,
        "file_hashes": dict(sorted(file_hashes.items())),
        "py_file_hashes": dict(sorted(py_file_hashes.items())),
    }
    fp_digest = hashlib.sha256(
        json.dumps(fp_core, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    fp_core["digest"] = fp_digest
    if isinstance(meta, dict) and meta.get("title"):
        fp_core["title"] = str(meta["title"])[:120]
    return fp_core


def _jaccard(a: set[str], b: set[str]) -> float | None:
    if not a and not b:
        return None
    union = a | b
    if not union:
        return None
    return len(a & b) / len(union)


def _clamp01(val: float) -> float:
    return max(0.0, min(1.0, round(val, 4)))


def check_revision_identity(
    old_files: Any,
    new_files: Any,
    old_meta: dict[str, Any] | None = None,
    new_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare an existing project against a proposed revision to prevent unrelated swaps."""
    old_fp = project_fingerprint(old_files, meta=old_meta)
    new_fp = project_fingerprint(new_files, meta=new_meta)

    old_names = set(old_fp["filenames"])
    new_names = set(new_fp["filenames"])
    old_syms = set(old_fp["symbols"])
    new_syms = set(new_fp["symbols"])
    old_imps = set(old_fp["imports"])
    new_imps = set(new_fp["imports"])
    old_shingles = set(old_fp["shingles"])
    new_shingles = set(new_fp["shingles"])
    old_entry = set(old_fp["entrypoint_sig"])
    new_entry = set(new_fp["entrypoint_sig"])

    # Exact identity shortcut (including empty projects)
    if old_fp["file_hashes"] == new_fp["file_hashes"]:
        comps = {
            "file_overlap": 1.0,
            "symbol_overlap": 1.0,
            "import_overlap": 1.0,
            "shingle_similarity": 1.0,
            "entrypoint_overlap": 1.0,
        }
        return {
            "verdict": "allow",
            "score": 1.0,
            "message": "Revision matches the existing project.",
            "is_stub_upgrade": False,
            "components": comps,
            **comps,
        }

    raw_file = _jaccard(old_names, new_names)
    raw_sym = _jaccard(old_syms, new_syms)
    raw_imp = _jaccard(old_imps, new_imps)
    raw_shingle = _jaccard(old_shingles, new_shingles)
    raw_entry = _jaccard(old_entry, new_entry)

    file_overlap = _clamp01(raw_file if raw_file is not None else 0.0)
    symbol_overlap = _clamp01(raw_sym if raw_sym is not None else 0.0)
    import_overlap = _clamp01(raw_imp if raw_imp is not None else 0.0)
    shingle_similarity = _clamp01(raw_shingle if raw_shingle is not None else 0.0)
    entrypoint_overlap = _clamp01(raw_entry if raw_entry is not None else 0.0)

    # Weighted symmetric score over active signals
    signal_weights = [
        (raw_shingle, 0.45),
        (raw_sym, 0.25),
        (raw_imp, 0.15),
        (raw_file, 0.10),
        (raw_entry, 0.05),
    ]
    active_weight = sum(w for v, w in signal_weights if v is not None)
    if active_weight > 0:
        score = _clamp01(
            sum(v * w for v, w in signal_weights if v is not None) / active_weight
        )
    else:
        score = 0.0

    # Check if an existing Python file is preserved verbatim (e.g., adding new helper files)
    old_py_items = set(old_fp["py_file_hashes"].items())
    new_py_items = set(new_fp["py_file_hashes"].items())
    preserves_all_py = bool(old_py_items) and old_py_items.issubset(new_py_items)
    preserved_py_count = len(old_py_items & new_py_items)

    # Check single-file edit on an existing project where remaining files stay untouched
    multi_file_single_edit = (
        len(old_names) >= 2
        and len(old_names & new_names) >= 1
        and preserved_py_count >= 1
    )

    # Effective file overlap discounts generic single-file names (app.py, main.py, etc.)
    # when there is virtually zero code similarity, so swapping app.py with an unrelated app.py is caught.
    shared_files = old_names & new_names
    non_generic_shared = {
        p for p in shared_files if PurePosixPath(p).name.lower() not in GENERIC_FILENAMES
    }
    if non_generic_shared or shingle_similarity >= 0.08 or symbol_overlap >= 0.10 or preserved_py_count > 0:
        effective_file_overlap = file_overlap
    else:
        effective_file_overlap = 0.0

    # Stub upgrade handling: tiny draft (<= 12 non-empty Python lines) expanded into a full script
    is_stub_upgrade = old_fp["line_count"] <= 12 and new_fp["line_count"] > 12

    # Decision policy
    if (
        preserves_all_py
        or multi_file_single_edit
        or score >= 0.32
        or shingle_similarity >= 0.25
        or symbol_overlap >= 0.35
    ):
        verdict = "allow"
        message = "Looks like a direct revision of the existing project."
    elif (
        (
            score < 0.14
            and shingle_similarity < 0.10
            and symbol_overlap < 0.15
            and effective_file_overlap < 0.25
        )
        or (
            shingle_similarity < 0.05
            and symbol_overlap < 0.05
            and effective_file_overlap < 0.25
        )
    ):
        if is_stub_upgrade:
            verdict = "warn"
            message = (
                "Your previous project was a short draft, so this update looks like a major expansion. "
                "Confirm to replace the draft in place."
            )
        else:
            verdict = "block"
            message = (
                "This upload looks like a different project rather than a revision of the existing one. "
                "Create a new project instead of replacing this URL."
            )
    else:
        verdict = "warn"
        message = (
            "This update is a significant refactor of the existing project. "
            "Review and confirm if you intend to update this project in place."
        )

    comps = {
        "file_overlap": file_overlap,
        "symbol_overlap": symbol_overlap,
        "import_overlap": import_overlap,
        "shingle_similarity": shingle_similarity,
        "entrypoint_overlap": entrypoint_overlap,
    }
    return {
        "verdict": verdict,
        "score": score,
        "message": message,
        "is_stub_upgrade": is_stub_upgrade,
        "components": comps,
        **comps,
    }
