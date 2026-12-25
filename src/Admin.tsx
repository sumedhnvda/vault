import { useRef, useState, useEffect, lazy, Suspense } from "react";
import {
  ArrowLeft,
  ArrowUpRight,
  Check,
  CloudUpload,
  Eye,
  FileUp,
  FolderOpen,
  HardDriveDownload,
  Link2,
  LoaderCircle,
  LockKeyhole,
  LogOut,
  Pencil,
  Plus,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import {
  api,
  categories,
  Cover,
  formatBytes,
  go,
  img,
  Link,
  Modal,
  type ExternalModel,
  type Full,
  type Project,
  type Reload,
} from "./common";
const Reader = lazy(() => import("./Reader"));
const msg = (e: unknown) => (e as Error).message;
type Upload = { file: File; path: string };
const ignore =
  /(^|\/)(\.[^/]+|venv|env|node_modules|__pycache__|__MACOSX|build|dist)(\/|$)/;
async function walk(entry: FileSystemEntry, items: Upload[]) {
  if (ignore.test(entry.fullPath)) return;
  if (entry.isFile) {
    const file = await new Promise<File>((resolve, reject) =>
      (entry as FileSystemFileEntry).file(resolve, reject),
    );
    items.push({ file, path: entry.fullPath.slice(1) });
  } else {
    const reader = (entry as FileSystemDirectoryEntry).createReader();
    for (;;) {
      const batch = await new Promise<FileSystemEntry[]>((resolve, reject) =>
        reader.readEntries(resolve, reject),
      );
      if (!batch.length) break;
      for (const child of batch) await walk(child, items);
    }
  }
}
function Importer({
  designer,
  open,
  close,
}: {
  designer: boolean;
  open: (id: string) => void;
  close: () => void;
}) {
  const file = useRef<HTMLInputElement>(null),
    dir = useRef<HTMLInputElement>(null);
  const [busy, set] = useState(false),
    [drag, over] = useState(false),
    [error, err] = useState("");
  const [design, enable] = useState(designer);
  const [url, link] = useState("");
  async function upload(items: Upload[], url = "") {
    set(true);
    err("");
    const body = new FormData();
    let size = 0;
    for (const { file, path } of items) {
      if (ignore.test(path)) continue;
      if (
        !/\.(py|ipynb|zip|md|txt|json|toml|csv|ya?ml|png|webp|jpe?g|onnx|pt|pth|safetensors|joblib|pkl|h5|keras|npy|npz|bin|weights|cfg|names|pb|tflite)$/i.test(
          path,
        )
      )
        continue;
      size += file.size;
      body.append("files", file, path);
    }
    body.set("design", design ? "yes" : "no");
    if (url) body.set("url", url);
    try {
      if (!url && !body.has("files"))
        throw new Error(
          "Select a Python file, notebook, project folder or ZIP.",
        );
      if (size > 50 * 1024 ** 2)
        throw new Error("Select up to 50 MB of files.");
      const { id } = await api("import", "POST", body);
      open(id);
    } catch (e) {
      err(msg(e));
      set(false);
    }
  }
  function pick(input: HTMLInputElement) {
    const items = Array.from(input.files || [], (file) => ({
      file,
      path: file.webkitRelativePath || file.name,
    }));
    input.value = "";
    if (items.length) upload(items);
  }
  return (
    <Modal title="Import project" close={() => !busy && close()}>
      <p>
        {designer
          ? "Drop your code or notebook. Vault automatically generates the title, cover, and custom interactive UI — you can edit anything before publishing."
          : "Start a private draft from your code. You can review and edit everything before publishing."}
      </p>
      {designer && !busy && (
        <label className="live-switch">
          <input
            type="checkbox"
            checked={design}
            onChange={(e) => enable(e.target.checked)}
          />
          Auto-generate title, cover image, and custom demo UI with Gemini
        </label>
      )}
      {busy ? (
        <div className="empty" role="status">
          <LoaderCircle className="spin" />
          <p>
            {design
              ? "Understanding your code, crafting the cover & interactive UI…"
              : "Reading files and preparing your project…"}
          </p>
        </div>
      ) : (
        <>
          <div
            className={"drop " + (drag ? "over" : "")}
            onDragOver={(e) => {
              e.preventDefault();
              over(true);
            }}
            onDragLeave={() => over(false)}
            onDrop={async (e) => {
              e.preventDefault();
              over(false);
              set(true);
              try {
                const entries = Array.from(e.dataTransfer.items, (it) =>
                  it.webkitGetAsEntry?.(),
                ).filter((entry) => !!entry);
                const items: Upload[] = [];
                if (entries.length)
                  for (const entry of entries) await walk(entry!, items);
                else
                  for (const file of e.dataTransfer.files)
                    items.push({ file, path: file.name });
                await upload(items);
              } catch {
                err("Couldn’t read that folder. Try uploading a ZIP.");
                set(false);
              }
            }}
          >
            <CloudUpload />
            <h3>Drop files or a folder here</h3>
            <p>
              Python, notebooks, folders, ZIP, or small weights · up to 50 MB
            </p>
            <small>
              {designer
                ? "AI builds the title, cover & UI. Larger weights (>50 MB) can be linked from Hugging Face, Google Drive, or GitHub next."
                : "Larger weights (>50 MB) can be linked from Hugging Face, Google Drive, or GitHub after import."}
            </small>
            <div className="row">
              <button className="btn" onClick={() => file.current?.click()}>
                <FileUp />
                Choose files
              </button>
              <button className="btn" onClick={() => dir.current?.click()}>
                <FolderOpen />
                Folder
              </button>
            </div>
            <input
              hidden
              ref={file}
              type="file"
              multiple
              onChange={(e) => pick(e.target)}
            />
            <input
              hidden
              ref={dir}
              type="file"
              multiple
              {...{ webkitdirectory: "" }}
              onChange={(e) => pick(e.target)}
            />
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              upload([], url);
            }}
          >
            <label>
              Or paste a public Colab, Drive or GitHub notebook link
              <input
                type="url"
                placeholder="https://colab.research.google.com/…"
                required
                value={url}
                onChange={(e) => link(e.target.value)}
              />
            </label>
            <button className="btn primary" type="submit">
              <Link2 />
              Import link
            </button>
          </form>
        </>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </Modal>
  );
}

function Editor({
  designer,
  initial,
  back,
  reload,
}: {
  designer: boolean;
  initial: Full;
  back: () => void;
  reload: Reload;
}) {
  const [p, change] = useState(initial),
    [tags, setTags] = useState(p.tags.join(", ")),
    [preview, show] = useState(false);
  const [error, err] = useState(""),
    [busy, set] = useState(false),
    [confirm, ask] = useState(false);
  const [hint, describe] = useState(""),
    [generating, generate] = useState(false),
    [painting, setPainting] = useState(false);
  const [linkedModels, setLinkedModels] = useState<ExternalModel[]>(
    p.models || [],
  );
  const [modelPath, setModelPath] = useState(""),
    [modelUrl, setModelUrl] = useState("");
  const data = {
    ...p,
    models: linkedModels,
    modelStatus: linkedModels.map((m) => {
      const existing = p.modelStatus?.find((s) => s.path === m.path);
      return (
        existing || {
          path: m.path,
          host: m.host || "",
          cached: false,
          sizeBytes: 0,
        }
      );
    }),
    tags: tags
      .split(",")
      .map((t) => t.trim())
      .filter(Boolean),
  };
  function addModelLink() {
    const cleanPath = modelPath.trim();
    const cleanUrl = modelUrl.trim();
    if (!cleanPath || !cleanUrl) return;
    setLinkedModels((old) => [
      ...old.filter((m) => m.path !== cleanPath),
      { path: cleanPath, url: cleanUrl },
    ]);
    setModelPath("");
    setModelUrl("");
  }
  async function save(published: boolean) {
    set(true);
    err("");
    try {
      const { title, category, summary, tags, cover } = data;
      await api("projects/" + p.id, "PATCH", {
        title,
        category,
        summary,
        tags,
        cover,
        published,
        live: !!p.live,
        useDesign: !!p.design,
        entry: p.demo.entry,
        models: linkedModels,
      });
      await reload();
      if (published) go("/project/" + p.id);
      else back();
    } catch (e) {
      err(msg(e));
      set(false);
    }
  }
  async function remove() {
    set(true);
    try {
      await api("projects/" + p.id, "DELETE");
      await reload();
      back();
    } catch (e) {
      err(msg(e));
      set(false);
      ask(false);
    }
  }
  if (preview)
    return (
      <>
        <button className="btn" onClick={() => show(false)}>
          <ArrowLeft />
          Back to editor
        </button>
        <Suspense fallback={<p>Loading preview…</p>}>
          <Reader id={p.id} preview={data} />
        </Suspense>
      </>
    );
  return (
    <>
      <button className="back" onClick={back}>
        <ArrowLeft />
        All projects
      </button>
      <div className="row between section">
        <h1>{p.published ? "Edit project" : "Review draft"}</h1>
        <button
          className="btn"
          onClick={() => {
            show(true);
            scrollTo(0, 0);
          }}
        >
          <Eye />
          Preview
        </button>
      </div>
      <form
        className="editor"
        onSubmit={(e) => {
          e.preventDefault();
          save(true);
        }}
      >
        <div className="panel form">
          <label>
            Title
            <input
              required
              maxLength={100}
              value={p.title}
              onChange={(e) => change({ ...p, title: e.target.value })}
            />
          </label>
          <label>
            Description
            <textarea
              required
              rows={4}
              maxLength={600}
              value={p.summary}
              onChange={(e) => change({ ...p, summary: e.target.value })}
            />
          </label>
          <label>
            Category
            <select
              value={p.category}
              onChange={(e) => change({ ...p, category: e.target.value })}
            >
              {categories.map((t) => (
                <option key={t}>{t}</option>
              ))}
            </select>
          </label>
          <label>
            Tools and libraries (comma-separated)
            <input value={tags} onChange={(e) => setTags(e.target.value)} />
          </label>
          <label className="live-switch">
            <input
              type="checkbox"
              checked={!!p.live}
              onChange={(e) => change({ ...p, live: e.target.checked })}
            />
            Let visitors run this project
          </label>
          {p.live && (
            <>
              <label>
                Run this file
                <select
                  value={p.demo.entry}
                  disabled={busy}
                  onChange={async (e) => {
                    set(true);
                    try {
                      const demo = await api(
                        "projects/" +
                          p.id +
                          "/form?entry=" +
                          encodeURIComponent(e.target.value),
                      );
                      change((old) => ({ ...old, demo, design: undefined }));
                    } catch (e) {
                      err(msg(e));
                    } finally {
                      set(false);
                    }
                  }}
                >
                  {p.files
                    .filter((f) => /\.(py|ipynb)$/i.test(f.path))
                    .map((f) => (
                      <option key={f.path}>{f.path}</option>
                    ))}
                </select>
              </label>
              <p>
                {p.available
                  ? "Preview the demo and try its controls before publishing. Only enable runs for code you trust."
                  : "The demo runtime is unavailable. Visitors will see saved results."}
              </p>
            </>
          )}
          {p.live && (
            <div className="designbox">
              <div className="row between designbox-head">
                <h3>Model weights</h3>
                <span className="design-badge">
                  <HardDriveDownload />
                  On-demand cache
                </span>
              </div>
              <p>
                Small weights (&lt;50 MB) work directly inside your upload. For
                larger weights (up to 500 MB), link a public file from Hugging
                Face, Google Drive, GitHub, or any HTTPS URL — visitors confirm
                the download once before running.
              </p>
              {!!p.bundledModels?.length && (
                <div className="detected-inputs">
                  {p.bundledModels.map((m) => (
                    <span key={m.path}>
                      {m.path} · {formatBytes(m.sizeBytes)}
                    </span>
                  ))}
                </div>
              )}
              {!!p.demo.missingModels?.filter(
                (m) => !linkedModels.some((l) => l.path === m),
              ).length && (
                <div className="missing-models">
                  <small>
                    Referenced in code — select a file to link its weights:
                  </small>
                  <div className="detected-inputs">
                    {p.demo.missingModels
                      .filter((m) => !linkedModels.some((l) => l.path === m))
                      .map((m) => (
                        <button
                          type="button"
                          key={m}
                          className="missing-pill"
                          onClick={() => setModelPath(m)}
                        >
                          + {m}
                        </button>
                      ))}
                  </div>
                </div>
              )}
              {!!linkedModels.length && (
                <div className="model-list">
                  {linkedModels.map((m) => {
                    const st = p.modelStatus?.find((s) => s.path === m.path);
                    return (
                      <div className="model-row row between" key={m.path}>
                        <div className="grow">
                          <code>{m.path}</code>
                          <small>
                            {st?.cached
                              ? `Cached · ${formatBytes(st.sizeBytes)}`
                              : m.host || "Downloads on demand"}
                          </small>
                        </div>
                        <button
                          type="button"
                          className="icon"
                          aria-label={"Remove " + m.path}
                          onClick={() =>
                            setLinkedModels((old) =>
                              old.filter((x) => x.path !== m.path),
                            )
                          }
                        >
                          <X />
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}
              <div className="model-add">
                <input
                  value={modelPath}
                  onChange={(e) => setModelPath(e.target.value)}
                  placeholder="Filename in code (e.g. best.pt)"
                  aria-label="Model filename"
                />
                <input
                  type="url"
                  value={modelUrl}
                  onChange={(e) => setModelUrl(e.target.value)}
                  placeholder="https://huggingface.co/… or Google Drive link"
                  aria-label="Model URL"
                />
                <button
                  type="button"
                  className="btn"
                  disabled={!modelPath.trim() || !modelUrl.trim()}
                  onClick={addModelLink}
                >
                  <Plus />
                  Link model
                </button>
              </div>
            </div>
          )}
          {p.live && (
            <div className="designbox">
              <div className="row between designbox-head">
                <h3>Demo interface</h3>
                {p.design && (
                  <span className="design-badge">
                    <i
                      className="swatch"
                      aria-hidden="true"
                      style={{
                        background: p.design.layout.accent || "#4755e3",
                      }}
                    />
                    {p.design.model}
                  </span>
                )}
              </div>
              <p>
                {p.design
                  ? "Custom interactive interface tailored to this project’s code."
                  : designer
                    ? "Generate a custom interface tailored to this project’s inputs and outputs."
                    : "Using the built-in layout. Add a Gemini API key on the server for custom designs."}
              </p>
              <div className="detected-inputs">
                {p.demo.media && (
                  <span>
                    {p.demo.media === "drawing"
                      ? "Drawing canvas"
                      : "Image upload"}
                  </span>
                )}
                {p.demo.fields.map((f) => (
                  <span key={f.name}>{f.prompt || f.label}</span>
                ))}
                {!p.demo.media && !p.demo.fields.length && (
                  <span>One-click run</span>
                )}
              </div>
              {p.designError && (
                <p role="alert" className="error">
                  {p.designError}
                </p>
              )}
              {designer && (
                <>
                  <label>
                    Design instructions (optional)
                    <input
                      value={hint}
                      maxLength={500}
                      onChange={(e) => describe(e.target.value)}
                      placeholder="e.g. Put the comparison plot first"
                    />
                  </label>
                  <div className="row">
                    <button
                      type="button"
                      className="btn"
                      disabled={busy}
                      onClick={async () => {
                        err("");
                        set(true);
                        generate(true);
                        try {
                          const design = await api(
                            "projects/" + p.id + "/design",
                            "POST",
                            { entry: p.demo.entry, hint },
                          );
                          change((old) => ({
                            ...old,
                            design,
                            designError: "",
                          }));
                        } catch (e) {
                          err(msg(e));
                        } finally {
                          set(false);
                          generate(false);
                        }
                      }}
                    >
                      {generating ? (
                        <LoaderCircle className="spin" />
                      ) : (
                        <Sparkles />
                      )}
                      {generating
                        ? "Designing…"
                        : p.design
                          ? "Redesign with Gemini"
                          : "Design with Gemini"}
                    </button>
                    {p.design && (
                      <button
                        type="button"
                        className="btn"
                        disabled={busy}
                        onClick={() => change({ ...p, design: undefined })}
                      >
                        Use default
                      </button>
                    )}
                  </div>
                  <small>
                    Uses project code and documentation. Preview before saving.
                  </small>
                </>
              )}
            </div>
          )}
          <p className="notice">
            Publishing shares every included file and saved output. Check the
            preview for private data and credentials first.
          </p>
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          <div className="row end">
            <button
              type="button"
              className="icon danger"
              title="Delete project"
              aria-label="Delete project"
              disabled={busy}
              onClick={() => ask(true)}
            >
              <Trash2 />
            </button>
            <button
              type="button"
              className="btn"
              disabled={busy}
              onClick={() => save(false)}
            >
              {p.published ? "Unpublish" : "Save draft"}
            </button>
            <button className="btn primary" disabled={busy}>
              <Check />
              {p.published ? "Save changes" : "Publish project"}
            </button>
          </div>
        </div>
        <aside className="panel">
          <div className="row between designbox-head">
            <h3>Project cover</h3>
            {designer && (
              <button
                type="button"
                className="btn cover-ai-btn"
                disabled={busy}
                onClick={async () => {
                  err("");
                  set(true);
                  setPainting(true);
                  try {
                    const res = await api(
                      "projects/" + p.id + "/cover",
                      "POST",
                      {},
                    );
                    change((old) => ({
                      ...old,
                      cover: res.cover,
                      images: res.images,
                    }));
                  } catch (e) {
                    err(msg(e));
                  } finally {
                    set(false);
                    setPainting(false);
                  }
                }}
              >
                {painting ? <LoaderCircle className="spin" /> : <Sparkles />}
                {painting ? "Generating…" : "Generate with AI"}
              </button>
            )}
          </div>
          <Cover p={p} />
          {p.images > 0 && (
            <div className="choices">
              {[
                "",
                ...Array.from({ length: p.images }, (_, i) => String(i)),
              ].map((i) => (
                <button
                  type="button"
                  aria-label={i === "" ? "Abstract cover" : "Image " + (+i + 1)}
                  key={i}
                  aria-pressed={i === p.cover}
                  onClick={() => change({ ...p, cover: i })}
                >
                  {i === "" ? (
                    <Cover p={{ ...p, cover: "" }} />
                  ) : (
                    <img src={img(p, i)} alt="" />
                  )}
                </button>
              ))}
            </div>
          )}
          <h3>Included files ({p.count})</h3>
          <div className="files">
            {p.files.map((f) => (
              <code key={f.path}>{f.path}</code>
            ))}
          </div>
          {Object.entries(p.skipped).map(([key, count]) => (
            <p key={key}>
              Skipped {count} {key}
            </p>
          ))}
        </aside>
      </form>
      {confirm && (
        <Modal title="Delete project?" close={() => ask(false)}>
          <p>
            “{p.title}” and all its files will be permanently removed from
            Vault.
          </p>
          <div className="row end">
            <button className="btn" onClick={() => ask(false)}>
              Cancel
            </button>
            <button disabled={busy} className="btn danger" onClick={remove}>
              Delete project
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}

export default function Admin({
  designer,
  admin,
  projects,
  reload,
}: {
  designer: boolean;
  admin: boolean;
  projects: Project[];
  reload: Reload;
}) {
  const [key, type] = useState(""),
    [error, err] = useState(""),
    [upload, show] = useState(false),
    [edit, set] = useState<Full>();
  async function open(id: string) {
    show(false);
    err("");
    try {
      set(await api("projects/" + id));
      scrollTo(0, 0);
    } catch (e) {
      err(msg(e));
    }
  }
  useEffect(() => {
    const id = new URLSearchParams(location.search).get("edit");
    if (id && admin) open(id);
  }, [admin]);
  if (!admin)
    return (
      <form
        className="panel login"
        onSubmit={async (e) => {
          e.preventDefault();
          try {
            await api("login", "POST", { key });
            type("");
            err("");
            await reload();
          } catch (e) {
            err(msg(e));
          }
        }}
      >
        <LockKeyhole />
        <h2>Vault admin</h2>
        <p>Sign in to import, review, and publish projects.</p>
        <label>
          Admin key
          <input
            type="password"
            autoComplete="current-password"
            required
            value={key}
            onChange={(e) => type(e.target.value)}
          />
        </label>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <button className="btn primary">Sign in</button>
      </form>
    );
  if (edit)
    return (
      <Editor
        designer={designer}
        initial={edit}
        reload={reload}
        back={() => {
          history.replaceState(null, "", "/admin");
          set(undefined);
        }}
      />
    );
  return (
    <>
      <div className="row between section">
        <div>
          <h1>Manage projects</h1>
          <p>
            {projects.filter((p) => p.published).length} published ·{" "}
            {projects.filter((p) => !p.published).length} drafts
          </p>
        </div>
        <button className="btn primary" onClick={() => show(true)}>
          <Plus />
          Import project
        </button>
      </div>
      {error && <p className="error">{error}</p>}
      <section className="manage panel">
        {!projects.length && (
          <p className="empty">Import your first project to begin.</p>
        )}
        {projects.map((p) => (
          <div className="row item" key={p.id}>
            <Cover p={p} />
            <div className="grow">
              <h3>{p.title}</h3>
              <p>
                {p.published ? "Published" : "Private draft"} · {p.count} file
                {p.count !== 1 ? "s" : ""}
              </p>
            </div>
            <Link
              className="icon"
              to={"/project/" + p.id}
              title="Open project"
              aria-label={"Open " + p.title}
            >
              <ArrowUpRight />
            </Link>
            <button className="btn" onClick={() => open(p.id)}>
              <Pencil />
              Edit
            </button>
          </div>
        ))}
      </section>
      <button
        className="back"
        onClick={async () => {
          await api("logout", "POST");
          await reload();
          go("/");
        }}
      >
        <LogOut />
        Sign out
      </button>
      {upload && (
        <Importer designer={designer} open={open} close={() => show(false)} />
      )}
    </>
  );
}
