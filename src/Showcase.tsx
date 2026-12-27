import {
  useEffect,
  useRef,
  useState,
  type ReactNode,
  type CSSProperties,
} from "react";
import {
  Play,
  RotateCcw,
  ImagePlus,
  LoaderCircle,
  ChartNoAxesCombined,
  Eraser,
  ChevronLeft,
  ChevronRight,
  ChevronDown,
  MoveHorizontal,
  Download,
  CheckCircle2,
} from "lucide-react";
import {
  api,
  ApiError,
  formatBytes,
  img,
  type Full,
  type ElementSpec,
  type ModelStatus,
  type Value,
} from "./common";
import {
  isBrowserRuntimeSupported,
  runInBrowser,
  type BrowserRunRequest,
} from "./pyodideRunner";
import type {
  ApiMode,
  ApiRequirement,
  DoctorReport,
  EngineMode,
  AiReview,
} from "./DoctorPanel";
import { ReceiptBar, type ExecutionReceipt } from "./ReceiptBar";
import "./showcase.css";

type Output = { text?: string; png?: string; image?: string; caption?: string };
export type PinnedRun = {
  id: string;
  label: string;
  inputs?: Record<string, Value>;
  values?: Record<string, Value>;
  outputs?: Output[];
  items?: Output[];
  receipt?: ExecutionReceipt;
};
export type DemoProject = Full & {
  doctor?: DoctorReport;
  ai_review?: AiReview | null;
  ai_review_used?: boolean;
  api_requirements?: ApiRequirement[];
  api_mode?: ApiMode;
  engine_mode?: EngineMode;
  revision?: { number: number; hash?: string; can_rollback: boolean };
  pinned_runs?: PinnedRun[];
};

// Pins are supplied by project creators. Do not interpret arbitrary
// fields as Vault image paths or pass non-scalar data to React.
function safePins(pins: PinnedRun[] = []): PinnedRun[] {
  return pins.map((pin) => {
    const outputs = (pin.outputs || pin.items || []).flatMap(
      (item): Output[] => {
        if (typeof item.text === "string") return [{ text: item.text }];
        const caption =
          typeof item.caption === "string" ? item.caption : undefined;
        if (typeof item.png === "string") return [{ png: item.png, caption }];
        if (typeof item.image === "string" && /^\d+$/.test(item.image))
          return [{ image: item.image, caption }];
        return [];
      },
    );
    return { ...pin, outputs };
  });
}

function requirements(p: DemoProject) {
  return p.api_requirements ?? p.doctor?.api_requirements ?? [];
}
export function demoEngine(p: DemoProject) {
  if (!p.live || (requirements(p).length && p.api_mode !== "visitor"))
    return null;
  if (
    p.engine_mode !== "server" &&
    p.doctor?.engine.eligible_browser &&
    isBrowserRuntimeSupported()
  )
    return "browser";
  return p.available && !p.pauseLiveRuns ? "server" : null;
}
function storedKey(name: string) {
  try {
    return sessionStorage.getItem("vault_api_key_" + name) || "";
  } catch {
    return "";
  }
}

async function runCloud(
  id: string,
  body: FormData,
  keys: Record<string, string>,
  signal: AbortSignal,
) {
  const res = await fetch("/api/projects/" + id + "/run", {
    method: "POST",
    body,
    signal,
    redirect: "error",
    headers: {
      "X-Vault": "1",
      ...(Object.keys(keys).length
        ? { "X-Vault-Api-Keys": JSON.stringify(keys) }
        : {}),
    },
  });
  const result = await res
    .json()
    .catch(() => ({ error: "Vault could not read the result." }));
  if (!res.ok || result.error)
    throw new ApiError(
      result.error || "Could not run this demo.",
      res.status,
      result.code,
    );
  return result;
}

