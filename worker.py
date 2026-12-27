"""Run only inside the temporary Bubblewrap namespace created by demo.py."""

import ast
import base64
import builtins
import contextlib
import ctypes
import errno
import io
import json
import os
import re
import resource
import sys
import warnings
from pathlib import Path


def limits():
    for name, cap in (
        ("CPU", 18),
        ("AS", 2 * 1024**3),
        ("FSIZE", 8 * 1024**2),
        ("NOFILE", 96),
        ("CORE", 0),
    ):
        resource.setrlimit(getattr(resource, "RLIMIT_" + name), (cap, cap))
    # No new programs, processes or networking. Fail closed if unavailable.
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    ctx = ctypes.c_void_p(lib.seccomp_init(0x7FFF0000))
    if not ctx.value:
        raise RuntimeError("No syscall filter")
    for name in "fork vfork clone clone3 execve execveat ptrace process_vm_readv process_vm_writev socket socketpair mount unshare setns bpf io_uring_setup userfaultfd keyctl perf_event_open".split():
        nr = lib.seccomp_syscall_resolve_name(name.encode())
        if nr >= 0 and lib.seccomp_rule_add(ctx, 0x50000 | errno.EPERM, nr, 0):
            raise RuntimeError("Filter setup failed")
    if lib.seccomp_load(ctx):
        raise RuntimeError("No syscall filter")
    lib.seccomp_release(ctx)


