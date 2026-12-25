"""Convert passive project files into a reviewable showcase. Never run source."""

import ast
import base64
import io
import json
import re
import sys
import zipfile
import zlib
from collections import Counter
from pathlib import PurePosixPath as Path
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

import httpx
from PIL import Image, ImageOps


class ImportProblem(ValueError):
    pass


MB = 1024 * 1024
LIMIT = 50 * MB
IMAGES = {".png", ".jpg", ".jpeg", ".webp"}
TEXT = {".py", ".ipynb", ".md", ".txt", ".toml", ".yml", ".yaml", ".json", ".csv"}
ASSETS = {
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
CATEGORIES = ["Computer Vision", "Deep Learning", "Machine Learning", "NLP", "Python"]
LIBS = {
    "cv2": "OpenCV",
    "PIL": "Pillow",
    "sklearn": "scikit-learn",
    "torch": "PyTorch",
    "tensorflow": "TensorFlow",
    "keras": "Keras",
    "pandas": "pandas",
    "numpy": "NumPy",
    "matplotlib": "Matplotlib",
    "ultralytics": "YOLO",
    "seaborn": "Seaborn",
    "nltk": "NLTK",
    "transformers": "Transformers",
    "scipy": "SciPy",
    "jax": "JAX",
    "spacy": "spaCy",
    "torchvision": "Torchvision",
    "xgboost": "XGBoost",
}
SKIP = {
    ".git",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    "__MACOSX",
    "dist",
    "build",
}
PRIVATE = re.compile(
    r"(^|[._-])(secrets?|passwords?|credentials?|tokens?|service.account|private.key|api.key)([._-]|$)",
    re.IGNORECASE,
)


def remote_url(link):
    try:
        url = urlsplit(link.strip())
    except ValueError as exc:
        raise ImportProblem("Invalid notebook link.") from exc
    path = url.path
    host = url.netloc.lower()
    if url.scheme != "https" or any(c in path for c in ("\\", "\n", "\r", "\x00")):
        raise ImportProblem("Use a public HTTPS link.")
    if host == "colab.research.google.com" and path.startswith("/github/"):
        host, path = "github.com", path[7:]
    if host == "github.com":
        path = re.sub(r"^(/[^/]+/[^/]+)/blob/", r"\1/", path)
    if (
        host in ("github.com", "raw.githubusercontent.com")
        and path.endswith(".ipynb")
        and path.count("/") >= 4
    ):
        return "https://raw.githubusercontent.com" + path, unquote(path.split("/")[-1])
    if host in ("colab.research.google.com", "drive.google.com"):
        match = re.fullmatch(r"/(?:drive|file/d)/([\w-]+)(?:/view)?/?", path)
        if match:
            key = parse_qs(url.query).get("resourcekey", [""])[0]
            return (
                "https://drive.usercontent.google.com/download?export=download&id="
                + match[1]
                + ("&resourcekey=" + quote(key) if key else ""),
                "notebook.ipynb",
            )
    raise ImportProblem("Paste a public Colab, Google Drive, or GitHub notebook link.")


def fetch_notebook(link):
    url, name = remote_url(link)
    try:
        with httpx.Client(timeout=12) as client:
            for _ in range(4):
                parts = urlsplit(url)
                if parts.scheme != "https" or parts.netloc not in {
                    "drive.usercontent.google.com",
                    "raw.githubusercontent.com",
                }:
                    break
                with client.stream("GET", url) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers["location"])
                        continue
                    response.raise_for_status()
                    raw = bytearray()
                    for part in response.iter_bytes(65536):
                        raw.extend(part)
                        if len(raw) > 16 * MB:
                            raise ImportProblem("Notebook exceeds 16 MB.")
                    if raw.lstrip().startswith(b"{"):
                        return name, bytes(raw)
                    break
    except httpx.HTTPError:
        pass
    raise ImportProblem(
        "Could not download this notebook. Check link sharing or upload the .ipynb file directly."
    )