function plainGuide(p: Full) {
  const file = p.files.find((f) => f.path === p.demo.entry);
  const names = [
    ...(file?.steps || []),
    ...(file?.cells?.flatMap((c) => c.steps || []) || []),
  ].map((s) => s.name);
  const has = (name: string) => names.includes(name);
  if (p.demo.help) return p.demo.help;
  if (has("KMeans"))
    return "Each dot is a data point. Choose how many groups to look for and see which points belong together. Points in the same group are more alike.";
  if (has("cosine_similarity") && has("TfidfVectorizer"))
    return "Try two sentences with a few words in common. The score goes up when they share important words. Similar meanings with different words can still score low.";
  if (has("MLPRegressor") && p.demo.fields.some((f) => f.name === "noise"))
    return "Can a network learn a smooth wave from scattered measurements? Add noise, then compare the line it learns against the original.";
  if (has("Canny"))
    return "See how changes in brightness reveal the outlines of objects. Try a photo with strong shadows.";
  if (has("LinearRegression"))
    return "The model finds a straight line that best fits the examples. Run it to see what it predicts.";
  return p.summary;
}
export function introText(p: Full) {
  return demoEngine(p) ? p.design?.layout.intro || plainGuide(p) : p.summary;
}

function Drawing({
  onChange,
}: {
  onChange: (canvas: HTMLCanvasElement | null) => void;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  const draw = useRef(false);
  const [drawn, setDrawn] = useState(false);
  function clear() {
    const c = ref.current!,
      ctx = c.getContext("2d")!;
    ctx.fillStyle = "black";
    ctx.fillRect(0, 0, 280, 280);
    setDrawn(false);
    onChange(null);
  }
  useEffect(clear, []);
  function point(e: React.PointerEvent<HTMLCanvasElement>, start = false) {
    const c = e.currentTarget,
      r = c.getBoundingClientRect(),
      ctx = c.getContext("2d")!;
    const x = ((e.clientX - r.left) * 280) / r.width,
      y = ((e.clientY - r.top) * 280) / r.height;
    ctx.lineWidth = 24;
    ctx.strokeStyle = "white";
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    if (start) {
      ctx.beginPath();
      ctx.moveTo(x, y);
    }
    ctx.lineTo(x + 0.001, y + 0.001);
    ctx.stroke();
    setDrawn(true);
    onChange(c);
  }
  return (
    <div className="sketch">
      <div className="sketch-frame">
        <canvas
          ref={ref}
          aria-label="Drawing area"
          width="280"
          height="280"
          onPointerDown={(e) => {
            draw.current = true;
            e.currentTarget.setPointerCapture(e.pointerId);
            point(e, true);
          }}
          onPointerMove={(e) => {
            if (draw.current) point(e);
          }}
          onPointerUp={() => (draw.current = false)}
          onPointerCancel={() => (draw.current = false)}
        />
        {!drawn && (
          <span className="sketch-cue" aria-hidden="true">
            Draw here
          </span>
        )}
      </div>
      <button className="back" type="button" onClick={clear}>
        <Eraser />
        Clear drawing
      </button>
    </div>
  );
}

function CompareSlider({
  original,
  result,
}: {
  original: string;
  result: string;
}) {
  const [split, setSplit] = useState(50);
  return (
    <div className="wipe-stage">
      <img className="output-image" alt="Original image" src={original} />
      <img
        className="output-image wipe-top"
        alt="Generated result"
        src={result}
        style={{ clipPath: `inset(0 ${100 - split}% 0 0)` }}
      />
      <div
        className="wipe-line"
        aria-hidden="true"
        style={{ left: `${split}%` }}
      >
        <span className="wipe-handle">
          <MoveHorizontal />
        </span>
      </div>
      <span className="wipe-tag wipe-left" aria-hidden="true">
        Result
      </span>
      <span className="wipe-tag wipe-right" aria-hidden="true">
        Original
      </span>
      <input
        type="range"
        className="wipe-input"
        min={0}
        max={100}
        value={split}
        aria-label="Compare result and original"
        onChange={(e) => setSplit(e.target.valueAsNumber)}
      />
    </div>
  );
}

function saved(p: Full) {
  const out: Output[] = [];
  for (const f of p.files) {
    let caption = "";
    for (const cell of f.cells || []) {
      if (cell.kind === "markdown")
        caption = cell.source.match(/^#{1,4} +(.+)$/m)?.[1] || "";
      for (const item of cell.outputs) out.push({ ...item, caption });
    }
  }
  if (!out.length && p.previewOutputs?.length) {
    for (const item of p.previewOutputs) out.push(item);
  }
  for (const f of p.files)
    if (f.image !== undefined && f.image !== p.demo.example)
      out.push({ image: f.image });
  if (!out.length && p.cover !== "") out.push({ image: p.cover });
  return out;
}

function Stage({
  p,
  items,
  busy,
  error,
  progress,
  ran,
  stale,
  original,
}: {
  p: Full;
  items: Output[];
  busy: boolean;
  error: string;
  progress: string;
  ran: boolean;
  stale: boolean;
  original?: string;
}) {
  const [index, select] = useState(0),
    [mode, setMode] = useState<"result" | "compare" | "original">("result");
  const pictures = items.filter((i) => i.image != null || i.png);
  if (ran && p.demo.media === "drawing") pictures.reverse();
  const display = pictures.length
    ? pictures
    : items.filter((i) => i.text?.trim());
  const current = display[index] || display[0];
  const visual = current?.png
    ? "data:image/png;base64," + current.png
    : current?.image != null
      ? img(p, current.image)
      : undefined;
  const lines = items.flatMap((i) => i.text?.split("\n") || []);
  const metrics = lines
    .filter((line) =>
      /^[\w .()-]{1,44}:\s*(?:-?\d+(?:\.\d+)?%?|[\w .'-]{1,36})$/.test(
        line.trim(),
      ),
    )
    .map((line) => line.trim())
    .slice(0, 4);
  const raw = items
    .filter((o) => o.text)
    .map((i) =>
      i
        .text!.split("\n")
        .filter((s) => !metrics.includes(s.trim()))
        .join("\n"),
    )
    .filter(Boolean);
  const [details, expand] = useState(false);
  const canCompare = !!(ran && visual && original && p.demo.media === "image");
  return (
    <div className="stage" aria-live="polite">
      <div className="row between stage-title">
        <div className="row stage-heading">
          <h3>
            {busy
              ? "Running…"
              : ran
                ? "Your result"
                : current
                  ? "Saved example"
                  : "Result"}
          </h3>
          {stale && ran && !busy && (
            <span className="stale-badge">Inputs changed</span>
          )}
        </div>
        {display.length > 1 && (pictures.length > 0 || !metrics.length) && (
          <div className="row pager">
            <button
              type="button"
              className="icon"
              aria-label="Previous result"
              onClick={() =>
                select((index + display.length - 1) % display.length)
              }
            >
              <ChevronLeft />
            </button>
            <span>
              {index + 1} / {display.length}
            </span>
            <button
              type="button"
              className="icon"
              aria-label="Next result"
              onClick={() => select((index + 1) % display.length)}
            >
              <ChevronRight />
            </button>
          </div>
        )}
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {busy ? (
        <div className="waiting">
          <LoaderCircle className="spin" />
          <p>{progress || "Running the project with your inputs…"}</p>
        </div>
      ) : (
        <>
          {metrics.length > 0 && (
            <div className="readouts">
              {metrics.map((s, i) => {
                const cut = s.indexOf(":");
                return (
                  <div key={i}>
                    <small>{s.slice(0, cut).trim()}</small>
                    <strong>{s.slice(cut + 1).trim()}</strong>
                  </div>
                );
              })}
            </div>
          )}
          {visual &&
            (canCompare && mode === "compare" ? (
              <CompareSlider original={original!} result={visual} />
            ) : (
              <img
                className="output-image"
                alt={
                  mode === "original"
                    ? "Original image"
                    : ran
                      ? "Generated result"
                      : "Saved example"
                }
                src={mode === "original" && original ? original : visual}
              />
            ))}
          {canCompare && (
            <div className="compare row">
              {(
                [
                  ["result", "Result"],
                  ["compare", "Compare"],
                  ["original", "Original"],
                ] as const
              ).map(([id, label]) => (
                <button
                  type="button"
                  key={id}
                  aria-pressed={mode === id}
                  onClick={() => setMode(id)}
                >
                  {label}
                </button>
              ))}
            </div>
          )}
          {current?.caption && current.caption !== p.title && (
            <p className="stage-caption">{current.caption}</p>
          )}
          {!items.length && !error && (
            <div className="waiting">
              <ChartNoAxesCombined />
              <p>
                {ran
                  ? "The project finished without returning a displayable result."
                  : "Run the experiment to see its result here."}
              </p>
            </div>
          )}
          {raw.length > 0 &&
            (!visual && !metrics.length ? (
              <pre>{current?.text}</pre>
            ) : (
              <>
                <button
                  className="details-toggle"
                  type="button"
                  aria-expanded={details}
                  onClick={() => expand(!details)}
                >
                  <ChevronDown className={details ? "open" : ""} />
                  {details ? "Hide details" : "Show details"}
                </button>
                {details && <pre>{raw.join("\n\n")}</pre>}
              </>
            ))}
        </>
      )}
    </div>
  );
}

export default function Showcase({
  p,
  canPin = false,
  onPinsChange,
}: {
  p: DemoProject;
  canPin?: boolean;
  onPinsChange?: (pins: PinnedRun[]) => void;
}) {
  const spec = p.demo;
  const engine = demoEngine(p);
  const browser = engine === "browser";
  const required = requirements(p);
  const savedOnly = !!required.length && p.api_mode !== "visitor";
  const [keys, setKeys] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      required.map(({ env_var }) => [env_var, storedKey(env_var)]),
    ),
  );
  const [trusted, setTrusted] = useState(false);
  const [pins, setPins] = useState(() => safePins(p.pinned_runs));
  const [selected, choose] = useState<PinnedRun | undefined>(() => {
    const id = new URLSearchParams(location.search).get("example");
    return pins.find((pin) => pin.id === id) || pins[0];
  });
  const initial = (pin?: PinnedRun) => {
    const supplied = pin?.inputs ?? pin?.values;
    return Object.fromEntries(
      spec.fields.map((f) => {
        const value = supplied?.[f.name];
        return [f.name, typeof value === typeof f.value ? value! : f.value];
      }),
    );
  };
  const [values, set] = useState<Record<string, Value>>(() =>
    initial(selected),
  );
  const [receipt, setReceipt] = useState<ExecutionReceipt>();
  const [progress, setProgress] = useState("");
  const [recovery, setRecovery] = useState<"busy" | "fallback">();
  const [pinning, setPinning] = useState(false);
  const [pinLabel, setPinLabel] = useState<string>();
  const [pinError, setPinError] = useState("");
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  const [photo, upload] = useState<File>();
  const [preview, url] = useState("");
  const [canvas, ink] = useState<HTMLCanvasElement | null>(null);
  const [items, report] = useState<Output[] | null>(null);
  const [busy, wait] = useState(false),
    [error, err] = useState(""),
    [revision, bump] = useState(0),
    [runs, count] = useState(0),
    [stale, setStale] = useState(false),
    [dragging, setDragging] = useState(false);
  const [modelStatus, setModelStatus] = useState<ModelStatus[]>(
    p.modelStatus || [],
  );
  const [downloading, setDownloading] = useState(false);
  const [modelError, setModelError] = useState("");
  const [highLoad, setHighLoad] = useState("");
  const paused = !browser && (p.pauseLiveRuns || !!highLoad);
  const banner = ((browser && highLoad) || p.notice) && (
    <p className="notice guard-banner" role="status">
      {(browser && highLoad) || p.notice}
    </p>
  );
  useEffect(() => {
    setModelStatus(p.modelStatus || []);
  }, [p.id, p.modelStatus]);
  const uncachedModels = modelStatus.filter((m) => !m.cached);
  const needsModelDownload = !browser && uncachedModels.length > 0;
  async function acceptDownload() {
    if (downloading) return;
    setDownloading(true);
    setModelError("");
    try {
      const res = await api("projects/" + p.id + "/models/download", "POST");
      setModelStatus(res.models || []);
    } catch (e) {
      if (e instanceof ApiError && e.code === "HIGH_LOAD")
        setHighLoad(e.message);
      else setModelError((e as Error).message);
    } finally {
      setDownloading(false);
    }
  }
  const source =
    preview || (spec.example != null ? img(p, spec.example) : undefined);
  const active = !!engine;
  useEffect(() => {
    if (!photo) {
      url("");
      return;
    }
    const src = URL.createObjectURL(photo);
    url(src);
    return () => URL.revokeObjectURL(src);
  }, [photo]);
  function dirty() {
    setRecovery(undefined);
    setStale(true);
    setPinLabel(undefined);
    err("");
  }
  function change(name: string, value: Value) {
    set((old) => ({ ...old, [name]: value }));
    dirty();
  }
  function syncExampleUrl(id?: string) {
    if (!location.pathname.startsWith("/project/")) return;
    const url = new URL(location.href);
    if (id) url.searchParams.set("example", id);
    else url.searchParams.delete("example");
    history.replaceState(history.state, "", url);
  }
  function selectExample(pin?: PinnedRun) {
    if (busy || pinning) return;
    choose(pin);
    set(initial(pin));
    upload(undefined);
    ink(null);
    report(null);
    setReceipt(undefined);
    setStale(false);
    setRecovery(undefined);
    setPinError("");
    setPinLabel(undefined);
    err("");
    bump((r) => r + 1);
    syncExampleUrl(pin?.id);
  }
  async function updatePin(remove?: PinnedRun) {
    if (pinning || busy) return;
    setPinning(true);
    setPinError("");
    try {
      const path = "projects/" + p.id + "/pins";
      const result = remove
        ? await api(path + "/" + encodeURIComponent(remove.id), "DELETE")
        : await api(path, "POST", {
            label: pinLabel?.trim() || "Example " + (pins.length + 1),
            values,
            outputs: items,
            receipt,
          });
      const updated = safePins(result.pinned_runs);
      setPins(updated);
      onPinsChange?.(updated);
      selectExample(
        remove
          ? updated[0]
          : updated.find((pin) => !pins.some((old) => old.id === pin.id)) ||
              updated[0],
      );
    } catch (e) {
      setPinError((e as Error).message);
    } finally {
      setPinning(false);
    }
  }
  async function run(useBrowser = browser) {
    if (busy || pinning || !active || needsModelDownload) return;
    if (
      required.length &&
      (!trusted || required.some((r) => !keys[r.env_var]?.trim()))
    ) {
      err("Enter the required keys and confirm you trust this project first.");
      return;
    }
    if (spec.media === "drawing" && !canvas) {
      err("Draw something first.");
      return;
    }
    if (spec.media === "image" && !source) {
      err("Choose an image first.");
      return;
    }
    const { signal } = (controller.current = new AbortController());
    const env = Object.fromEntries(
      required.map(({ env_var }) => [env_var, keys[env_var].trim()]),
    );
    wait(true);
    err("");
    setRecovery(undefined);
    setPinError("");
    setPinLabel(undefined);
    setProgress(useBrowser ? "Starting browser Python..." : "");
    let initializing = useBrowser;
    try {
      let media: Blob | null = photo || null;
      if (canvas)
        media = await new Promise<Blob | null>((resolve) =>
          canvas.toBlob(resolve),
        );
      if (useBrowser) {
        const bundle: Pick<
          BrowserRunRequest,
          "blocks" | "files" | "notebook" | "packages"
        > & {
          controls?: BrowserRunRequest["spec"];
          revision?: string;
        } = await api("projects/" + p.id + "/bundle");
        if (
          bundle.revision &&
          p.revision?.hash &&
          bundle.revision !== p.revision.hash
        ) {
          initializing = false;
          throw new Error(
            "The project changed. Reload before running the new version.",
          );
        }
        // Studio can preview an entry point before the creator saves it.
        const override =
          p.canEdit && bundle.controls?.entry !== spec.entry
            ? p.files.find((f) => f.path === spec.entry)
            : undefined;
        if (!media && spec.media && source) {
          const image = await fetch(source, { signal, redirect: "error" });
          if (!image.ok) throw new Error("Could not open the example image.");
          media = await image.blob();
        }
        const result = await runInBrowser(
          {
            blocks: override
              ? (override.cells
                  ?.filter((c) => c.kind === "code")
                  .map((c) => c.source) ?? [override.text || ""])
              : bundle.blocks,
            files: bundle.files || [],
            packages: bundle.packages || p.doctor!.engine.pyodide_packages,
            spec: override ? spec : bundle.controls || spec,
            notebook: override ? !!override.cells : bundle.notebook,
            projectRev: bundle.revision || p.revision?.hash,
            values: media ? { ...values, _vault_input: media } : values,
            env,
            allowNetwork: required.length > 0,
          },
          ({ status, detail }) => {
            if (status === "running") initializing = false;
            setProgress(detail);
          },
          signal,
        );
        report(
          result.outputs.map((output) =>
            output.kind === "text"
              ? { text: output.text }
              : { png: output.png, caption: output.caption },
          ),
        );
        setReceipt(result.receipt);
      } else {
        const body = new FormData();
        body.set("entry", spec.entry);
        body.set("values", JSON.stringify(values));
        if (media) body.set("photo", media, photo?.name || "drawing.png");
        const response = await runCloud(p.id, body, env, signal);
        report(response.items);
        setReceipt(response.receipt || { provenance: "live_server" });
      }
      syncExampleUrl();
      choose(undefined);
      setStale(false);
      count((x) => x + 1);
      requestAnimationFrame(() => {
        const stage = document.querySelector(".showcase .stage");
        const bounds = stage?.getBoundingClientRect();
        if (bounds && (bounds.top < 0 || bounds.top > window.innerHeight - 180))
          stage?.scrollIntoView({ block: "start", behavior: "smooth" });
      });
    } catch (e) {
      if (signal.aborted) return;
      if (e instanceof ApiError && e.code === "HIGH_LOAD")
        setHighLoad(e.message);
      else if (
        e instanceof ApiError &&
        e.status === 503 &&
        e.code === "RUNNER_BUSY"
      )
        setRecovery("busy");
      else {
        if (initializing && p.available && !p.pauseLiveRuns && !highLoad)
          setRecovery("fallback");
        err((e as Error).message);
      }
    } finally {
      wait(false);
    }
  }
  const example = saved(p);
  const shown = items || selected?.outputs || selected?.items || example;
  const stage = (
    <div className="result-content">
      {!active && selected && spec.fields.length > 0 && (
        <dl className="example-inputs">
          {spec.fields.map((field) => (
            <div key={field.name}>
              <dt>{field.label}</dt>
              <dd>{String(values[field.name])}</dd>
            </div>
          ))}
        </dl>
      )}
      {pins.length > 0 && (
        <div className="examples" role="group" aria-label="Saved examples">
          <strong>Saved examples</strong>
          {pins.map((pin, i) => (
            <button
              key={pin.id}
              type="button"
              aria-pressed={pin.id === selected?.id}
              disabled={pinning}
              onClick={() => selectExample(pin)}
            >
              {pin.label || "Example " + (i + 1)}
            </button>
          ))}
          {canPin && selected && (
            <button
              type="button"
              disabled={pinning}
              onClick={() => updatePin(selected)}
            >
              Remove pin
            </button>
          )}
        </div>
      )}
      {recovery && (
        <div className="notice recovery" role="status">
          <p>
            {recovery === "busy"
              ? "The Cloud Sandbox is busy. Your inputs are still here."
              : error}
          </p>
          <button type="button" className="btn" onClick={() => run(false)}>
            {recovery === "busy" ? "Try again" : "Run on Cloud Sandbox instead"}
          </button>
        </div>
      )}
      <Stage
        key={runs + "-" + selected?.id + "-" + (items !== null)}
        p={p}
        items={shown}
        busy={busy}
        progress={progress}
        error={recovery ? "" : error}
        ran={items !== null}
        stale={stale}
        original={source}
      />
      {!busy && (shown.length > 0 || items) && (
        <ReceiptBar
          provenance={
            items
              ? receipt?.provenance || "live_server"
              : selected
                ? "recorded"
                : "notebook"
          }
          receipt={receipt || selected?.receipt}
          canPin={canPin && !!items?.length && !stale && pinLabel === undefined}
          onPin={() => setPinLabel("")}
          pinning={pinning}
          pinnedLabel={selected?.label}
        />
      )}
      {pinLabel !== undefined && !busy && (
        <div className="pin-editor notice">
          <label>
            Example name (optional)
            <input
              autoFocus
              maxLength={60}
              value={pinLabel}
              onChange={(e) => setPinLabel(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  updatePin();
                }
                if (e.key === "Escape") setPinLabel(undefined);
              }}
            />
          </label>
          <p>
            Visitors will see these inputs and outputs. Check for private
            information before saving.
          </p>
          <div className="row end">
            <button
              className="btn"
              type="button"
              onClick={() => setPinLabel(undefined)}
            >
              Cancel
            </button>
            <button
              type="button"
              className="btn primary"
              disabled={pinning}
              onClick={() => updatePin()}
            >
              {pinning ? "Saving…" : "Save example"}
            </button>
          </div>
        </div>
      )}
      {pinError && (
        <p className="error" role="alert">
          {pinError}
        </p>
      )}
    </div>
  );
  if (!active || paused)
    return (
      <section className="panel recorded">
        {banner}
        <h2>Project walkthrough</h2>
        <p role="status">
          {savedOnly
            ? "This demo displays saved results without live API calls."
            : paused && p.live
              ? highLoad ||
                "Live runs and model downloads are temporarily paused. You can still view saved outputs and read the code. Please check back in a few minutes."
              : p.live
                ? "Live runs are unavailable here."
                : "This project is presented as a walkthrough."}
        </p>
        {(items || shown.length > 0 || pins.length > 0) && stage}
        <div className="how">
          {p.files
            .flatMap((f) => f.cells?.filter((c) => c.kind === "markdown") || [])
            .slice(1, 7)
            .map((c, i) => (
              <p key={i}>{c.source.replace(/#+ /g, "")}</p>
            ))}
        </div>
      </section>
    );
  function render(n: ElementSpec, key = 0): ReactNode {
    const name = n.name || "";
    if (n.tag === "results")
      return (
        <div className="result-slot" key={key}>
          {stage}
        </div>
      );
    if (n.tag === "run")
      return (
        <div className="runrow row" key={key}>
          <button
            className="btn primary"
            type="submit"
            disabled={busy || downloading || needsModelDownload}
          >
            {busy ? (
              <LoaderCircle className="spin" />
            ) : (
              <Play fill="currentColor" />
            )}
            {busy
              ? "Running…"
              : needsModelDownload
                ? "Download model first"
                : n.label || "Run demo"}
          </button>
          <button
            className="icon"
            type="button"
            onClick={() => selectExample()}
            title="Reset inputs"
            aria-label="Reset inputs"
          >
            <RotateCcw />
          </button>
        </div>
      );
    if (n.tag === "media")
      return spec.media === "drawing" ? (
        <Drawing
          key={revision}
          onChange={(c) => {
            ink(c);
            dirty();
          }}
        />
      ) : (
        <div
          className={"media-input" + (dragging ? " over" : "")}
          key={key}
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            const file = Array.from(e.dataTransfer.files).find((f) =>
              /^image\/(png|jpeg|webp)$/i.test(f.type),
            );
            if (file) {
              dirty();
              upload(file);
            }
          }}
        >
          {source && <img src={source} alt="Input image" />}
          <label className="btn image-upload">
            <ImagePlus />
            {source ? "Try another image" : "Choose or drop image"}
            <input
              type="file"
              accept="image/png,image/jpeg,image/webp"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) {
                  dirty();
                  upload(file);
                }
                e.target.value = "";
              }}
            />
          </label>
          <small>
            Drop or upload a PNG, JPG or WebP — used only for this run.
          </small>
        </div>
      );
    if (n.tag === "field") {
      const field = spec.fields.find((f) => f.name === name);
      if (!field) return null;
      const type = n.step ? "range" : field.type,
        v = values[name],
        label = n.label || field.prompt || field.label;
      if (type === "checkbox")
        return (
          <label className="live-switch" key={key}>
            <input
              type="checkbox"
              checked={!!v}
              onChange={(e) => change(name, e.target.checked)}
            />
            {label}
          </label>
        );
      return (
        <label className={"control " + type} key={key}>
          <span className="row between">
            {label}
            {type === "range" && <output>{String(v)}</output>}
          </span>
          {n.options?.length ? (
            <select
              aria-label={label}
              value={String(v)}
              onChange={(e) => change(name, e.target.value)}
            >
              {n.options.map((opt) => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
          ) : n.multiline ? (
            <textarea
              rows={4}
              value={String(v)}
              onChange={(e) => change(name, e.target.value)}
            />
          ) : (
            <input
              aria-label={label}
              type={type}
              required={type === "number"}
              min={n.min ?? field.min}
              max={n.max ?? field.max}
              step={n.step ?? field.step ?? "any"}
              value={String(v)}
              onChange={(e) =>
                change(
                  name,
                  type === "text" || !e.target.value
                    ? e.target.value
                    : e.target.valueAsNumber,
                )
              }
            />
          )}
        </label>
      );
    }
    if (n.tag === "preset")
      return (
        <button
          type="button"
          key={key}
          className="btn preset"
          aria-pressed={n.value === values[name]}
          onClick={() => change(name, n.value ?? "")}
        >
          {n.label || String(n.value)}
        </button>
      );
    if (n.text != null) {
      const Tag =
        n.tag === "h2"
          ? "h2"
          : n.tag === "h3"
            ? "h3"
            : n.tag === "small"
              ? "small"
              : "p";
      return (
        <Tag key={key} className={"ui-" + n.tag}>
          {n.text}
        </Tag>
      );
    }
    return (
      <div
        key={key}
        className={"ui-" + n.tag}
        style={{ flexGrow: n.grow, gap: n.gap }}
      >
        {n.children?.map(render)}
      </div>
    );
  }
  const layout: ElementSpec = p.design?.layout || {
    tag: "page",
    children: [
      {
        tag: "row",
        children: [
          {
            tag: "panel",
            children: [
              {
                tag: "h3",
                text:
                  spec.media === "drawing"
                    ? "Draw a digit"
                    : spec.media
                      ? "Input image"
                      : spec.fields.length
                        ? "Your inputs"
                        : "Experiment",
              },
              ...(spec.media ? [{ tag: "media" }] : []),
              ...spec.fields.map((f) => ({ tag: "field", name: f.name })),
              ...(!spec.fields.length && !spec.media
                ? [
                    {
                      tag: "p",
                      text: "Run the project with its original settings to see what it produces.",
                    },
                  ]
                : []),
              { tag: "run" },
            ],
          },
          { tag: "panel", grow: 2, children: [{ tag: "results" }] },
        ],
      },
    ],
  };
  const totalModelBytes = modelStatus.reduce((a, m) => a + m.sizeBytes, 0);
  return (
    <form
      className="showcase"
      style={{ "--accent": layout.accent || "#4755e3" } as CSSProperties}
      onSubmit={(e) => {
        e.preventDefault();
        run();
      }}
    >
      {banner}
      {required.length > 0 && (
        <fieldset className="visitor-keys" disabled={busy || pinning}>
          <strong>Use your own API key</strong>
          <p>
            Stored only in your browser session — never saved on Vault.{" "}
            {browser
              ? "This project can read your key during the run."
              : "Your key is sent to the Cloud Sandbox for this run."}{" "}
            Provider charges may apply.
          </p>
          {required.map(({ env_var, label, hint_url }) => (
            <div key={env_var}>
              <label>
                {label} · {env_var}
                <input
                  type="password"
                  autoComplete="off"
                  required
                  value={keys[env_var] || ""}
                  onChange={(e) => {
                    const value = e.target.value;
                    setKeys((old) => ({ ...old, [env_var]: value }));
                    try {
                      if (value)
                        sessionStorage.setItem(
                          "vault_api_key_" + env_var,
                          value,
                        );
                      else
                        sessionStorage.removeItem("vault_api_key_" + env_var);
                    } catch {
                      /* Some third-party frames have no browser storage. */
                    }
                    dirty();
                  }}
                />
              </label>
              {hint_url?.startsWith("https://") && (
                <a href={hint_url} target="_blank" rel="noopener noreferrer">
                  Get a key ↗
                </a>
              )}
            </div>
          ))}
          <label className="live-switch">
            <input
              type="checkbox"
              required
              checked={trusted}
              onChange={(e) => setTrusted(e.target.checked)}
            />
            I trust this project to use my key.
          </label>
        </fieldset>
      )}
      {needsModelDownload && (
        <div className="model-banner" role="region" aria-label="Model download">
          <div className="model-banner-info">
            <div className="row">
              <Download />
              <h3>Model weights required</h3>
            </div>
            <p>
              This demo loads external model weights into the server cache
              before running inference. Confirm to download once and unlock the
              demo.
            </p>
            <div className="detected-inputs">
              {uncachedModels.map((m) => (
                <span key={m.path}>
                  {m.path}
                  {m.host ? ` · ${m.host}` : ""}
                </span>
              ))}
            </div>
            {modelError && (
              <p className="error" role="alert">
                {modelError}
              </p>
            )}
          </div>
          <button
            type="button"
            className="btn primary"
            disabled={downloading}
            onClick={acceptDownload}
          >
            {downloading ? <LoaderCircle className="spin" /> : <Download />}
            {downloading ? "Downloading weights…" : "Download & prepare model"}
          </button>
        </div>
      )}
      {!browser && !needsModelDownload && modelStatus.length > 0 && (
        <div className="model-ready row" role="status">
          <CheckCircle2 />
          <span>
            {modelStatus.length === 1
              ? `Model ready: ${modelStatus[0].path}`
              : `${modelStatus.length} models ready`}
            {totalModelBytes > 0 ? ` · ${formatBytes(totalModelBytes)}` : ""}
          </span>
        </div>
      )}
      <fieldset disabled={busy || downloading || pinning}>
        {render(layout)}
      </fieldset>
    </form>
  );
}
