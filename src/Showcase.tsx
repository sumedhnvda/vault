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
import "./showcase.css";

type Output = { text?: string; png?: string; image?: string; caption?: string };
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
  return p.live && p.available
    ? p.design?.layout.intro || plainGuide(p)
    : p.summary;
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
  ran,
  stale,
  original,
}: {
  p: Full;
  items: Output[];
  busy: boolean;
  error: string;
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
          <p>Running the project with your inputs…</p>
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

export default function Showcase({ p }: { p: Full }) {
  const spec = p.demo;
  const initial = () =>
    Object.fromEntries(spec.fields.map((f) => [f.name, f.value]));
  const [values, set] = useState<Record<string, Value>>(initial);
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
  const paused = p.pauseLiveRuns || !!highLoad;
  const banner = p.notice && (
    <p className="notice guard-banner" role="status">
      {p.notice}
    </p>
  );
  useEffect(() => {
    setModelStatus(p.modelStatus || []);
  }, [p.id, p.modelStatus]);
  const uncachedModels = modelStatus.filter((m) => !m.cached);
  const needsModelDownload = uncachedModels.length > 0;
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
  const active = !!p.live && p.available;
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
    setStale(true);
    err("");
  }
  function change(name: string, value: Value) {
    set((old) => ({ ...old, [name]: value }));
    dirty();
  }
  function reset() {
    set(initial());
    upload(undefined);
    ink(null);
    report(null);
    setStale(false);
    err("");
    bump((r) => r + 1);
  }
  async function run() {
    if (busy) return;
    const body = new FormData();
    body.set("entry", spec.entry);
    body.set("values", JSON.stringify(values));
    if (photo) body.set("photo", photo);
    if (spec.media === "drawing" && !canvas) {
      err("Draw something first.");
      return;
    }
    if (spec.media === "image" && !source) {
      err("Choose an image first.");
      return;
    }
    wait(true);
    err("");
    try {
      if (canvas) {
        const file = await new Promise<Blob | null>((res) =>
          canvas.toBlob(res),
        );
        if (file) body.set("photo", file, "drawing.png");
      }
      const response = await api("projects/" + p.id + "/run", "POST", body);
      report(response.items);
      setStale(false);
      count((x) => x + 1);
      requestAnimationFrame(() => {
        const stage = document.querySelector(".showcase .stage");
        const bounds = stage?.getBoundingClientRect();
        if (bounds && (bounds.top < 0 || bounds.top > window.innerHeight - 180))
          stage?.scrollIntoView({ block: "start", behavior: "smooth" });
      });
    } catch (e) {
      if (e instanceof ApiError && e.code === "HIGH_LOAD")
        setHighLoad(e.message);
      else err((e as Error).message);
    } finally {
      wait(false);
    }
  }
  const example = saved(p);
  const stage = (
    <Stage
      key={runs + "-" + (items !== null)}
      p={p}
      items={items || example}
      busy={busy}
      error={error}
      ran={items !== null}
      stale={stale}
      original={source}
    />
  );
  if (!active || paused)
    return (
      <section className="panel recorded">
        {banner}
        <h2>Project walkthrough</h2>
        <p role="status">
          {paused && p.live
            ? highLoad ||
              "Live runs and model downloads are temporarily paused. You can still view saved outputs and read the code. Please check back in a few minutes."
            : p.live
              ? "Live runs are unavailable here."
              : "This project is presented as a walkthrough."}
        </p>
        {(items || example.length > 0) && stage}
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
            onClick={reset}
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
      {!needsModelDownload && modelStatus.length > 0 && (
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
      <fieldset disabled={busy || downloading}>{render(layout)}</fieldset>
    </form>
  );
}
