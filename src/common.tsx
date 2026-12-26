import { useState, useEffect, useRef, type ReactNode } from "react";
import {
  BookOpen,
  BrainCircuit,
  ChartScatter,
  Check,
  CodeXml,
  Copy,
  FileCode2,
  Folder,
  MessagesSquare,
  NotebookText,
  Scan,
  X,
} from "lucide-react";

export const categories = [
  "Computer Vision",
  "Deep Learning",
  "Machine Learning",
  "NLP",
  "Python",
];
export type Creator = { name: string; handle: string; photo: string };
export type User = Creator & {
  uid: string;
  email: string;
  plan: "free" | "pro";
};
export type Project = {
  ownerHandle: string;
  ownerName: string;
  canEdit?: boolean;
  id: string;
  title: string;
  category: string;
  summary: string;
  tags: string[];
  format: string;
  published: boolean;
  live?: boolean;
  entry?: string;
  created: number;
  count: number;
  cover: string;
  images: number;
  skipped: Record<string, number>;
};
export type Step = { line: number; name: string; explanation: string };
export type Source = {
  path: string;
  steps?: Step[];
  text?: string;
  image?: string;
  symbols?: { name: string; line: number; doc: string }[];
  cells?: {
    kind: string;
    steps?: Step[];
    source: string;
    outputs: { text?: string; image?: string }[];
  }[];
};
export type Value = string | number | boolean;
export type FormSpec = {
  entry: string;
  media?: "image" | "drawing";
  example?: string;
  help?: string;
  missingModels?: string[];
  fields: {
    name: string;
    label: string;
    prompt?: string;
    value: Value;
    type: "text" | "range" | "number" | "checkbox";
    min?: number;
    max?: number;
    step?: number;
  }[];
};
export type BundledModel = { path: string; sizeBytes: number };
export type ExternalModel = { path: string; url: string; host?: string };
export type ModelStatus = {
  path: string;
  host: string;
  cached: boolean;
  sizeBytes: number;
  downloading?: boolean;
};
export type ElementSpec = {
  tag: string;
  children?: ElementSpec[];
  grow?: number;
  gap?: number;
  label?: string;
  text?: string;
  name?: string;
  value?: Value;
  intro?: string;
  accent?: string;
  min?: number;
  max?: number;
  step?: number;
  multiline?: boolean;
  options?: string[];
};
export type Full = Project & {
  pauseLiveRuns?: boolean;
  notice?: string;
  design?: { layout: ElementSpec; model: string; entry: string };
  designError?: string;
  previewOutputs?: { text?: string; image?: string }[];
  bundledModels?: BundledModel[];
  models?: ExternalModel[];
  modelStatus?: ModelStatus[];
  files: Source[];
  demo: FormSpec;
  available: boolean;
};
export function formatBytes(bytes: number) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  if (bytes < 1024 ** 3) return (bytes / 1024 ** 2).toFixed(1) + " MB";
  if (bytes < 1024 ** 4) return (bytes / 1024 ** 3).toFixed(1) + " GB";
  return (bytes / 1024 ** 4).toFixed(1) + " TB";
}
export type Reload = () => Promise<void>;
export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
    public code?: string,
  ) {
    super(message);
  }
}
export async function api(
  path: string,
  method = "GET",
  data?: unknown,
  studio?: { uid: string; gemini?: string },
) {
  const form = data instanceof FormData;
  const r = await fetch("/api/" + path, {
    method,
    redirect: "error",
    headers: {
      "X-Vault": "1",
      ...(studio ? { "X-Vault-Account": encodeURIComponent(studio.uid) } : {}),
      ...(studio?.gemini &&
      method === "POST" &&
      /^(import|projects\/[\w-]+\/(design|cover))$/.test(path)
        ? { "X-Gemini-Key": studio.gemini }
        : {}),
      ...(!form && data ? { "Content-Type": "application/json" } : {}),
    },
    body: form ? data : JSON.stringify(data),
  });
  const value = await r
    .json()
    .catch(() => ({ error: "Vault could not read the response." }));
  if (!r.ok || value.error)
    throw new ApiError(
      value.error || "Something went wrong. Please retry.",
      r.status,
      value.code,
    );
  return value;
}
export function go(path: string) {
  window.history.pushState(null, "", path);
  dispatchEvent(new PopStateEvent("popstate"));
}
export function Link({
  to,
  children,
  className,
  title,
  "aria-label": ariaLabel,
}: {
  to: string;
  children: ReactNode;
  className?: string;
  title?: string;
  "aria-label"?: string;
}) {
  return (
    <a
      href={to}
      className={className}
      title={title}
      aria-label={ariaLabel}
      onClick={(e) => {
        if (!e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) {
          e.preventDefault();
          go(to);
        }
      }}
    >
      {children}
    </a>
  );
}
export function Modal({
  title,
  children,
  close,
}: {
  title: string;
  children: ReactNode;
  close: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = ref.current!;
    el.showModal();
    return () => el.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label={title}
      onCancel={close}
      onClick={(e) => {
        if (e.target === e.currentTarget) close();
      }}
    >
      <div className="modal">
        <div className="row between">
          <h2>{title}</h2>
          <button
            type="button"
            className="icon"
            aria-label="Close dialog"
            onClick={close}
          >
            <X />
          </button>
        </div>
        {children}
      </div>
    </dialog>
  );
}
export function Category({ name }: { name: string }) {
  const i = categories.indexOf(name);
  const Icon =
    [Scan, BrainCircuit, ChartScatter, MessagesSquare, CodeXml][i] || BookOpen;
  return (
    <span className={"cat c" + i}>
      <Icon />
      {name}
    </span>
  );
}
export function Format({ p }: { p: Project }) {
  const Icon =
    p.format === "Notebook"
      ? NotebookText
      : p.format === "Project"
        ? Folder
        : FileCode2;
  return (
    <span className="format">
      <Icon />
      {p.format}
    </span>
  );
}
export const img = (p: Project, id = p.cover) =>
  "/api/projects/" + p.id + "/images/" + id;