def unpack(entries, skipped):
    seen = set()
    size = count = 0

    def accept(name, length):
        nonlocal size, count
        count += 1
        if count > 1500:
            raise ImportProblem("Select a smaller folder with up to 1,500 entries.")
        p = Path(name.replace("\\", "/"))
        if (
            p.is_absolute()
            or ".." in p.parts
            or not p.name
            or len(str(p)) > 300
            or any(ord(c) < 32 for c in name)
        ):
            raise ImportProblem("Invalid file path in project.")
        if (
            any(x.startswith(".") or x in SKIP or PRIVATE.search(x) for x in p.parts)
            or p.suffix.lower() not in TEXT | IMAGES | ASSETS
        ):
            skipped["hidden, sensitive or unsupported"] += 1
            return
        max_one = (
            LIMIT
            if p.suffix.lower() in ASSETS
            else (16 if p.suffix.lower() in IMAGES | {".ipynb"} else 2) * MB
        )
        if length > max_one:
            skipped["oversized"] += 1
            return
        size += length
        if size > LIMIT or len(seen) >= 250:
            raise ImportProblem(
                "Limit the project to 250 supported files and 50 MB uncompressed."
            )
        if str(p) in seen:
            raise ImportProblem(f"Duplicate file path — {p}")
        seen.add(str(p))
        return str(p)

    for name, raw in entries:
        if name.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                for item in archive.infolist():
                    if item.is_dir():
                        continue
                    path = accept(item.filename, item.file_size)
                    if path:
                        yield path, archive.read(item)
        else:
            path = accept(name, len(raw))
            if path:
                yield path, raw


def raster(raw):
    try:
        with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as im:
            if im.width * im.height > 16000000:
                raise ImportProblem("Images must be under 16 megapixels.")
            im = ImageOps.exif_transpose(im)
            im.thumbnail((1920, 1920))
            out = io.BytesIO()
            im.save(out, format="WEBP", quality=89)
            return out.getvalue()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ImportProblem("Unreadable or oversized image.") from exc


def joined(value):
    if isinstance(value, list) and all(isinstance(x, str) for x in value):
        return "".join(value)
    return value if isinstance(value, str) else ""


def notebook(text, asset, skipped):
    obj = json.loads(text)
    if (
        not isinstance(obj, dict)
        or not isinstance(obj.get("cells"), list)
        or not obj["cells"]
        or len(obj["cells"]) > 1000
    ):
        raise ImportProblem("Expected a Jupyter notebook with 1–1,000 cells.")
    result = []
    for cell in obj["cells"]:
        kind = cell["cell_type"]
        if kind not in ("code", "markdown", "raw"):
            raise ImportProblem("Unsupported notebook cell.")
        outputs = []
        for output in cell.get("outputs", []):
            data = output.get("data", {})
            key = next((k for k in ("image/png", "image/jpeg") if k in data), None)
            if key:
                outputs.append({"image": asset(base64.b64decode(joined(data[key])))})
            else:
                value = joined(
                    output.get("text") or data.get("text/plain") or output.get("evalue")
                )
                if value:
                    outputs.append(
                        {"text": re.sub(r"\x1b\[[0-9;]*m", "", value)[:60000]}
                    )
                else:
                    skipped["unsupported outputs"] += 1
        result.append(
            {"kind": kind, "source": joined(cell["source"]), "outputs": outputs}
        )
    return result


