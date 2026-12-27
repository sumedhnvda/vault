// Only run as a fresh blob worker in the opaque sandbox. The host has
// already downloaded the runtime and verified the requested wheels.
"use strict";
if (self.origin !== "null" || self.location.protocol !== "blob:") {
  throw new Error("The Vault sandbox is required.");
}
let runtime;
const report = (status, detail) => self.postMessage({ status, detail });

// Pyodide keys include display names such as "Pillow".
function loaded(name) {
  return Object.keys(runtime.loadedPackages).some(
    (key) => key.toLowerCase().replaceAll("_", "-") === name,
  );
}

async function prepareInputs(values) {
  const params = { ...values };
  const images = Object.create(null);
  for (const [name, value] of Object.entries(params)) {
    if (
      typeof value === "string" &&
      /^data:image\/[\w.+-]+;base64,/i.test(value)
    ) {
      images[name] = value.slice(value.indexOf(",") + 1);
    } else if (
      value instanceof Blob ||
      value instanceof ArrayBuffer ||
      ArrayBuffer.isView(value)
    ) {
      const bytes =
        value instanceof Blob
          ? new Uint8Array(await value.arrayBuffer())
          : value instanceof ArrayBuffer
            ? new Uint8Array(value)
            : new Uint8Array(value.buffer, value.byteOffset, value.byteLength);
      let raw = "";
      for (let i = 0; i < bytes.length; i += 32768)
        raw += String.fromCharCode(...bytes.subarray(i, i + 32768));
      images[name] = btoa(raw);
    } else continue;
    delete params[name];
  }
  return { params, images };
}

self.onmessage = async ({ data }) => {
  let failure =
    "Could not start browser Python. Check your connection and try again.";
  try {
    self.onmessage = null;
    // Pyodide expects fetch responses. Only resolve preloaded files and
    // release each buffer as soon as Python has consumed it.
    self.fetch = async (input) => {
      const url = String(input.url || input);
      const name = url.slice(data.indexURL.length);
      if (!url.startsWith(data.indexURL) || !Object.hasOwn(data.assets, name))
        throw new Error("Runtime file unavailable");
      const bytes = data.assets[name];
      delete data.assets[name];
      return new Response(bytes, {
        headers: {
          "Content-Type": name.endsWith(".wasm")
            ? "application/wasm"
            : "application/octet-stream",
        },
      });
    };
    runtime = await self.loadPyodide({
      indexURL: data.indexURL,
      env: { MPLBACKEND: "Agg" },
      jsglobals: Object.create(null),
    });
    const execute = runtime.runPython(PYTHON);
    failure = "Could not read the demo inputs.";
    const { params, images } = await prepareInputs(data.values);
    const packages = new Set(data.packages);
    const missing = [...packages].filter((name) => !loaded(name));
    if (missing.length) {
      failure = "Could not load " + missing.join(", ") + " in browser Python.";
      report("loading_packages", "Loading " + missing.join(", ") + "...");
      await runtime.loadPackage(missing);
      if (missing.some((name) => !loaded(name)))
        throw new Error("Package unavailable");
    }
    // Defense in depth alongside the inherited connect-src 'none' policy.
    // External API projects currently route to the server via Demo Doctor.
    if (!data.allowNetwork) {
      for (const name of [
        "fetch",
        "XMLHttpRequest",
        "WebSocket",
        "EventSource",
        "WebTransport",
        "Worker",
        "SharedWorker",
        "importScripts",
      ]) {
        Object.defineProperty(self, name, {
          value: undefined,
          configurable: false,
          writable: false,
        });
      }
    }
    report("running", "Running on your device...");
    const start = performance.now();
    failure = "Browser Python could not complete this run.";
    const result = JSON.parse(
      execute(
        JSON.stringify({
          blocks: data.blocks,
          files: data.files,
          spec: data.spec,
          notebook: data.notebook,
          params,
          images,
          env: data.env,
          pillow: loaded("pillow"),
          matplotlib: packages.has("matplotlib"),
        }),
      ),
    );
    if (result.error) return report("error", result.error);
    self.postMessage({
      status: "done",
      detail: "Finished on your device.",
      outputs: result.outputs,
      receipt: {
        provenance: "live_browser",
        engine: "Browser WASM (Pyodide)",
        runtime: "Python " + result.version + " · WebAssembly (your device)",
        packages: [...packages],
        elapsed_ms: Math.round(performance.now() - start),
        revision: String(data.projectRev || ""),
        cached: false,
      },
    });
  } catch {
    report("error", failure);
  }
};