export function Cover({ p }: { p: Project }) {
  if (p.cover !== "") return <img className="cover" alt="" src={img(p)} />;
  const seed = [...p.id].reduce((a, b) => a + b.charCodeAt(0), 0);
  return (
    <svg
      className="cover"
      viewBox="0 0 480 240"
      preserveAspectRatio="xMidYMid slice"
      aria-hidden
    >
      <rect
        width="480"
        height="240"
        fill={
          ["#0d4b45", "#21164e", "#193377", "#772644", "#172039"][
            categories.indexOf(p.category)
          ]
        }
      />
      {Array.from({ length: 65 }, (_, i) => (
        <path
          key={i}
          fill="none"
          stroke="white"
          opacity=".48"
          d={`M-10 ${30 + i * 3} Q 150 ${-240 + (seed % 200) + i * 6} 240 ${130 + Math.sin(i * 0.05 + seed) * 85} T 490 ${10 + i * 4}`}
        />
      ))}
    </svg>
  );
}
export function CopyButton({ text }: { text: string }) {
  const [copied, set] = useState(false);
  return (
    <button
      type="button"
      className={"icon copy-btn" + (copied ? " copied" : "")}
      title={copied ? "Copied" : "Copy code"}
      aria-label={copied ? "Code copied" : "Copy code"}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          set(true);
          setTimeout(() => set(false), 1800);
        } catch {
          window.prompt("Copy this text", text);
        }
      }}
    >
      <span className="icon-swap" aria-hidden="true">
        <Copy className="swap-a" />
        <Check className="swap-b" />
      </span>
      <span className="sr-only" role="status">
        {copied ? "Copied to clipboard" : ""}
      </span>
    </button>
  );
}
export function Tags({ tags, max = 10 }: { tags: string[]; max?: number }) {
  return (
    <div className="tags">
      {tags.slice(0, max).map((t, i) => (
        <span key={i}>{t}</span>
      ))}
      {tags.length > max && (
        <span title={tags.slice(max).join(", ")}>+{tags.length - max}</span>
      )}
    </div>
  );
}

export function Avatar({ owner }: { owner: Creator }) {
  const [failed, fail] = useState(false);
  return owner.photo && !failed ? (
    <img
      className="avatar"
      alt=""
      referrerPolicy="no-referrer"
      src={owner.photo}
      onError={() => fail(true)}
    />
  ) : (
    <span aria-hidden className="avatar">
      {[...owner.name][0]?.toUpperCase()}
    </span>
  );
}

export function CreatorLink({ p }: { p: Project }) {
  return (
    <Link className="creator" title={p.ownerName} to={"/@" + p.ownerHandle}>
      @{p.ownerHandle}
    </Link>
  );
}

let shareOrigin: Promise<string> | undefined;
function publicOrigin() {
  if (/^(localhost|127\.0\.0\.1)$/i.test(location.hostname))
    return Promise.resolve(location.origin);
  return (shareOrigin ??= api("config")
    .then((c) =>
      typeof c.landingUrl === "string" && c.landingUrl.startsWith("https://")
        ? c.landingUrl.replace(/\/+$/, "")
        : location.origin,
    )
    .catch(() => location.origin));
}

export function ShareVault({ handle }: { handle: string }) {
  const [copied, confirm] = useState(false);
  const [base, setBase] = useState(location.origin);
  useEffect(() => {
    let active = true;
    publicOrigin().then((origin) => {
      if (active) setBase(origin);
    });
    return () => {
      active = false;
    };
  }, []);
  const url = base + "/@" + handle;
  return (
    <button
      type="button"
      className="btn"
      title={url}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(url);
          confirm(true);
          setTimeout(() => confirm(false), 1800);
        } catch {
          window.prompt("Copy your Vault link", url);
        }
      }}
    >
      {copied ? <Check /> : <Copy />}
      <span aria-live="polite">
        {copied ? "Link copied" : "Copy Vault link"}
      </span>
    </button>
  );
}
