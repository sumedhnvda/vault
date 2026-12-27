import type { ExecutionReceipt } from "./ReceiptBar";

export interface BrowserRunRequest {
  blocks: string[];
  /** Binary content is base64, optionally prefixed with a data URL header. */
  files: { path: string; content: string; binary?: boolean }[];
  /** Image inputs accept data URLs, Blob, ArrayBuffer or Uint8Array. */
  values: Record<string, unknown>;
  packages: string[];
  env?: Record<string, string>;
  projectRev?: string;
  timeoutMs?: number;
  allowNetwork?: boolean;
  /** Optional metadata from demo.form_for for script and notebook controls. */
  spec?: {
    entry?: string;
    function?: string;
    media?: "image" | "drawing";
    imageArg?: string;
    imageName?: string;
    fields?: {
      name: string;
      kind?: "argument" | "variable" | "keyword" | "prompt";
      value?: unknown;
    }[];
  };
  notebook?: boolean;
}

export interface BrowserRunProgress {
  status: "loading_runtime" | "loading_packages" | "running" | "done" | "error";
  detail: string;
}

// Stage consumes text and raw png. New callers can use kind and src directly.
export type BrowserOutput =
  | { kind: "text"; text: string }
  | { kind: "image"; src: string; png: string; caption: string };

export interface BrowserRunResult {
  outputs: BrowserOutput[];
  receipt: ExecutionReceipt & {
    provenance: "live_browser";
    engine: string;
    runtime: string;
    packages: string[];
    elapsed_ms: number;
    revision: string;
    cached: false;
  };
}

let cancel: (() => void) | undefined;

export function isBrowserRuntimeSupported(): boolean {
  return (
    typeof Worker === "function" &&
    typeof WebAssembly === "object" &&
    typeof HTMLIFrameElement !== "undefined" &&
    "sandbox" in HTMLIFrameElement.prototype
  );
}

export function resetBrowserWorker(): void {
  cancel?.();
}

// Download runtime assets before sending any inputs into the frame. There is
// intentionally no URL/fetch RPC from untrusted Python to the signed-in page.
const runtimeUrl = new URL(
  import.meta.env.VITE_PYODIDE_URL ||
    "https://cdn.jsdelivr.net/pyodide/v0.27.5/full/pyodide.js",
  location.href,
);
const base = new URL(".", runtimeUrl);

// Only text and PNG data are allowed to cross into the reader. In
// particular, worker messages must never supply URLs or Vault image paths.
function browserResult(data: BrowserRunResult): BrowserRunResult {
  if (!Array.isArray(data.outputs) || data.outputs.length > 16)
    throw new Error("Invalid browser output.");
  const outputs = data.outputs.map((item): BrowserOutput => {
    if (
      item.kind === "text" &&
      typeof item.text === "string" &&
      item.text.length <= 10000
    )
      return { kind: "text", text: item.text };
    if (
      item.kind === "image" &&
      typeof item.png === "string" &&
      item.png.length <= 8 * 1024 ** 2 &&
      item.png.startsWith("iVBORw0KGgo") &&
      typeof item.caption === "string"
    )
      return {
        kind: "image",
        caption: item.caption.slice(0, 500),
        png: item.png,
        src: "data:image/png;base64," + item.png,
      };
    throw new Error("Invalid browser output.");
  });
  const { runtime, packages, elapsed_ms, revision } = data.receipt;
  if (
    typeof runtime !== "string" ||
    !Array.isArray(packages) ||
    !packages.every((name) => typeof name === "string") ||
    !Number.isFinite(elapsed_ms) ||
    typeof revision !== "string"
  )
    throw new Error("Invalid browser receipt.");
  return {
    outputs,
    receipt: {
      provenance: "live_browser",
      engine: "Browser WASM (Pyodide)",
      runtime,
      packages,
      elapsed_ms,
      revision,
      cached: false,
    },
  };
}

// Cache verified runtime/package bytes in memory so subsequent runs skip
// re-fetching, re-hashing SRI digests, and re-parsing pyodide-lock.json.
const runtimeBytesCache = new Map<string, Uint8Array>();
let cachedLockPackages: Record<
  string,
  { file_name: string; sha256: string; depends: string[] }
> | null = null;