def run(data):
    packages_dir = os.environ.get("VAULT_PACKAGES_DIR", "/packages")
    work_base = Path(os.environ.get("VAULT_WORK_DIR", "/tmp"))
    sys.path.insert(0, packages_dir)
    warnings.simplefilter("ignore")
    all_source = "\n".join([*data["blocks"], *data["project"].values()])
    needs_cv2 = "cv2" in all_source
    needs_pil = bool(data["photo"]) or any(
        tok in all_source for tok in ("PIL", "Image", "matplotlib", "seaborn")
    )
    needs_np = needs_cv2 or any(tok in all_source for tok in ("numpy", "np."))
    cv2 = None
    np = None
    Image = None
    if needs_cv2:
        import cv2 as _cv2

        _cv2.setNumThreads(1)
        cv2 = _cv2
    if needs_np:
        import numpy as _np

        np = _np
    if needs_pil:
        from PIL import Image as _Image

        Image = _Image

    items = []
    root = work_base / "project"
    root.mkdir(parents=True, exist_ok=True)
    spec = data["spec"]
    path = root / spec["entry"]
    path.parent.mkdir(parents=True, exist_ok=True)
    for name, text in data["project"].items():
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
    for name, raw in data["media"].items():
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(base64.b64decode(raw))
    # Symlink read-only bundled assets and cached external models into project dir
    mounts = [
        Path(os.environ.get("VAULT_ASSET_DIR", "/assets")),
        Path(os.environ.get("VAULT_MODEL_DIR", "/models")),
    ]
    for mount in mounts:
        if not mount.is_dir():
            continue
        for src in mount.rglob("*"):
            if not src.is_file() or src.name.startswith(".dl-"):
                continue
            rel = src.relative_to(mount)
            for dest in (root / rel, path.parent / rel):
                if not dest.exists() and not dest.is_symlink():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.symlink_to(src)
    os.chdir(path.parent)
    sys.path[:0] = [str(path.parent), str(root)]
    sys.argv = [path.name]
    params = data["params"]
    photo = None
    visitor_photo = str(work_base / "visitor.png")
    if data["photo"]:
        if Image is None:
            from PIL import Image as _Image

            Image = _Image
        photo = Image.open(io.BytesIO(base64.b64decode(data["photo"]))).convert("RGB")
        photo.thumbnail((1280, 1280))
        photo.save(visitor_photo, compress_level=1)
    if spec.get("media") and photo is None:
        raise ValueError("Choose an image first.")

    def picture(im):
        if len(items) >= 16:
            return
        im.thumbnail((1280, 1000))
        buf = io.BytesIO()
        im.save(buf, "PNG", compress_level=1)
        items.append({"png": base64.b64encode(buf.getvalue()).decode()})

    def show(v, bgr=False):
        nonlocal Image
        if v is None:
            return
        if Image is not None and isinstance(v, Image.Image):
            picture(v)
            return
        if (
            np is not None
            and isinstance(v, np.ndarray)
            and v.ndim in (2, 3)
            and v.dtype == np.uint8
            and (v.ndim == 2 or v.shape[2] in (3, 4))
        ):
            if Image is None:
                from PIL import Image as _Image

                Image = _Image
            picture(
                Image.fromarray(
                    cv2.cvtColor(v, cv2.COLOR_BGR2RGB)
                    if bgr and cv2 is not None and v.ndim == 3
                    else v
                )
            )
        elif isinstance(v, dict):
            for k, item in list(v.items())[:10]:
                show(f"{k}: {item}")
        elif isinstance(v, tuple) and (
            (Image is not None and any(isinstance(x, Image.Image) for x in v))
            or (np is not None and any(isinstance(x, np.ndarray) for x in v))
        ):
            for item in v[:8]:
                show(item)
        elif not type(v).__module__.startswith("matplotlib") and not re.match(
            r"^\[?<matplotlib\.", str(v)
        ):
            if str(v).strip():
                items.append({"text": str(v).strip()[:10000]})

    def figures(*args, **kwargs):
        nonlocal Image
        plt = sys.modules.get("matplotlib.pyplot")
        if not plt:
            return
        if Image is None:
            from PIL import Image as _Image

            Image = _Image
        for num in plt.get_fignums()[:5]:
            fig = plt.figure(num)
            buf = io.BytesIO()
            fig.savefig(buf, format="png", dpi=110)
            plt.close(num)
            picture(Image.open(buf))

    if any("matplotlib" in block or "seaborn" in block for block in data["blocks"]):
        import matplotlib.pyplot as plt

        plt.show = figures
    if cv2 is not None:
        cv2.imshow = lambda title, image, *args: show(image, True)
        cv2.waitKey = lambda *args: 27
        cv2.destroyAllWindows = lambda: None
    if Image is not None:
        Image.Image.show = lambda self, *a, **kw: picture(self)
    if spec.get("media") == "image" and not spec.get("imageArg"):
        primary = spec.get("imageName")

        def replace(src):
            return (
                visitor_photo
                if isinstance(src, (str, Path)) and (not primary or str(src) == primary)
                else src
            )

        if cv2 is not None:
            read = cv2.imread
            cv2.imread = lambda src, *a, **kw: read(replace(src), *a, **kw)
        if Image is not None:
            op = Image.open
            Image.open = lambda src, *a, **kw: op(replace(src), *a, **kw)

    def chosen(kind):
        return {
            f["name"]: params[f["name"]] for f in spec["fields"] if f["kind"] == kind
        }

    prompts = iter(chosen("prompt").values())
    builtins.input = lambda *args: next(prompts, "")
    variables = chosen("variable")
    keywords = chosen("keyword")

    class Tune(ast.NodeTransformer):
        def visit_keyword(self, node):
            if node.arg in keywords and isinstance(node.value, ast.Constant):
                node.value = ast.Constant(keywords[node.arg])
            return node

    scope = {
        "__name__": "__main__" if not spec.get("function") else "vault_demo",
        "__file__": str(path),
        "display": show,
    }
    before = {p: p.stat().st_mtime_ns for p in root.rglob("*") if p.is_file()}

    def flush():
        show(log.getvalue())
        log.truncate(0)
        log.seek(0)

    with contextlib.redirect_stdout(io.StringIO()) as log:
        for source in data["blocks"]:
            source = re.sub(r"(?m)^[ \t]*[%!].*$", "", source)
            tree = Tune().visit(ast.parse(source))
            for n in tree.body:
                if isinstance(n, (ast.Assign, ast.AnnAssign)):
                    key = getattr(
                        n.targets[0] if isinstance(n, ast.Assign) else n.target,
                        "id",
                        "",
                    )
                    if key in variables and isinstance(n.value, ast.Constant):
                        n.value = ast.Constant(variables.pop(key))
            if (
                data["notebook"]
                and tree.body
                and isinstance(tree.body[-1], ast.Expr)
                and not source.rstrip().endswith(";")
            ):
                last = tree.body[-1]
                last.value = ast.Call(ast.Name("display", ast.Load()), [last.value], [])
            exec(compile(ast.fix_missing_locations(tree), path.name, "exec"), scope)
            flush()
            figures()
        if spec.get("function"):
            args = chosen("argument")
            if "imageArg" in spec:
                name = spec["imageArg"]
                args[name] = (
                    visitor_photo
                    if name == "image_path"
                    else (
                        np.asarray(photo)[:, :, ::-1].copy()
                        if name in ("img", "image") and "cv2" in scope
                        else photo
                    )
                )
            result = scope[spec["function"]](**args)
            flush()
            show(result, "cv2" in scope)
            figures()
        for file in root.rglob("*"):
            if (
                file.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
                and file.is_file()
                and not file.is_symlink()
                and before.get(file) != file.stat().st_mtime_ns
            ):
                if Image is None:
                    from PIL import Image as _Image

                    Image = _Image
                picture(Image.open(io.BytesIO(file.read_bytes())))
    return {"items": items[:16]}


_ALLOWED_VAULT_ENV = frozenset(
    {"VAULT_PACKAGES_DIR", "VAULT_WORK_DIR", "VAULT_ASSET_DIR", "VAULT_MODEL_DIR"}
)


def _scrub_host_env():
    for key in list(os.environ):
        upper = key.upper()
        if (
            (upper.startswith("VAULT_") and key not in _ALLOWED_VAULT_ENV)
            or upper.startswith(("GOOGLE_", "FIREBASE_", "GCLOUD_"))
        ):
            os.environ.pop(key, None)


if __name__ == "__main__":
    _scrub_host_env()
    limits()
    try:
        result = run(json.load(sys.stdin))
    except ModuleNotFoundError as exc:
        result = {
            "error": f"This project needs {exc.name}, which is missing from the demo runtime."
        }
    except FileNotFoundError as exc:
        result = {
            "error": f"Missing project file: {exc.filename}. Include the data with the project."
        }
    except BaseException as exc:
        result = {"error": f"{type(exc).__name__}: {str(exc)[:280]}"}
    print(json.dumps(result))
