import { useState } from "react";
import { Check, Copy, ExternalLink } from "lucide-react";
import { Modal } from "./common";

export interface BadgeModalProps {
  open: boolean;
  onClose: () => void;
  projectId: string;
  title: string;
  publicOrigin: string;
  isPublished: boolean;
}

function CopyBlock({ label, text }: { label: string; text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <section style={{ minWidth: 0 }}>
      <div className="row between">
        <strong>{label}</strong>
        <button
          type="button"
          className="btn"
          style={{ minHeight: 32, paddingInline: 10, fontSize: 12 }}
          aria-label={"Copy " + label}
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(text);
              setCopied(true);
              setTimeout(() => setCopied(false), 1800);
            } catch {
              window.prompt("Copy this code", text);
            }
          }}
        >
          {copied ? <Check aria-hidden /> : <Copy aria-hidden />}
          <span role="status">{copied ? "Copied" : "Copy"}</span>
        </button>
      </div>
      <pre
        className="notice"
        style={{
          margin: "8px 0 0",
          padding: 12,
          whiteSpace: "pre-wrap",
          overflowWrap: "anywhere",
          fontSize: 12,
          lineHeight: 1.55,
          userSelect: "all",
        }}
      >
        <code>{text}</code>
      </pre>
    </section>
  );
}

export function BadgeModal({
  open,
  onClose,
  projectId,
  title,
  publicOrigin,
  isPublished,
}: BadgeModalProps) {
  if (!open) return null;
  const origin = new URL(publicOrigin || window.location.origin).origin;
  const id = encodeURIComponent(projectId);
  const project = origin + "/project/" + id;
  const badge = origin + "/badge/" + id + ".svg";
  const cover = origin + "/cover/" + id + ".png";
  const name = title.replace(/\s+/g, " ").trim() || "Vault demo";
  const markdownName = name.replace(/[\\*_[\]<>~&`]/g, "\\$&");
  const htmlName = name
    .replaceAll("&", "&amp;")
    .replaceAll('"', "&quot;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");

  return (
    <Modal title="README badge & embed" close={onClose}>
      {!isPublished ? (
        <p className="notice" role="status">
          Publish “{name}” first. README badges, cards and portfolio embeds need
          a public project.
        </p>
      ) : (
        <>
          <a
            className="row between notice"
            href={project}
            target="_blank"
            rel="noopener noreferrer"
          >
            <img src={"/badge/" + id + ".svg"} alt="Try Live on Vault" />
            <span className="sr-only">Open {name} in a new tab</span>
            <ExternalLink aria-hidden />
          </a>
          <CopyBlock
            label="GitHub README badge"
            text={`[![Try Live on Vault](${badge})](${project})`}
          />
          <CopyBlock
            label="README interactive card"
            text={`[![${markdownName}](${cover})](${project})\n\n**${markdownName}**  \n[Try the live demo on Vault →](${project})`}
          />
          <CopyBlock
            label="Portfolio embed"
            text={`<iframe src="${project}?embed=1" title="${htmlName}" loading="lazy" style="width:100%;height:clamp(480px,75vh,900px);border:0"></iframe>`}
          />
        </>
      )}
    </Modal>
  );
}