async function prepareRuntime(
  req: BrowserRunRequest,
  signal: AbortSignal,
  progress?: (p: BrowserRunProgress) => void,
) {
  async function download(url: URL, integrity?: string): Promise<ArrayBuffer> {
    const cacheKey = url.href + "|" + (integrity || "");
    const hit = runtimeBytesCache.get(cacheKey);
    if (hit) return hit.slice().buffer;
    const response = await fetch(url, {
      credentials: "omit",
      redirect: "error",
      signal,
      integrity,
    });
    if (!response.ok) throw new Error("Runtime unavailable");
    const buf = await response.arrayBuffer();
    runtimeBytesCache.set(cacheKey, new Uint8Array(buf));
    return buf.slice(0);
  }
  const packages = new Set(
    req.packages.map((name) => {
      const normalized = name.toLowerCase().replaceAll("_", "-");
      return normalized === "sklearn"
        ? "scikit-learn"
        : normalized === "pil"
          ? "pillow"
          : normalized;
    }),
  );
  if (
    req.spec?.media ||
    packages.has("numpy") ||
    packages.has("matplotlib") ||
    req.blocks.some((source) => /\.(png|jpe?g|webp)\b/i.test(source)) ||
    Object.values(req.values).some(
      (v) =>
        v instanceof Blob ||
        v instanceof ArrayBuffer ||
        ArrayBuffer.isView(v) ||
        (typeof v === "string" && v.startsWith("data:image/")),
    )
  )
    packages.add("pillow");
  const assets: Record<string, ArrayBuffer> = {};
  async function asset(name: string, integrity?: string) {
    if (!/^[a-zA-Z0-9_+.-]+$/.test(name))
      throw new Error("Invalid runtime file");
    assets[name] = await download(new URL(name, base), integrity);
  }
  const [loader, asm, worker] = await Promise.all([
    download(runtimeUrl),
    download(new URL("pyodide.asm.js", base)),
    download(new URL("/pyodide-worker.js", location.href)),
    asset("pyodide-lock.json"),
    asset("pyodide.asm.wasm"),
    asset("python_stdlib.zip"),
  ]);
  if (packages.size) {
    progress?.({
      status: "loading_packages",
      detail: "Loading " + [...packages].join(", ") + "...",
    });
    const lock =
      cachedLockPackages ??
      (cachedLockPackages = JSON.parse(
        new TextDecoder().decode(assets["pyodide-lock.json"]),
      ).packages);
    const required = new Set(packages);
    for (const name of required) {
      if (!Object.hasOwn(lock, name)) throw new Error("Unknown Python package");
      for (const dep of lock[name].depends) required.add(dep);
    }
    await Promise.all(
      [...required].map((name) => {
        const { file_name, sha256 } = lock[name];
        const digest = sha256
          .match(/../g)
          .map((byte: string) => parseInt(byte, 16));
        return asset(
          file_name,
          "sha256-" + btoa(String.fromCharCode(...digest)),
        );
      }),
    );
  }
  return {
    scripts: [loader, "\n", asm, "\n", worker],
    assets,
    packages: [...packages],
  };
}

export async function runInBrowser(
  req: BrowserRunRequest,
  onProgress?: (p: BrowserRunProgress) => void,
  signal?: AbortSignal,
): Promise<BrowserRunResult> {
  if (!isBrowserRuntimeSupported())
    throw new Error("This browser cannot run Python.");
  if (cancel) throw new Error("A browser demo is already running.");
  if (signal?.aborted) throw new Error("Browser run cancelled.");
  const frame = document.createElement("iframe");
  frame.hidden = true;
  frame.setAttribute("sandbox", "allow-scripts");
  frame.setAttribute("credentialless", "");
  frame.referrerPolicy = "no-referrer";
  frame.src = "/pyodide-sandbox.html";
  const id = crypto.getRandomValues(new Uint32Array(4)).join("-");
  const controller = new AbortController();
  return new Promise((resolve, reject) => {
    const timer = setTimeout(
      () =>
        fail("This demo took too long on your device. Try a smaller input."),
      req.timeoutMs ?? 25_000,
    );
    let started = false;
    function finish() {
      clearTimeout(timer);
      controller.abort();
      window.removeEventListener("message", receive);
      signal?.removeEventListener("abort", stop);
      frame.remove();
      cancel = undefined;
    }
    function fail(detail: string) {
      if (controller.signal.aborted) return;
      finish();
      reject(new Error(detail));
      onProgress?.({ status: "error", detail });
    }
    function stop() {
      fail("Browser run cancelled.");
    }
    async function receive(event: MessageEvent) {
      if (event.source !== frame.contentWindow || event.origin !== "null")
        return;
      const data = event.data;
      if (!started && data?.type === "vault-sandbox-ready") {
        started = true;
        try {
          const { scripts, assets, packages } = await prepareRuntime(
            req,
            controller.signal,
            onProgress,
          );
          frame.contentWindow?.postMessage(
            {
              type: "vault-run",
              id,
              scripts,
              assets,
              request: { ...req, packages, indexURL: base.href },
            },
            "*",
            Object.values(assets),
          );
        } catch {
          fail(
            "Could not load browser Python or its packages. Check your connection and try again.",
          );
        }
        return;
      }
      if (!started || data?.id !== id) return;
      const { status, detail } = data;
      if (typeof detail !== "string" || detail.length > 4000)
        return fail("Invalid browser message.");
      if (status === "error") return fail(detail);
      if (status === "done") {
        try {
          const result = browserResult(data);
          finish();
          resolve(result);
        } catch {
          return fail("Could not read the browser result.");
        }
      }
      onProgress?.({ status, detail });
    }
    cancel = stop;
    signal?.addEventListener("abort", stop, { once: true });
    window.addEventListener("message", receive);
    onProgress?.({
      status: "loading_runtime",
      detail: "Starting browser Python...",
    });
    frame.onerror = () => fail("Could not open the browser sandbox.");
    document.body.appendChild(frame);
  });
}