const PYTHON = String.raw`
import ast, base64, builtins, contextlib, importlib, io, json, os, re, shutil, sys, warnings
from pathlib import Path

ROOT = Path("/work")

class OutputLog(io.StringIO):
    def write(self, text):
        super().write(text[:max(0, 10000 - self.tell())])
        return len(text)

def project_path(name):
    path = ROOT / name
    if not name or Path(name).is_absolute() or ".." in path.parts or path == ROOT:
        raise ValueError("Invalid project path.")
    return path

def run(data):
    spec = data.get("spec") or {}
    blocks = data["blocks"]
    params = data["params"]
    entry = project_path(spec.get("entry") or "demo.py")
    notebook = data.get("notebook", entry.suffix == ".ipynb" or len(blocks) > 1)
    for file in data["files"]:
        path = project_path(file["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        if file.get("binary"):
            path.write_bytes(base64.b64decode(file["content"].split(",")[-1]))
        else:
            path.write_text(file["content"], encoding="utf-8")
    entry.parent.mkdir(parents=True, exist_ok=True)
    os.chdir(entry.parent)
    sys.path[:0] = [str(entry.parent), str(ROOT)]
    sys.argv = [entry.name]
    importlib.invalidate_caches()

    Image = None
    if data["pillow"]:
        from PIL import Image
    photo = None
    for name, payload in data["images"].items():
        if not name.isidentifier():
            raise ValueError("Invalid image input name.")
        path = ROOT / ("_input_" + name + ".png")
        photo = Image.open(io.BytesIO(base64.b64decode(payload))).convert("RGB")
        photo.thumbnail((1280, 1280))
        photo.save(path, compress_level=1)
        arg = spec.get("imageArg") or name
        if spec.get("imageArg") or not spec.get("media"):
            params[arg] = photo if arg in ("image", "img", "drawing") else str(path)
    if spec.get("media") and photo is None:
        raise ValueError("Choose an image first.")

    items = []
    image_bytes = 0
    def picture(im, caption=""):
        nonlocal image_bytes
        if len(items) >= 16:
            return
        im = im.copy()
        im.thumbnail((1280, 1000))
        if im.mode not in ("RGB", "RGBA", "L", "LA", "P", "1", "I"):
            im = im.convert("RGBA")
        buf = io.BytesIO()
        im.save(buf, "PNG", compress_level=1)
        png = base64.b64encode(buf.getvalue()).decode()
        image_bytes += len(png)
        if image_bytes > 8 * 1024**2:
            raise ValueError("The result is too large. Try fewer or smaller images.")
        items.append({"kind": "image", "png": png, "caption": caption})

    def show(value):
        if value is None or len(items) >= 16:
            return
        np = sys.modules.get("numpy")
        def is_array(x):
            return np is not None and isinstance(x, np.ndarray)
        def is_image(x):
            return Image is not None and isinstance(x, Image.Image)
        if is_image(value):
            picture(value)
        elif (is_array(value) and value.dtype == np.uint8 and Image is not None
              and (value.ndim == 2 or (value.ndim == 3 and value.shape[2] in (3, 4)))):
            picture(Image.fromarray(value))
        elif isinstance(value, dict):
            for key, item in list(value.items())[:10]:
                show(f"{key}: {item}")
        elif isinstance(value, tuple) and any(is_image(x) or is_array(x) for x in value):
            for item in value[:8]:
                show(item)
        elif not type(value).__module__.startswith("matplotlib"):
            text = str(value).strip()[:10000]
            if text and not re.match(r"^\[?<matplotlib\.", text):
                items.append({"kind": "text", "text": text})

    def figures(*args, **kwargs):
        plt = sys.modules.get("matplotlib.pyplot")
        if plt:
            for num in plt.get_fignums()[:5]:
                fig = plt.figure(num)
                buf = io.BytesIO()
                fig.savefig(buf, format="png", dpi=110)
                plt.close(num)
                picture(Image.open(buf), f"Figure {num}")

    trees = [ast.parse(re.sub(r"(?m)^[ \t]*[%!].*$", "", src)) for src in blocks]
    function = spec.get("function")
    if not function and any(isinstance(n, ast.FunctionDef) and n.name == "demo"
                            for tree in trees for n in tree.body):
        function = "demo"
    fields = spec.get("fields", [])
    def chosen(kind):
        return {f["name"]: params.get(f["name"], f.get("value"))
                for f in fields if f.get("kind") == kind}

    variables = chosen("variable") if fields or function else params.copy()
    keywords = chosen("keyword")
    prompts = iter(chosen("prompt").values())
    class Tune(ast.NodeTransformer):
        def visit_keyword(self, node):
            if node.arg in keywords and isinstance(node.value, ast.Constant):
                node.value = ast.Constant(keywords[node.arg])
            return node

    scope = {"__name__": "vault_demo" if function else "__main__",
             "__file__": str(entry), "display": show}
    before = {p: p.stat().st_mtime_ns for p in ROOT.rglob("*") if p.is_file()}
    with contextlib.ExitStack() as stack:
        def patch(obj, attr, value):
            stack.callback(setattr, obj, attr, getattr(obj, attr))
            setattr(obj, attr, value)
        patch(builtins, "input", lambda *args: next(prompts, ""))
        if Image:
            patch(Image.Image, "show", lambda im, *a, **kw: picture(im))
            if photo is not None and spec.get("media") == "image" and not spec.get("imageArg"):
                original = Image.open
                primary = spec.get("imageName")
                def read(src, *args, **kwargs):
                    if isinstance(src, (str, Path)) and (not primary or str(src) == primary):
                        return photo.copy()
                    return original(src, *args, **kwargs)
                patch(Image, "open", read)
        if data["matplotlib"]:
            import matplotlib.pyplot as plt
            patch(plt, "show", figures)
            stack.callback(plt.close, "all")
        log = stack.enter_context(contextlib.redirect_stdout(OutputLog()))
        def flush():
            show(log.getvalue())
            log.seek(0)
            log.truncate(0)
        for tree, src in zip(trees, blocks):
            Tune().visit(tree)
            for node in tree.body:
                if isinstance(node, (ast.Assign, ast.AnnAssign)):
                    target = node.targets[0] if isinstance(node, ast.Assign) else node.target
                    key = getattr(target, "id", "")
                    if key in variables and isinstance(node.value, ast.Constant):
                        node.value = ast.Constant(variables.pop(key))
            if notebook and tree.body and isinstance(tree.body[-1], ast.Expr) and not src.rstrip().endswith(";"):
                last = tree.body[-1]
                last.value = ast.Call(ast.Name("display", ast.Load()), [last.value], [])
            exec(compile(ast.fix_missing_locations(tree), entry.name, "exec"), scope)
            flush()
            figures()
        if function:
            args = chosen("argument") if fields else params
            if spec.get("imageArg"):
                args[spec["imageArg"]] = params[spec["imageArg"]]
            result = scope[function](**args)
            flush()
            show(result)
            figures()
        for file in ROOT.rglob("*"):
            if (file.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
                and file.is_file() and not file.is_symlink()
                and before.get(file) != file.stat().st_mtime_ns):
                picture(Image.open(io.BytesIO(file.read_bytes())), file.name)
    return items

def execute(raw):
    data = json.loads(raw)
    env = data.get("env") or {}
    old_env, cwd, path, argv = dict(os.environ), os.getcwd(), sys.path[:], sys.argv
    try:
        ROOT.mkdir()
        os.environ.update(env)
        os.environ["MPLBACKEND"] = "Agg"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            outputs = run(data)
        result = {"outputs": outputs, "version": sys.version.split()[0]}
    except ModuleNotFoundError as exc:
        result = {"error": f"This project needs {exc.name}, which is missing from the demo runtime."}
    except FileNotFoundError as exc:
        result = {"error": f"Missing project file: {exc.filename}. Include the data with the project."}
    except BaseException as exc:
        result = {"error": f"{type(exc).__name__}: {str(exc)[:280]}"}
    finally:
        os.environ.clear()
        os.environ.update(old_env)
        os.chdir(cwd)
        sys.path[:], sys.argv = path, argv
        for name, module in list(sys.modules.items()):
            if str(getattr(module, "__file__", "")).startswith("/work/"):
                del sys.modules[name]
        shutil.rmtree(ROOT, ignore_errors=True)
    for item in [result, *result.get("outputs", [])]:
        for key in ("text", "error", "caption"):
            if key in item:
                for secret in env.values():
                    if secret:
                        item[key] = item[key].replace(secret, "[redacted]")
    return json.dumps(result)

execute
`;
