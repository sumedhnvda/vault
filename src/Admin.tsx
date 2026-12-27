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
  ImagePlus,
  Link2,
  LoaderCircle,
  LockKeyhole,
  LogOut,
  Pencil,
  Plus,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import {
  api,
  ApiError,
  Avatar,
  ShareVault,
  type User,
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
import {
  config,
  redirectToken,
  signInWithGoogle,
  signInWithEmail,
  signUpWithEmail,
  type Config,
} from "./firebase";
import { BadgeModal } from "./BadgeModal";
import { DoctorPanel, type DoctorReport } from "./DoctorPanel";
import type { DemoProject } from "./Showcase";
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
  freeSetup,
  account,
  open,
  onLimit,
  close,
}: {
  designer: boolean;
  freeSetup?: StudioData;
  account: { uid: string; gemini: string };
  open: (id: string) => void;
  onLimit: () => void;
  close: () => void;
}) {
  const file = useRef<HTMLInputElement>(null),
    dir = useRef<HTMLInputElement>(null),
    coverRef = useRef<HTMLInputElement>(null);
  const [busy, set] = useState(false),
    [drag, over] = useState(false),
    [error, err] = useState("");
  const [design, enable] = useState(designer);
  const [coverFile, setCoverFile] = useState<File | null>(null);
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
    if (coverFile) body.append("cover", coverFile, coverFile.name);
    if (url) body.set("url", url);
    try {
      if (!url && !body.has("files"))
        throw new Error(
          "Select a Python file, notebook, project folder or ZIP.",
        );
      if (size > 50 * 1024 ** 2)
        throw new Error("Select up to 50 MB of files.");
      const { id } = await api(
        "import",
        "POST",
        body,
        design ? account : { uid: account.uid },
      );
      open(id);
    } catch (e) {
      if (e instanceof ApiError && e.code === "PLAN_LIMIT") return onLimit();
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
          ? "When AI is on, Vault sends code and documentation to Gemini. Review your private draft before publishing."
          : "Start a private draft from your code. You can review and edit everything before publishing."}
        {freeSetup?.freeAiSetupAvailable && (
          <> {creditSummary(freeSetup)} Use your own Gemini key for AI edits.</>
        )}
      </p>
      {freeSetup?.freeAiPausedReason && (
        <p className="notice" role="status">
          {creditSummary(freeSetup)}
        </p>
      )}
      {designer && !busy && (
        <label className="live-switch">
          <input
            type="checkbox"
            checked={design}
            onChange={(e) => enable(e.target.checked)}
          />
          Generate title, cover and custom demo UI with Gemini
        </label>
      )}
      {busy ? (
        <div className="empty" role="status">
          <LoaderCircle className="spin" />
          <p>
            {design
              ? "Preparing your project and demo interface…"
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
              Link larger weights after import from Hugging Face, Google Drive
              or GitHub.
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
          <div className="row between cover-pick">
            <small>
              {coverFile
                ? "Cover: " + coverFile.name
                : "Optional: attach your own cover image"}
            </small>
            <div className="row">
              <button
                type="button"
                className="btn"
                onClick={() => coverRef.current?.click()}
              >
                <ImagePlus />
                {coverFile ? "Change cover" : "Upload cover"}
              </button>
              {coverFile && (
                <button
                  type="button"
                  className="icon"
                  aria-label="Remove cover image"
                  onClick={() => setCoverFile(null)}
                >
                  <X />
                </button>
              )}
            </div>
            <input
              hidden
              ref={coverRef}
              type="file"
              accept="image/png,image/jpeg,image/webp"
              onChange={(e) => {
                const f = e.target.files?.[0] || null;
                e.target.value = "";
                if (f && f.size > 8 * 1024 ** 2)
                  return err("Use a cover image smaller than 8 MB.");
                setCoverFile(f);
              }}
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

type Account = { uid: string; gemini: string };
type RevisionNotice = {
  identity?: { score?: number; message?: string; reason?: string };
  doctor?: DoctorReport;
  needs_confirmation?: boolean;
  code?: string;
  error?: string;
};

// Keep account checks on Studio writes. Unlike api(), these two endpoints
// need access to structured conflict details or the review-only key header.
async function studioPost(
  path: string,
  account: Account,
  data: FormData | object,
) {
  const multipart = data instanceof FormData;
  const response = await fetch("/api/projects/" + path, {
    method: "POST",
    redirect: "error",
    headers: {
      "X-Vault": "1",
      "X-Vault-Account": encodeURIComponent(account.uid),
      ...(multipart ? {} : { "Content-Type": "application/json" }),
      ...(path.endsWith("/ai-review") && account.gemini
        ? { "X-Gemini-Key": account.gemini }
        : {}),
    },
    body: multipart ? data : JSON.stringify(data),
  });
  const result = await response.json().catch(() => ({
    error: "Could not read the response. Reload before trying again.",
  }));
  if (
    (response.status === 409 && result.code === "PROJECT_SWAP_BLOCKED") ||
    result.needs_confirmation
  )
    return result;
  if (!response.ok || result.error)
    throw new Error(result.error || "Could not save changes.");
  return result;
}

async function notebookEdit(
  p: DemoProject,
  cells: NonNullable<Full["files"][number]["cells"]>,
  index: number,
  content: string,
) {
  const notebook = [];
  for (const [i, cell] of cells.entries()) {
    const outputs = [];
    // Vault stores rasterized notebook images separately. Keep the other
    // cells intact, but remove stale output from the edited cell.
    if (i !== index)
      for (const output of cell.outputs) {
        if (output.image != null) {
          const image = new Image();
          image.src = img(p, output.image);
          await image.decode();
          const canvas = document.createElement("canvas");
          canvas.width = image.naturalWidth;
          canvas.height = image.naturalHeight;
          canvas.getContext("2d")!.drawImage(image, 0, 0);
          outputs.push({
            output_type: "display_data",
            metadata: {},
            data: { "image/png": canvas.toDataURL().split(",")[1] },
          });
        } else
          outputs.push({
            output_type: "stream",
            name: "stdout",
            text: output.text,
          });
      }
    notebook.push({
      cell_type: cell.kind,
      source: i === index ? content : cell.source,
      metadata: {},
      ...(cell.kind === "code" ? { outputs, execution_count: null } : {}),
    });
  }
  return JSON.stringify({
    cells: notebook,
    metadata: {},
    nbformat: 4,
    nbformat_minor: 4,
  });
}

function Revisions({
  p,
  account,
  busy,
  lock,
  applied,
}: {
  p: DemoProject;
  account: Account;
  busy: boolean;
  lock: (v: boolean) => void;
  applied: (project: DemoProject) => void;
}) {
  const choices = p.files.filter(
    (f) => typeof f.text === "string" || f.cells?.length,
  );
  const [mode, setMode] = useState<"file" | "bundle">(
    choices.length ? "file" : "bundle",
  );
  const [path, setPath] = useState(choices[0]?.path);
  const [cell, setCell] = useState(0);
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [files, setFiles] = useState<File[]>([]);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<RevisionNotice>();
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const file = choices.find((f) => f.path === path) || choices[0];
  const original = file?.cells?.[cell]?.source ?? file?.text ?? "";
  const key = JSON.stringify([file?.path, cell]);
  const content = edits[key] ?? original;
  const blocked = notice?.code === "PROJECT_SWAP_BLOCKED";
  function resetNotice() {
    setMessage("");
    setNotice(undefined);
    setError("");
  }
  async function submit(action: "save" | "confirm" | "rollback") {
    if (busy) return;
    resetNotice();
    setSaving(true);
    lock(true);
    let saved = false;
    try {
      const path = p.id + "/revisions";
      const confirm_warn = action === "confirm";
      let result;
      if (action === "rollback")
        result = await studioPost(path + "/rollback", account, {});
      else if (mode === "file") {
        const text = file.cells
          ? await notebookEdit(p, file.cells, cell, content)
          : content;
        result = await studioPost(path, account, {
          mode,
          path: file.path,
          content: text,
          confirm_warn,
        });
      } else {
        const body = new FormData();
        body.set("mode", "bundle");
        body.set("confirm_warn", String(confirm_warn));
        files.forEach((f) => body.append("files", f, f.name));
        result = await studioPost(path, account, body);
      }
      if (result.code === "PROJECT_SWAP_BLOCKED" || result.needs_confirmation) {
        setNotice(result);
        return;
      }
      saved = true;
      const next: DemoProject = result.project
        ? {
            ...result.project,
            pauseLiveRuns: p.pauseLiveRuns,
            notice: p.notice,
          }
        : await api("projects/" + p.id);
      applied(next);
      setCell(0);
      setPath(
        next.files.find((f) => f.path === file?.path)?.path ||
          next.files[0]?.path,
      );
      setFiles([]);
      if (mode === "file" && action !== "rollback")
        setEdits((old) => {
          const remaining = { ...old };
          delete remaining[key];
          return remaining;
        });
      else setEdits({});
      setMessage(
        action === "rollback"
          ? "Previous revision restored."
          : "Revision saved. The project link stays the same.",
      );
    } catch (e) {
      setError(
        saved
          ? "Revision saved. Reload Studio to view the updated files."
          : msg(e),
      );
    } finally {
      setSaving(false);
      lock(false);
    }
  }
  return (
    <details className="panel revisions">
      <summary>
        Revise code {p.revision && <small>· Rev #{p.revision.number}</small>}
      </summary>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          submit("save");
        }}
      >
        <fieldset className="revision-fields" disabled={busy}>
          <div className="row between">
            <div className="row examples">
              <button
                type="button"
                disabled={!choices.length}
                aria-pressed={mode === "file"}
                onClick={() => {
                  setMode("file");
                  resetNotice();
                }}
              >
                Quick file edit
              </button>
              <button
                type="button"
                aria-pressed={mode === "bundle"}
                onClick={() => {
                  setMode("bundle");
                  resetNotice();
                }}
              >
                Upload updated files
              </button>
            </div>
            {p.revision?.can_rollback && (
              <button
                type="button"
                className="btn"
                onClick={() => submit("rollback")}
              >
                Rollback to rev #{p.revision.number - 1}
              </button>
            )}
          </div>
          {mode === "file" && file ? (
            <>
              <label>
                Project file
                <select
                  value={file.path}
                  onChange={(e) => {
                    setPath(e.target.value);
                    setCell(0);
                    resetNotice();
                  }}
                >
                  {choices.map((f) => (
                    <option key={f.path}>{f.path}</option>
                  ))}
                </select>
              </label>
              {file.cells && (
                <label>
                  Notebook cell
                  <select
                    value={cell}
                    onChange={(e) => {
                      setCell(Number(e.target.value));
                      resetNotice();
                    }}
                  >
                    {file.cells.map((c, i) => (
                      <option value={i} key={i}>
                        Cell {i + 1} · {c.kind}
                      </option>
                    ))}
                  </select>
                  <small>
                    Saving clears the edited cell’s previous output.
                  </small>
                </label>
              )}
              <textarea
                aria-label="File contents"
                spellCheck={false}
                rows={14}
                value={content}
                onChange={(e) => {
                  setEdits({ ...edits, [key]: e.target.value });
                  resetNotice();
                }}
              />
            </>
          ) : (
            <label
              className="drop"
              onDragOver={(e) => e.preventDefault()}
              onDrop={(e) => {
                e.preventDefault();
                if (!busy) {
                  setFiles(Array.from(e.dataTransfer.files));
                  resetNotice();
                }
              }}
            >
              <CloudUpload /> Drop replacement Python files, notebooks or a ZIP
              here
              <input
                type="file"
                multiple
                accept=".py,.ipynb,.zip"
                onChange={(e) => {
                  setFiles(Array.from(e.target.files || []));
                  e.target.value = "";
                  resetNotice();
                }}
              />
              {files.map((f, i) => (
                <code key={i}>{f.name}</code>
              ))}
            </label>
          )}
          <p>
            Saving applies this{" "}
            {mode === "file" ? (file?.cells ? "cell" : "file") : "bundle"}{" "}
            immediately{p.published ? " to the published project" : ""}. Project
            settings are saved separately.
          </p>
          {notice && (
            <div className="notice revision-notice" role="alert">
              <strong>
                {blocked
                  ? "This looks like a different project. No files were changed."
                  : "This revision makes substantial changes. Review before applying."}
              </strong>
              <p>
                {notice.identity?.message ||
                  notice.identity?.reason ||
                  notice.error}
              </p>
              {notice.identity?.score != null && (
                <p>Similarity · {Math.round(notice.identity.score * 100)}%</p>
              )}
              {notice.doctor && <DoctorPanel report={notice.doctor} />}
            </div>
          )}
          {message && <p role="status">{message}</p>}
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          <div className="row end">
            {notice?.needs_confirmation && !blocked ? (
              <button
                className="btn primary"
                type="button"
                onClick={() => submit("confirm")}
              >
                Confirm &amp; apply revision
              </button>
            ) : (
              <button
                className="btn primary"
                disabled={
                  busy ||
                  blocked ||
                  (mode === "file" ? content === original : files.length === 0)
                }
              >
                {saving ? "Saving…" : "Save revision"}
              </button>
            )}
          </div>
        </fieldset>
      </form>
    </details>
  );
}

function Editor({
  designer,
  account,
  initial,
  back,
  reload,
}: {
  designer: boolean;
  account: { uid: string; gemini: string };
  initial: DemoProject;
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
    [painting, setPainting] = useState(false),
    [uploadingCover, setUploadingCover] = useState(false),
    [coverDrag, setCoverDrag] = useState(false);
  const [badge, setBadge] = useState(false);
  const [reviewing, setReviewing] = useState(false);
  const [reviewError, setReviewError] = useState("");
  async function review() {
    setReviewError("");
    setReviewing(true);
    set(true);
    try {
      const result = await studioPost(p.id + "/ai-review", account, {});
      change((old) => ({
        ...old,
        ai_review: result.ai_review ?? result.review ?? result,
        ai_review_used:
          result.ai_review_used ?? (!account.gemini || old.ai_review_used),
      }));
    } catch (e) {
      setReviewError(msg(e));
    } finally {
      set(false);
      setReviewing(false);
    }
  }
  const coverInput = useRef<HTMLInputElement>(null);
  async function uploadCustomCover(file: File) {
    if (!file.type.startsWith("image/"))
      return err("Choose a PNG, JPG, or WebP image.");
    if (file.size > 8 * 1024 ** 2)
      return err("Use a cover image smaller than 8 MB.");
    err("");
    set(true);
    setUploadingCover(true);
    try {
      const body = new FormData();
      body.append("cover", file, file.name);
      const res = await api(
        "projects/" + p.id + "/cover/upload",
        "POST",
        body,
        account,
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
      setUploadingCover(false);
    }
  }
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
      await api(
        "projects/" + p.id,
        "PATCH",
        {
          title,
          category,
          summary,
          tags,
          cover,
          published,
          live: !!p.live,
          engine_mode: p.engine_mode ?? "auto",
          api_mode: p.api_mode ?? "saved",
          useDesign: !!p.design,
          entry: p.demo.entry,
          models: linkedModels,
        },
        account,
      );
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
      await api("projects/" + p.id, "DELETE", undefined, account);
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
          <Reader
            id={p.id}
            preview={data}
            onPinsChange={(pinned_runs) =>
              change((old) => ({ ...old, pinned_runs }))
            }
          />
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
        <div className="row editor-actions">
          {p.published && (
            <button className="btn" onClick={() => setBadge(true)}>
              GitHub Badge / Embed
            </button>
          )}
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
      </div>
      <BadgeModal
        open={badge}
        onClose={() => setBadge(false)}
        projectId={p.id}
        title={p.title}
        publicOrigin="https://vault.sumedhnavuda.com"
        isPublished={p.published}
      />
      <Revisions
        p={p}
        account={account}
        busy={busy}
        lock={set}
        applied={(next) => {
          change((old) => ({
            ...next,
            title: old.title,
            category: old.category,
            summary: old.summary,
            live: old.live,
            engine_mode: old.engine_mode,
            api_mode: old.api_mode,
          }));
          setReviewError("");
          reload();
        }}
      />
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
          {p.doctor && (
            <>
              <DoctorPanel
                report={{
                  ...p.doctor,
                  api_requirements:
                    p.api_requirements ?? p.doctor.api_requirements,
                }}
                engineMode={p.engine_mode}
                onEngineModeChange={(engine_mode) =>
                  change({ ...p, engine_mode })
                }
                apiMode={p.api_mode}
                onApiModeChange={(api_mode) => change({ ...p, api_mode })}
                aiReview={p.ai_review}
                aiReviewUsed={p.ai_review_used}
                aiReviewLoading={reviewing}
                canRunAiReview={
                  !busy && (!!account.gemini || !p.ai_review_used)
                }
                onRunAiReview={review}
              />
              {reviewError && (
                <p className="error" role="alert">
                  {reviewError}
                </p>
              )}
            </>
          )}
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
                {p.available ||
                (p.engine_mode !== "server" &&
                  p.doctor?.engine.eligible_browser)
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
                  ? designer
                    ? "Custom interactive interface tailored to this project’s code."
                    : "Custom interactive interface tailored to this project’s code. Add your own Gemini API key in Studio to redesign it or regenerate the cover."
                  : designer
                    ? "Generate a custom interface tailored to this project’s inputs and outputs."
                    : "Using the built-in layout. Add your own Gemini API key in Studio for custom designs."}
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
                            account,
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
            <div className="row">
              <button
                type="button"
                className="btn cover-ai-btn"
                disabled={busy}
                onClick={() => coverInput.current?.click()}
              >
                {uploadingCover ? (
                  <LoaderCircle className="spin" />
                ) : (
                  <ImagePlus />
                )}
                {uploadingCover ? "Uploading…" : "Upload"}
              </button>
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
                        account,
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
            <input
              hidden
              ref={coverInput}
              type="file"
              accept="image/png,image/jpeg,image/webp"
              onChange={(e) => {
                const f = e.target.files?.[0];
                e.target.value = "";
                if (f) uploadCustomCover(f);
              }}
            />
          </div>
          <div
            className={"cover-drop" + (coverDrag ? " over" : "")}
            onDragOver={(e) => {
              e.preventDefault();
              setCoverDrag(true);
            }}
            onDragLeave={() => setCoverDrag(false)}
            onDrop={(e) => {
              e.preventDefault();
              setCoverDrag(false);
              const f = e.dataTransfer.files?.[0];
              if (f && !busy) uploadCustomCover(f);
            }}
          >
            <Cover p={p} />
            <small>Drop a PNG, JPG or WebP here to replace the cover</small>
          </div>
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
          {!!p.pinned_runs?.length && (
            <div className="studio-pins">
              <h3>Saved examples</h3>
              {p.pinned_runs.map((pin, i) => (
                <div key={pin.id} className="row between">
                  <span>{pin.label || "Example " + (i + 1)}</span>
                  <button
                    type="button"
                    disabled={busy}
                    className="btn"
                    onClick={async () => {
                      set(true);
                      err("");
                      try {
                        await api(
                          "projects/" +
                            p.id +
                            "/pins/" +
                            encodeURIComponent(pin.id),
                          "DELETE",
                          undefined,
                          account,
                        );
                        change((old) => ({
                          ...old,
                          pinned_runs: old.pinned_runs?.filter(
                            (x) => x.id !== pin.id,
                          ),
                        }));
                      } catch (e) {
                        err(msg(e));
                      } finally {
                        set(false);
                      }
                    }}
                  >
                    Remove pin
                  </button>
                </div>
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

function authMessage(error: unknown) {
  const code = (error as { code?: string }).code;
  if (!code?.startsWith("auth/")) return msg(error);
  const messages: Record<string, string> = {
    "auth/invalid-credential": "Check your email and password and try again.",
    "auth/email-already-in-use":
      "That email already has an account. Try signing in.",
    "auth/weak-password":
      "Choose a stronger password with at least 6 characters.",
    "auth/invalid-email": "Enter a valid email address.",
    "auth/popup-closed-by-user":
      "Google sign-in was closed. Try again when you’re ready.",
    "auth/too-many-requests":
      "Too many attempts. Wait a few minutes and try again.",
    "auth/network-request-failed": "Check your connection and try again.",
  };
  return (
    messages[code] ||
    "Sign-in couldn’t finish. Try again or use another method."
  );
}

function Login({
  settings,
  reload,
  initialError,
  onVerification,
}: {
  settings: Config;
  reload: Reload;
  initialError: string;
  onVerification: (sent: boolean | undefined) => void;
}) {
  const [register, toggle] = useState(false);
  const [busy, wait] = useState(false);
  const [error, fail] = useState(initialError);
  const [highLoad, setHighLoad] = useState("");
  async function login(action: () => Promise<string | undefined>) {
    wait(true);
    fail("");
    setHighLoad("");
    onVerification(undefined);
    try {
      const idToken = await action();
      if (idToken) await api("auth/firebase", "POST", { idToken });
      await reload();
    } catch (e) {
      if (e instanceof ApiError && e.code === "HIGH_LOAD") {
        setHighLoad(e.message);
        toggle(false);
      } else fail(authMessage(e));
    } finally {
      wait(false);
    }
  }
  return (
    <section className="panel login">
      <img className="login-mark" src="/vault.svg" alt="" />
      <h1>Vault Studio</h1>
      <p>
        Turn your code into interactive projects and share them from your own
        Vault.
      </p>
      {settings.notice && (
        <p className="notice guard-banner" role="status">
          {settings.notice}
        </p>
      )}
      {(settings.pauseSignups || highLoad) && (
        <p className="notice" role="status">
          {highLoad ||
            "New signups are temporarily paused due to high demand. Please check back shortly."}{" "}
          Existing members can still sign in.
        </p>
      )}
      {settings.googleAuth && (
        <button
          disabled={busy}
          className="btn google"
          onClick={() => login(signInWithGoogle)}
        >
          <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
            <path
              fill="#4285f4"
              d="M22.6 12.24c0-.78-.07-1.53-.2-2.24H12v4.24h5.94a5.08 5.08 0 0 1-2.2 3.34v2.75h3.57c2.1-1.91 3.29-4.73 3.29-8.09Z"
            />
            <path
              fill="#34a853"
              d="M12 23c2.97 0 5.46-.98 7.31-2.67l-3.57-2.75c-.98.66-2.24 1.04-3.74 1.04-2.87 0-5.3-1.94-6.17-4.56H2.15v2.84A11 11 0 0 0 12 23Z"
            />
            <path
              fill="#fbbc05"
              d="M5.83 14.06a6.61 6.61 0 0 1 0-4.12V7.1H2.15a11 11 0 0 0 0 9.8Z"
            />
            <path
              fill="#ea4335"
              d="M12 5.38c1.62 0 3.06.56 4.2 1.64l3.15-3.15A10.56 10.56 0 0 0 12 1a11 11 0 0 0-9.85 6.1l3.68 2.84C6.7 7.32 9.13 5.38 12 5.38Z"
            />
          </svg>
          Continue with Google
        </button>
      )}
      {settings.emailAuth && (
        <>
          <small className="or">or use email</small>
          <form
            className="account-form"
            onSubmit={(e) => {
              e.preventDefault();
              const fields = new FormData(e.currentTarget);
              const email = String(fields.get("email")),
                password = String(fields.get("password"));
              const notify = fields.has("verifyEmail")
                ? onVerification
                : undefined;
              login(() =>
                register
                  ? signUpWithEmail(
                      email,
                      password,
                      String(fields.get("name")),
                      notify,
                    )
                  : signInWithEmail(email, password, notify),
              );
            }}
          >
            {register && (
              <label>
                Display name
                <input
                  autoComplete="name"
                  name="name"
                  required
                  maxLength={80}
                  pattern=".*\S.*"
                />
              </label>
            )}
            <label>
              Email
              <input type="email" autoComplete="email" name="email" required />
            </label>
            <label>
              Password
              <input
                type="password"
                name="password"
                autoComplete={register ? "new-password" : "current-password"}
                required
                minLength={register ? 6 : undefined}
              />
            </label>
            <label className="live-switch">
              <input
                key={String(register)}
                type="checkbox"
                name="verifyEmail"
                defaultChecked={register}
              />
              Email me a verification link for free AI
            </label>
            <button className="btn primary" disabled={busy}>
              {register ? "Create account" : "Sign in"}
            </button>
          </form>
          <button
            className="text-button"
            disabled={busy || settings.pauseSignups}
            onClick={() => {
              toggle(!register);
              fail("");
            }}
          >
            {register
              ? "Already have an account? Sign in"
              : "New to Vault? Create account"}
          </button>
        </>
      )}
      {settings.adminKeyLogin && (
        <details className="local-login">
          <summary>
            <LockKeyhole />
            Admin key
          </summary>
          <form
            className="account-form"
            onSubmit={(e) => {
              e.preventDefault();
              const key = new FormData(e.currentTarget).get("key");
              login(async () => {
                await api("login", "POST", { key });
                return undefined;
              });
            }}
          >
            <label>
              Admin key
              <input
                type="password"
                name="key"
                autoComplete="current-password"
                required
              />
            </label>
            <button disabled={busy} className="btn">
              Sign in with admin key
            </button>
          </form>
        </details>
      )}
      {busy && <small role="status">Signing in…</small>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}

type StudioData = {
  user: User;
  projects: Project[];
  projectLimit: number | null;
  designer: boolean;
  isOwner: boolean;
  notice: string;
  freeAiSetupAvailable: boolean;
  freeAiPausedReason: "high_load" | "unverified_email" | "";
  freeAiSetups: number;
  freeAiSetupsRemaining: number;
  freeHostingDays: number;
  freeHostingUntil: number;
};

function hostingDuration(days: number) {
  return days === 90 ? "3 months" : days + (days === 1 ? " day" : " days");
}

function creditSummary(data: StudioData) {
  if (data.freeAiPausedReason) {
    const reason =
      data.freeAiPausedReason === "unverified_email"
        ? "Verify your email and sign in again to unlock free AI setup."
        : "Free AI setup is temporarily paused.";
    return (
      reason +
      " You can still import and publish with Vault’s built-in layout or use your own Gemini key."
    );
  }
  return `${data.freeAiSetupsRemaining}/${data.freeAiSetups} free AI setups left (UI & cover).`;
}

function Profile({ data, reload }: { data: StudioData; reload: Reload }) {
  const { user, projects, projectLimit } = data;
  const [editing, edit] = useState(false);
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  return (
    <section className="panel studio-profile">
      <div className="row vault-identity">
        <Avatar owner={user} />
        <div className="grow">
          <div className="row profile-name">
            <h1>{user.name}</h1>
            <span className="plan">
              {projectLimit === null
                ? "Pro · Unlimited"
                : "Free · " +
                  projects.length +
                  "/" +
                  projectLimit +
                  (projectLimit === 1 ? " project" : " projects")}
            </span>
            {projectLimit !== null && (
              <small>
                {data.freeHostingUntil * 1000 > Date.now()
                  ? hostingDuration(data.freeHostingDays) +
                    " free · Hosting until " +
                    new Date(data.freeHostingUntil * 1000).toLocaleDateString()
                  : "Free hosting ended. Public links are paused. You can still edit your projects."}
              </small>
            )}
          </div>
          <Link className="creator" to={"/@" + user.handle}>
            @{user.handle}
          </Link>
        </div>
        <button
          className="btn"
          onClick={() => {
            fail("");
            edit(true);
          }}
        >
          <Pencil />
          Edit profile
        </button>
        <ShareVault handle={user.handle} />
        {data.isOwner && (
          <Link to="/owner" className="btn">
            <ShieldCheck />
            Platform Admin
          </Link>
        )}
      </div>
      {editing && (
        <Modal title="Edit profile" close={() => edit(false)}>
          <form
            className="account-form"
            onSubmit={async (e) => {
              e.preventDefault();
              const values = Object.fromEntries(new FormData(e.currentTarget));
              wait(true);
              try {
                await api("me", "PATCH", values, { uid: user.uid });
                await reload();
                edit(false);
              } catch (e) {
                fail(msg(e));
              } finally {
                wait(false);
              }
            }}
          >
            <label>
              Display name
              <input
                name="name"
                defaultValue={user.name}
                required
                maxLength={80}
              />
            </label>
            <label>
              Handle
              <input
                name="handle"
                defaultValue={user.handle}
                readOnly={user.uid === "local-admin"}
                required
                minLength={3}
                maxLength={30}
                autoCapitalize="none"
                autoComplete="off"
              />
            </label>
            <small>
              {user.uid === "local-admin"
                ? "The local admin handle is fixed."
                : "Use lowercase letters, digits and hyphens. Changing your handle changes your public link."}
            </small>
            {error && (
              <p role="alert" className="error">
                {error}
              </p>
            )}
            <button disabled={busy} className="btn primary">
              Save profile
            </button>
          </form>
        </Modal>
      )}
    </section>
  );
}

function GeminiKey({
  active,
  data,
  save,
}: {
  active: boolean;
  data: StudioData;
  save: (key: string) => void;
}) {
  const [error, fail] = useState("");
  return (
    <section className="panel key-panel">
      <div className="grow">
        <h3 className="row">
          <Sparkles /> Gemini API key{" "}
          <small>{active ? "Active in this tab" : "Needed for AI edits"}</small>
        </h3>
        <p>
          {!active && data.user.plan === "free" && <>{creditSummary(data)} </>}
          {active
            ? "Imports and AI edits use your key. It stays in this tab’s session and is sent through Vault to Gemini only for AI requests."
            : data.freeAiPausedReason
              ? null
              : data.freeAiSetupAvailable
                ? "Use your own key for AI edits and extra covers. Other projects use a plot or an abstract cover."
                : data.user.plan === "free" && data.freeAiSetupsRemaining > 0
                  ? "Hosted AI is unavailable. You can import without AI or use your own key for imports and edits."
                  : "Add your own key for AI imports and edits. It stays in this tab’s session."}
        </p>
      </div>
      {active ? (
        <button className="btn" onClick={() => save("")}>
          Remove key
        </button>
      ) : (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            const key = String(new FormData(e.currentTarget).get("gemini"));
            if (!/^[!-~]{20,200}$/.test(key))
              return fail("Enter a valid key without spaces.");
            fail("");
            save(key);
          }}
        >
          <div className="row">
            <input
              type="password"
              name="gemini"
              aria-label="Gemini API key"
              placeholder="Paste Gemini API key"
              required
              autoComplete="off"
            />
            <button className="btn">Use key</button>
          </div>
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
        </form>
      )}
    </section>
  );
}

function Studio({ data, reload }: { data: StudioData; reload: Reload }) {
  const { projects, user, projectLimit } = data;
  const storageKey = "vault-gemini-" + user.uid;
  const [gemini, setKey] = useState(
    () => sessionStorage.getItem(storageKey) || "",
  );
  const designer = data.designer || !!gemini;
  const [error, err] = useState(""),
    [upload, show] = useState(false),
    [upgrade, promptUpgrade] = useState(false),
    [edit, set] = useState<Full>();
  function saveKey(value: string) {
    if (value) sessionStorage.setItem(storageKey, value);
    else sessionStorage.removeItem(storageKey);
    setKey(value);
  }
  function limit() {
    show(false);
    promptUpgrade(true);
  }
  async function open(id: string) {
    show(false);
    err("");
    try {
      const detail = await api("projects/" + id);
      if (!detail.canEdit)
        throw new Error("Only the creator can edit this project.");
      set(detail);
      scrollTo(0, 0);
    } catch (e) {
      err(msg(e));
    }
  }
  useEffect(() => {
    const id = new URLSearchParams(location.search).get("edit");
    if (id && /^[\w-]+$/.test(id)) open(id);
  }, []);
  if (edit)
    return (
      <Editor
        designer={designer}
        account={{ uid: user.uid, gemini }}
        initial={edit}
        reload={reload}
        back={() => {
          history.replaceState(null, "", "/studio");
          set(undefined);
        }}
      />
    );
  return (
    <>
      {data.notice && (
        <p className="notice guard-banner" role="status">
          {data.notice}
        </p>
      )}
      <Profile data={data} reload={reload} />
      {(user.plan === "free" || !data.designer) && (
        <GeminiKey active={!!gemini} data={data} save={saveKey} />
      )}
      <div className="row between section">
        <div>
          <h2>Your projects</h2>
          <p>
            {projects.filter((p) => p.published).length} published ·{" "}
            {projects.filter((p) => !p.published).length} drafts
          </p>
        </div>
        <button
          className="btn primary"
          onClick={() =>
            projectLimit !== null && projects.length >= projectLimit
              ? limit()
              : show(true)
          }
        >
          <Plus />
          Import project
        </button>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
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
          saveKey("");
          try {
            await api("logout", "POST", undefined, { uid: user.uid });
            go("/");
          } catch (e) {
            err(msg(e));
          }
        }}
      >
        <LogOut />
        Sign out
      </button>
      {upload && (
        <Importer
          designer={designer || !!data.freeAiSetupAvailable}
          freeSetup={!designer && user.plan === "free" ? data : undefined}
          account={{ uid: user.uid, gemini }}
          open={async (id) => {
            await reload();
            await open(id);
          }}
          close={() => show(false)}
          onLimit={() => {
            limit();
            reload();
          }}
        />
      )}
      {upgrade && (
        <Modal
          title="Upgrade to Pro (Coming soon)"
          close={() => promptUpgrade(false)}
        >
          <p>
            Free includes {projectLimit}{" "}
            {projectLimit === 1 ? "project" : "projects"} hosted free for{" "}
            {hostingDuration(data.freeHostingDays)}. Drafts and published
            projects both count. Pro will unlock unlimited projects.
          </p>
          <p>{creditSummary(data)} AI edits require your own Gemini key.</p>
          <p>
            Delete a project to make room for another. This won’t reset your AI
            credits.
          </p>
          <button className="btn primary" onClick={() => promptUpgrade(false)}>
            Back to projects
          </button>
        </Modal>
      )}
    </>
  );
}

export default function Admin() {
  const [settings, setSettings] = useState<Config>();
  const [data, setData] = useState<StudioData | null>();
  const [error, fail] = useState("");
  const [redirectError, report] = useState("");
  const [verificationSent, setVerificationSent] = useState<boolean>();
  async function reload() {
    try {
      setData(await api("projects?mine=1"));
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) setData(null);
      else fail(msg(e));
    }
  }
  async function start() {
    fail("");
    try {
      const options = await config(true);
      setSettings(options);
      if (options.googleAuth) {
        try {
          const idToken = await redirectToken();
          if (idToken) await api("auth/firebase", "POST", { idToken });
        } catch (e) {
          if (e instanceof ApiError && e.code === "HIGH_LOAD")
            setSettings({ ...options, pauseSignups: true });
          else report(authMessage(e));
        }
      }
      await reload();
    } catch (e) {
      fail(msg(e));
    }
  }
  useEffect(() => {
    start();
  }, []);
  if (error)
    return (
      <div className="empty">
        <p role="alert">{error}</p>
        <button className="btn" onClick={start}>
          Try again
        </button>
      </div>
    );
  if (!settings || data === undefined) return <p>Opening Studio…</p>;
  return data ? (
    <>
      {verificationSent !== undefined && (
        <p className="notice guard-banner" role="status">
          {verificationSent
            ? "Check your inbox for a verification link. After you verify your email, sign in again to update your account."
            : "We couldn’t send a verification link. You can still use Studio and request another link at sign-in."}
        </p>
      )}
      <Studio key={data.user.uid} data={data} reload={reload} />
    </>
  ) : (
    <Login
      settings={settings}
      initialError={redirectError}
      reload={reload}
      onVerification={setVerificationSent}
    />
  );
}
