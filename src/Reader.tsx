import { BadgeModal } from "./BadgeModal";
import Showcase, {
  introText,
  demoEngine,
  type DemoProject,
  type PinnedRun,
} from "./Showcase";
import { useEffect, useState, useMemo } from "react";
import {
  ArrowLeft,
  FileCode2,
  FileText,
  Image,
  NotebookText,
  Pencil,
  Settings2,
  CodeXml,
  CirclePlay,
} from "lucide-react";
import Markdown from "react-markdown";
import gfm from "remark-gfm";
import math from "remark-math";
import katex from "rehype-katex";
import "katex/dist/katex.min.css";
import Prism from "prismjs";
import "prismjs/components/prism-python";
import {
  api,
  Category,
  CopyButton,
  img,
  Link,
  CreatorLink,
  Tags,
  type Full,
  type Source,
  type Step,
} from "./common";

function Code({ source, python = true }: { source: string; python?: boolean }) {
  const html = useMemo(
    () =>
      python && source.length < 80000
        ? Prism.highlight(source, Prism.languages.python, "python")
        : null,
    [source, python],
  );
  return (
    <div className="code">
      <CopyButton text={source} />
      <pre>
        {html ? (
          <code dangerouslySetInnerHTML={{ __html: html }} />
        ) : (
          <code>{source}</code>
        )}
      </pre>
    </div>
  );
}
function Prose({
  text,
  p,
  path,
  intro = false,
}: {
  text: string;
  p: Full;
  path: string;
  intro?: boolean;
}) {
  if (intro) {
    const lines = text.trim().split(/\r?\n/);
    if (lines[0].replace(/^# +/, "").trim() === p.title) lines.shift();
    text = lines.join("\n").trim();
    if (text === p.summary || text.startsWith(p.summary + "\n"))
      text = text.slice(p.summary.length).trim();
    if (!text) return null;
  }
  return (
    <div className="prose">
      <Markdown
        skipHtml
        remarkPlugins={[gfm, math]}
        rehypePlugins={[[katex, { trust: false, maxExpand: 200, maxSize: 10 }]]}
        components={{
          a: ({ href, children }) =>
            href?.startsWith("https://") ? (
              <a target="_blank" rel="noreferrer" href={href}>
                {children}
              </a>
            ) : (
              <span>{children}</span>
            ),
          img: ({ src, alt }) => {
            const file = p.files.find(
              (f) =>
                f.path ===
                path.substring(0, path.lastIndexOf("/") + 1) +
                  String(src).replace(/^\.\//, ""),
            );
            return file?.image ? (
              <img src={img(p, file.image)} alt={alt} />
            ) : (
              <span>{alt}</span>
            );
          },
        }}
      >
        {text}
      </Markdown>
    </div>
  );
}
function Guide({ steps }: { steps?: Step[] }) {
  if (!steps?.length) return null;
  return (
    <details className="outline guide">
      <summary>
        Code guide · {steps.length} recognized{" "}
        {steps.length === 1 ? "call" : "calls"}
      </summary>
      {steps.map((step) => (
        <p key={step.name}>
          <code>{step.name}()</code> · line {step.line} — {step.explanation}
        </p>
      ))}
    </details>
  );
}
function FileView({
  file: f,
  p,
  results,
}: {
  file: Source;
  p: Full;
  results: boolean;
}) {
  if (f.image)
    return <img className="result" src={img(p, f.image)} alt={f.path} />;
  if (f.cells)
    return (
      <div className="notebook">
        {f.cells.map((cell, i) =>
          results && !cell.outputs.length ? null : (
            <section key={i}>
              {!results &&
                (cell.kind === "markdown" ? (
                  <Prose
                    text={cell.source}
                    p={p}
                    path={f.path}
                    intro={i === 0}
                  />
                ) : (
                  <>
                    <Guide steps={cell.steps} />
                    <Code source={cell.source} python={cell.kind === "code"} />
                  </>
                ))}
              {cell.outputs.length > 0 && (
                <div className="outputs">
                  <div className="caption">Saved output · Cell {i + 1}</div>
                  {cell.outputs.map((o, j) =>
                    o.image ? (
                      <img
                        key={j}
                        className="result"
                        src={img(p, o.image)}
                        alt={"Cell " + (i + 1) + " output"}
                      />
                    ) : (
                      <pre key={j}>{o.text}</pre>
                    ),
                  )}
                </div>
              )}
            </section>
          ),
        )}
      </div>
    );
  if (f.path.toLowerCase().endsWith(".md"))
    return (
      <Prose
        text={f.text || ""}
        p={p}
        path={f.path}
        intro={!!f.text?.includes("## ")}
      />
    );
  return (
    <>
      {!!f.symbols?.length && (
        <details className="outline">
          <summary>Code outline · {f.symbols.length}</summary>
          {f.symbols.map((s) => (
            <p key={s.line}>
              <code>{s.name}</code> · line {s.line} {s.doc && "— " + s.doc}
            </p>
          ))}
        </details>
      )}
      <Guide steps={f.steps} />
      <Code
        source={f.text || ""}
        python={f.path.toLowerCase().endsWith(".py")}
      />
    </>
  );
}

export default function Reader({
  id,
  preview,
  onPinsChange,
}: {
  id: string;
  preview?: DemoProject;
  onPinsChange?: (pins: PinnedRun[]) => void;
}) {
  const [p, set] = useState<DemoProject | undefined>(preview);
  const [badge, setBadge] = useState(false);
  const query = new URLSearchParams(location.search);
  const embed = !preview && query.get("embed") === "1";
  const [error, err] = useState("");
  const [index, update] = useState<number>();
  const [source, toggle] = useState(false);
  const [results, setResults] = useState(false);
  function select(i: number) {
    update(i);
    setResults(false);
    const top = document
      .querySelector(".workspace")
      ?.getBoundingClientRect().top;
    if (top && top < 0) window.scrollBy(0, top - 15);
  }
  useEffect(() => {
    if (!preview)
      api("projects/" + id)
        .then(set)
        .catch((e) => err(e.message));
  }, [id]);
  useEffect(() => {
    if (p && !preview) document.title = p.title + " · Vault";
  }, [p, preview]);
  if (embed && (!p || error))
    return <div className="embed-view">{error || "Opening project…"}</div>;
  if (error)
    return (
      <div className="empty">
        <h2>{error}</h2>
        <Link className="btn" to="/">
          Back to library
        </Link>
      </div>
    );
  if (!p) return <p>Opening project…</p>;
  const engine = demoEngine(p);
  const enginePill = engine && (
    <span className="design-badge engine-pill">
      {engine === "browser" ? "Runs in your browser (WASM)" : "Cloud Sandbox"}
    </span>
  );
  const showcase = (
    <Showcase
      p={p}
      canPin={!embed && !!p.canEdit}
      onPinsChange={onPinsChange}
    />
  );
  if (embed) {
    query.delete("embed");
    return (
      <div className="reader embed-view">
        <div className="row between">
          <h1>{p.title}</h1>
          <a
            href={
              "/project/" +
              encodeURIComponent(p.id) +
              (query.size ? "?" + query.toString() : "")
            }
            onClick={(e) => {
              const latest = new URL(location.href);
              latest.searchParams.delete("embed");
              e.currentTarget.href = latest.href;
            }}
            target="_blank"
            rel="noopener noreferrer"
          >
            Open on Vault ↗
          </a>
        </div>
        {enginePill}
        {showcase}
      </div>
    );
  }
  const readme = p.files.findIndex((f) => /(^|\/)readme\.md$/i.test(f.path));
  const selected = index ?? (readme >= 0 ? readme : 0);
  const file = p.files[selected];
  return (
    <div className="reader">
      {!preview && (
        <div className="row between reader-actions">
          <Link
            className="back"
            to={p.ownerHandle ? "/@" + p.ownerHandle : "/"}
          >
            <ArrowLeft />
            {p.ownerName || "Explore"}
          </Link>
          <div className="row">
            {p.published && (
              <button
                type="button"
                className="btn"
                onClick={() => setBadge(true)}
              >
                <CodeXml />
                GitHub Badge / Embed
              </button>
            )}
            {p.canEdit && (
              <>
                <Link to="/studio" className="btn">
                  <Settings2 />
                  Studio
                </Link>
                <Link to={"/studio?edit=" + id} className="btn">
                  <Pencil />
                  Edit
                </Link>
              </>
            )}
          </div>
        </div>
      )}
      <div className="section">
        <div className="row">
          <Category name={p.category} />
          <CreatorLink p={p} />
          {enginePill}
          {!p.published && <small>Private draft</small>}
        </div>
        <h1>{p.title}</h1>
        <p>{source ? p.summary : introText(p)}</p>
      </div>
      <div className="modes row">
        <button aria-pressed={!source} onClick={() => toggle(false)}>
          <CirclePlay />
          {engine ? "Try it" : "Showcase"}
        </button>
        <button aria-pressed={source} onClick={() => toggle(true)}>
          <CodeXml />
          View code
        </button>
        {source && <Tags tags={p.tags} />}
      </div>
      <div hidden={source}>{showcase}</div>
      <BadgeModal
        open={badge}
        onClose={() => setBadge(false)}
        projectId={id}
        title={p.title}
        publicOrigin="https://vault.sumedhnavuda.com"
        isPublished={p.published}
      />
      {source && (
        <div className="workspace">
          <aside>
            {p.cover !== "" && (
              <button
                className="image-link"
                title="View cover"
                onClick={() => select(-1)}
              >
                <img src={img(p)} alt="Project cover" />
              </button>
            )}
            <h3>
              Files <span>{p.count}</span>
            </h3>
            <div className="filelist">
              {p.files.map((f, i) => {
                const Icon = f.image
                  ? Image
                  : f.cells
                    ? NotebookText
                    : f.path.endsWith(".py")
                      ? FileCode2
                      : FileText;
                return (
                  <button
                    key={i}
                    title={f.path}
                    aria-pressed={selected === i}
                    onClick={() => select(i)}
                  >
                    <Icon />
                    <span>{f.path}</span>
                  </button>
                );
              })}
            </div>
          </aside>
          <article className="panel document">
            <div className="filename row between">
              <span>{file?.path || "Project cover"}</span>
              {file?.cells?.some((c) => c.outputs.length > 0) && (
                <button
                  aria-pressed={results}
                  onClick={() => setResults(!results)}
                >
                  {results ? "Full notebook" : "View outputs"}
                </button>
              )}
            </div>
            {file ? (
              <FileView results={results} key={selected} file={file} p={p} />
            ) : (
              <img className="result" src={img(p)} alt="Project cover" />
            )}
          </article>
        </div>
      )}
    </div>
  );
}