# These annotations describe recognizable call sites, never inferred metrics.
OPERATIONS = {
    "read_csv": "Read tabular data from CSV",
    "read_excel": "Load a spreadsheet",
    "load_digits": "Load handwritten digit samples",
    "dropna": "Remove missing values",
    "fillna": "Replace missing values",
    "train_test_split": "Split data into training and test sets",
    "StandardScaler": "Set up feature standardization",
    "TfidfVectorizer": "Build a text vectorizer weighted by term frequency",
    "cosine_similarity": "Compare vectors by their direction",
    "RandomForestClassifier": "Create a random forest classifier",
    "LinearRegression": "Create a linear regression model",
    "LogisticRegression": "Create a logistic regression model",
    "KMeans": "Set up K-means clustering",
    "MLPClassifier": "Create a neural network classifier",
    "MLPRegressor": "Create a neural network for regression",
    "fit": "Fit a model or transformation to data",
    "fit_transform": "Learn a transformation and apply it to the data",
    "fit_predict": "Fit the model and assign labels",
    "predict": "Generate predictions",
    "accuracy_score": "Measure classification accuracy",
    "confusion_matrix": "Count predictions by actual and predicted class",
    "imread": "Read an image",
    "VideoCapture": "Open a video source",
    "cvtColor": "Convert between color spaces",
    "Canny": "Detect image edges",
    "imwrite": "Save the processed image",
    "YOLO": "Initialize the YOLO model",
    "backward": "Compute gradients",
    "zero_grad": "Clear accumulated gradients",
    "Conv2d": "Define a convolution layer",
    "scatter": "Plot individual data points",
    "imshow": "Display an image or data grid",
    "savefig": "Save the figure",
}


