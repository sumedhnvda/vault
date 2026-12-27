import {
  BookOpen,
  CircleCheck,
  Cloud,
  Laptop,
  LoaderCircle,
  Pin,
} from "lucide-react";

export type Provenance =
  "notebook" | "recorded" | "live_browser" | "live_server" | "cached_server";

export interface ExecutionReceipt {
  provenance?: Provenance;
  engine?: string;
  runtime?: string;
  packages?: string[];
  elapsed_ms?: number;
  revision?: string;
  cached?: boolean;
}

export interface ReceiptBarProps {
  receipt?: ExecutionReceipt | null;
  provenance: Provenance;
  canPin?: boolean;
  onPin?: () => void;
  pinning?: boolean;
  pinnedLabel?: string;
}

const sandbox = {
  icon: Cloud,
  label: "Live · Vault Sandbox",
  detail: "Executed in an isolated Cloud Run sandbox.",
};
const sources = {
  notebook: {
    icon: BookOpen,
    label: "Notebook output",
    detail: "Static output supplied by the creator.",
  },
  recorded: {
    icon: CircleCheck,
    label: "Recorded on Vault",
    detail: "The creator saved this example. Opening it does not run the code.",
  },
  live_browser: {
    icon: Laptop,
    label: "Live · Your Browser (WASM)",
    detail: "Python ran on your device without using a Vault server.",
  },
  live_server: sandbox,
  cached_server: sandbox,
};

export function ReceiptBar({
  receipt,
  provenance,
  canPin,
  onPin,
  pinning,
  pinnedLabel,
}: ReceiptBarProps) {
  const { icon: Icon, label, detail } = sources[provenance] || sources.notebook;
  const cached =
    provenance === "cached_server" ||
    (provenance === "live_server" && receipt?.cached);
  const facts = [
    typeof receipt?.runtime === "string"
      ? receipt.runtime
      : typeof receipt?.engine === "string" && receipt.engine,
    typeof receipt?.elapsed_ms === "number" &&
      `${Math.round(receipt.elapsed_ms)} ms`,
    Array.isArray(receipt?.packages) &&
      receipt.packages.filter((p) => typeof p === "string").join(", "),
    typeof receipt?.revision === "string" &&
      receipt.revision &&
      "rev " + receipt.revision.slice(0, 8),
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <div
      className="row between"
      style={{
        flexWrap: "wrap",
        gap: 8,
        color: "var(--gray)",
        fontSize: 12,
        borderTop: "1px solid var(--line)",
        paddingTop: 10,
      }}
    >
      <details
        style={{ minWidth: 0, overflowWrap: "anywhere", flex: "1 1 190px" }}
      >
        <summary style={{ cursor: "pointer", lineHeight: 2 }}>
          <Icon
            aria-hidden
            style={{ verticalAlign: "middle", width: 15, height: 15 }}
          />{" "}
          <code>
            {label}
            {cached && " · Cached"}
          </code>
        </summary>
        <p>
          {cached
            ? "Vault reused an earlier sandbox run with the same inputs."
            : detail}
        </p>
        {facts && <code style={{ lineHeight: 1.7 }}>{facts}</code>}
      </details>
      {pinnedLabel ? (
        <span className="row" role="status">
          <Pin aria-hidden />
          {pinnedLabel}
        </span>
      ) : canPin && onPin ? (
        <button
          type="button"
          className="btn"
          onClick={onPin}
          disabled={pinning}
          aria-busy={pinning}
          style={{ minHeight: 32, fontSize: 12 }}
        >
          {pinning ? (
            <LoaderCircle aria-hidden className="spin" />
          ) : (
            <Pin aria-hidden />
          )}
          {pinning ? "Pinning…" : "Pin result"}
        </button>
      ) : null}
    </div>
  );
}