def inspect_code(text):
    # Notebook shell directives are not Python syntax.
    text = re.sub(r"(?m)^[ \t]*[%!].*$", "", text)
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return "", re.findall(r"(?m)^\s*(?:import|from)\s+(\w+)", text), [], []
    libs, symbols, calls = [], [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            libs.extend(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            libs.append(node.module.split(".")[0])
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if name in OPERATIONS:
                calls.append((node.lineno, node.col_offset, name))
    steps = {}
    for line, _, name in sorted(calls):
        steps.setdefault(
            name, {"name": name, "line": line, "explanation": OPERATIONS[name]}
        )
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append(
                {
                    "name": node.name,
                    "line": node.lineno,
                    "doc": (ast.get_docstring(node) or "").split("\n")[0][:200],
                }
            )
    return ast.get_docstring(tree) or "", libs, symbols, list(steps.values())[:12]


def describe(files, images):
    scripts = [f for f in files if f["path"].lower().endswith((".ipynb", ".py"))]
    if not scripts:
        raise ImportProblem("Include a .py or .ipynb file under the size limit.")
    readme = next(
        (f["text"] for f in files if Path(f["path"]).name.lower() == "readme.md"), ""
    )
    notes, docs, imports, snippets = [], [], [], []
    for f in scripts:
        for cell in f.get("cells", [{"source": f.get("text"), "kind": "code"}]):
            if cell["kind"] == "markdown":
                notes.append(cell["source"])
            elif cell["kind"] == "code":
                source = cell["source"]
                doc, libs, symbols, steps = inspect_code(source)
                if steps:
                    (cell if "cells" in f else f)["steps"] = steps
                if "cells" not in f:
                    f["symbols"] = symbols
                if doc:
                    docs.append(doc)
                imports.extend(libs)
                snippets.append(source[:6000])
    first = Path(scripts[0]["path"])
    name = (
        first.parts[0]
        if len(first.parts) > 1
        and (len(scripts) > 1 or first.stem in ("main", "app", "train"))
        else first.stem
    )
    prose = "\n\n".join([readme, *notes, *docs])
    heading = re.search(r"(?m)^#\s+(.+)$", prose)
    title = heading[1] if heading else re.sub(r"[-_]+", " ", name).title()
    title = title.replace("**", "").strip()[:100] or "Untitled project"
    subject = (title + " " + prose[:3000] + " " + " ".join(snippets)[:100000]).lower()
    cat = "Python"
    for category, pattern in zip(
        [CATEGORIES[i] for i in (2, 1, 3, 0)],
        [
            r"sklearn|xgboost|regression|clustering|randomforest",
            r"tensorflow|torch|keras|neural network|\bcnn\b|\blstm\b",
            r"transformers|tokenizer|nltk|spacy|tfidf|sentiment|natural language|\bnlp\b",
            r"cv2|opencv|yolo|object detection|image segmentation|computer vision",
        ],
    ):
        if re.search(pattern, subject):
            cat = category
    libs = list(
        dict.fromkeys(
            LIBS.get(x, x) for x in imports if x not in sys.stdlib_module_names
        )
    )
    paras = [
        x.strip() for x in re.split(r"\n\s*\n", re.sub(r"(?m)^#+ .*?$", "", prose))
    ]
    summary = next(
        (
            x
            for x in paras
            if len(x) > 12 and not x.startswith(("[!", "![", "<", "|", "```", "$ "))
        ),
        "",
    )
    summary = (
        re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", summary)
        .replace("**", "")
        .replace("`", "")
    )
    if summary.endswith(":"):
        remainder = prose.partition(summary)[2].strip().split("\n\n", 1)[0]
        if remainder.startswith(("* ", "- ", "1.")):
            summary += " " + re.sub(r"(?m)^(?:[-*]|[0-9]+\.) +", "", remainder)
    if not summary:
        steps = [
            step["explanation"]
            for f in scripts
            for block in f.get("cells", [f])
            for step in block.get("steps", [])
        ]
        if steps:
            summary = ". ".join(steps[:3]) + "."
    if not summary:
        actions = [
            s["name"].replace("_", " ")
            for f in scripts
            for s in f.get("symbols", [])
            if not s["name"].startswith("_")
        ]
        summary = (
            ("Steps include " + ", ".join(actions[:4]) + ".")
            if actions
            else f"Explore {title} in {len(scripts)} source file{'s' if len(scripts) > 1 else ''}."
        )
        if libs:
            summary += " Built with " + ", ".join(libs[:4]) + "."
    summary = " ".join(summary.split())
    if len(summary) > 220:
        summary = summary[:218].rsplit(" ", 1)[0] + "…"
    cover = next(
        (
            f["image"]
            for f in files
            if "image" in f
            and Path(f["path"]).stem.lower() in {"cover", "preview", "result", "output"}
        ),
        "0" if images else "",
    )
    return {
        "title": title,
        "summary": summary,
        "category": cat,
        "tags": libs[:7] or ["Python"],
        "cover": cover,
        "format": "Notebook"
        if "cells" in scripts[0]
        else ("Python" if len(scripts) == 1 else "Project"),
    }


def analyze_bundle(entries):
    images, files, assets, skipped = [], [], {}, Counter()

    def asset(raw):
        if len(images) >= 100:
            raise ImportProblem("Include up to 100 images, counting notebook outputs.")
        images.append(raster(raw))
        return str(len(images) - 1)

    try:
        for path, raw in unpack(entries, skipped):
            ext = Path(path).suffix.lower()
            if ext in ASSETS:
                assets[path] = raw
                continue
            f = {"path": path}
            if ext in IMAGES:
                f["image"] = asset(raw)
            elif ext == ".ipynb":
                f["cells"] = notebook(raw.decode("utf-8-sig"), asset, skipped)
            else:
                f["text"] = raw.decode("utf-8-sig")
            files.append(f)
    except (
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        RuntimeError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        NotImplementedError,
    ) as exc:
        if isinstance(exc, ImportProblem):
            raise
        raise ImportProblem(
            "Unreadable project. Check ZIP, UTF-8 text and notebook structure."
        ) from exc
    files.sort(
        key=lambda f: (
            Path(f["path"]).suffix.lower() not in (".py", ".ipynb"),
            f["path"].count("/"),
            Path(f["path"]).stem.lower() not in ("main", "app", "train"),
            f["path"],
        )
    )
    meta = describe(files, images)
    if re.search(
        r"(?i)(?:password|api[_-]?key|secret|access[_-]?token)\s*[=:]\s*['\"][^'\"]{6}|-----BEGIN .*PRIVATE KEY|AIza[\w-]{30}|sk-[\w-]{20}",
        str(files),
    ):
        raise ImportProblem(
            "Possible credential detected. Remove sensitive values from source and outputs, then try again."
        )
    meta.update(
        count=len(files),
        images=len(images),
        skipped=dict(skipped),
        bundledModels=[
            {"path": p, "sizeBytes": len(b)} for p, b in sorted(assets.items())
        ],
    )
    return meta, files, images, assets


def analyze(entries):
    meta, files, images, _ = analyze_bundle(entries)
    return meta, files, images
