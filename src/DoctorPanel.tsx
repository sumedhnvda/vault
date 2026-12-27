import { useState } from "react";
import {
  Check,
  CircleAlert,
  CircleCheck,
  Cloud,
  Copy,
  KeyRound,
  Laptop,
  Lightbulb,
  Stethoscope,
  TriangleAlert,
} from "lucide-react";

export interface DoctorFinding {
  id: string;
  severity: "blocker" | "warning" | "tip";
  code: string;
  file: string;
  line: number | null;
  title: string;
  detail: string;
  fix: string;
  snippet: string | null;
}

export interface DoctorEngineInfo {
  recommended: "browser" | "server";
  eligible_browser: boolean;
  pyodide_packages: string[];
  server_reasons: string[];
  summary: string;
}

export interface ApiRequirement {
  env_var: string;
  label: string;
  provider: string;
  hint_url: string;
  detected_in: string;
}

export interface DoctorReport {
  status: "ready" | "warnings" | "needs_attention";
  summary: string;
  findings: DoctorFinding[];
  engine: DoctorEngineInfo;
  api_requirements: ApiRequirement[];
  imports: string[];
}

export type ApiMode = "visitor" | "saved";

export type EngineMode = "auto" | "browser" | "server";
export interface AiReview {
  runnable: "yes" | "with_fixes" | "saved_outputs_only";
  verdict: string;
  issues: string[];
  suggestions: string[];
  fixed_snippet?: string | null;
  model?: string;
  generated_at?: string;
}

export interface DoctorPanelProps {
  aiReview?: AiReview | null;
  aiReviewUsed?: boolean;
  onRunAiReview?: () => void;
  aiReviewLoading?: boolean;
  canRunAiReview?: boolean;
  engineMode?: EngineMode;
  onEngineModeChange?: (mode: EngineMode) => void;
  report: DoctorReport;
  apiMode?: ApiMode;
  onApiModeChange?: (mode: ApiMode) => void;
}

const statuses = {
  ready: { label: "Ready to run", icon: CircleCheck },
  warnings: { label: "Warnings found", icon: TriangleAlert },
  needs_attention: { label: "Action needed", icon: CircleAlert },
};

const groups = [
  { severity: "blocker", label: "Blockers", icon: CircleAlert },
  { severity: "warning", label: "Warnings", icon: TriangleAlert },
  { severity: "tip", label: "Tips", icon: Lightbulb },
] as const;

function Snippet({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="btn"
      aria-label="Copy snippet"
      style={{ minHeight: 32, fontSize: 12 }}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setCopied(true);
          setTimeout(() => setCopied(false), 1800);
        } catch {
          window.prompt("Copy this snippet", text);
        }
      }}
    >
      {copied ? <Check aria-hidden /> : <Copy aria-hidden />}
      <span role="status">{copied ? "Copied" : "Copy snippet"}</span>
    </button>
  );
}

function FindingText({ text }: { text: string }) {
  return text
    .split(/(`[^`]+`)/g)
    .map((part, index) =>
      index % 2 ? <code key={index}>{part.slice(1, -1)}</code> : part,
    );
}

export function DoctorPanel({
  report,
  apiMode = "saved",
  onApiModeChange,
  aiReview,
  aiReviewUsed,
  onRunAiReview,
  aiReviewLoading,
  canRunAiReview = true,
  engineMode = "auto",
  onEngineModeChange,
}: DoctorPanelProps) {
  const { engine, findings, status, api_requirements } = report;
  const { icon: Status, label } = statuses[status];
  const browser = engineMode !== "server" && engine.eligible_browser;
  const Engine = browser ? Laptop : Cloud;
  const packages = engine.pyodide_packages.join(", ");
  const explanation = browser
    ? packages
      ? "Browser packages include " + packages + "."
      : "Uses the Python standard library."
    : engine.server_reasons.join(" · ") || "Runs in the Cloud Sandbox.";

  return (
    <details
      className="doctor"
      key={status}
      open={status !== "ready" || !!onEngineModeChange}
      style={{
        border: "1px solid var(--border)",
        borderRadius: 14,
        padding: 14,
        background: "var(--bg)",
        overflowWrap: "anywhere",
        fontSize: 13,
        fontWeight: 440,
      }}
    >
      <summary
        style={{ cursor: "pointer" }}
        title={explanation || engine.summary}
      >
        <span
          className="row"
          style={{
            display: "inline-flex",
            verticalAlign: "middle",
            fontWeight: 620,
          }}
        >
          <Stethoscope aria-hidden /> Demo Doctor
        </span>
        <span
          className="row"
          style={{ marginTop: 9, flexWrap: "wrap", gap: 6 }}
        >
          <span
            className="design-badge"
            style={{
              color:
                status === "needs_attention" ? "var(--danger)" : "var(--ink)",
            }}
          >
            <Status aria-hidden />
            {label}
          </span>
          <span className="design-badge">
            <Engine aria-hidden />
            {browser ? "Browser WASM" : "Cloud Sandbox"}
          </span>
        </span>
      </summary>
      <div style={{ display: "grid", gap: 12, marginTop: 12 }}>
        {onEngineModeChange && (
          <label>
            Execution Engine
            <select
              value={engineMode}
              onChange={(e) => onEngineModeChange(e.target.value as EngineMode)}
            >
              <option value="auto">
                Auto ·{" "}
                {engine.eligible_browser ? "Browser WASM" : "Cloud Sandbox"}
              </option>
              <option value="browser" disabled={!engine.eligible_browser}>
                Browser WASM
              </option>
              <option value="server">Cloud Sandbox</option>
            </select>
          </label>
        )}
        <p>{explanation || engine.summary}</p>
        {groups.map(({ severity, label, icon: Icon }) => {
          const entries = findings.filter((f) => f.severity === severity);
          if (!entries.length) return null;
          return (
            <section
              key={severity}
              style={{ borderTop: "1px solid var(--line)", paddingTop: 12 }}
            >
              <strong
                className="row"
                style={{
                  color:
                    severity === "blocker" ? "var(--danger)" : "var(--ink)",
                }}
              >
                <Icon aria-hidden />
                {label} ({entries.length})
              </strong>
              <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
                {entries.map((f) => (
                  <li
                    key={f.id}
                    style={{ display: "grid", gap: 5, marginTop: 12 }}
                  >
                    <strong>{f.title}</strong>
                    {f.file && (
                      <code style={{ color: "var(--gray)" }}>
                        {f.file}
                        {f.line != null && ":" + f.line}
                      </code>
                    )}
                    {f.detail && (
                      <p>
                        <FindingText text={f.detail} />
                      </p>
                    )}
                    {f.fix && (
                      <p style={{ color: "var(--ink)" }}>
                        <FindingText text={f.fix} />
                      </p>
                    )}
                    {f.snippet && <Snippet text={f.snippet} />}
                  </li>
                ))}
              </ul>
            </section>
          );
        })}
        {api_requirements.length > 0 && (
          <div className="notice" style={{ display: "grid", gap: 10 }}>
            <strong className="row">
              <KeyRound aria-hidden />
              External API requirements
            </strong>
            {api_requirements.map(({ env_var, detected_in, label }) => (
              <div key={env_var + detected_in}>
                <code>{env_var}</code>
                <p>
                  {label} · {detected_in}
                </p>
              </div>
            ))}
          </div>
        )}
        {api_requirements.length > 0 &&
          (onApiModeChange ? (
            <label>
              External API Key Mode
              <select
                value={apiMode}
                onChange={(e) => onApiModeChange(e.target.value as ApiMode)}
              >
                <option value="saved">Saved outputs only</option>
                <option value="visitor">Visitors enter their own key</option>
              </select>
            </label>
          ) : (
            <p>
              {apiMode === "visitor"
                ? "Visitors enter their own key."
                : "Saved outputs only."}
            </p>
          ))}
        {(aiReview || onRunAiReview) && (
          <section className="ai-review">
            <div className="row between">
              <strong>AI Judge Review</strong>
              {aiReview && (
                <span className="design-badge">
                  {
                    {
                      yes: "Ready to run",
                      with_fixes: "Needs fixes",
                      saved_outputs_only: "Saved outputs only",
                    }[aiReview.runnable]
                  }
                </span>
              )}
            </div>
            {aiReview && (
              <>
                <p>{aiReview.verdict}</p>
                {(["issues", "suggestions"] as const).map((group) =>
                  aiReview[group]?.length ? (
                    <div key={group}>
                      <strong>
                        {group === "issues"
                          ? "Runtime issues"
                          : "Suggested fixes"}
                      </strong>
                      <ul>
                        {aiReview[group].map((text, i) => (
                          <li key={i}>
                            <FindingText text={text} />
                          </li>
                        ))}
                      </ul>
                    </div>
                  ) : null,
                )}
                {aiReview.fixed_snippet && (
                  <div>
                    <pre>
                      <code>{aiReview.fixed_snippet}</code>
                    </pre>
                    <Snippet text={aiReview.fixed_snippet} />
                  </div>
                )}
                {aiReview.model && (
                  <small>Reviewed with {aiReview.model}</small>
                )}
              </>
            )}
            {onRunAiReview && (
              <>
                <p>
                  {aiReviewUsed && !canRunAiReview
                    ? "Free review used. Add a Gemini key in Studio to review again."
                    : "Send the saved code to Gemini to check runtime issues and suggest fixes."}
                </p>
                <button
                  type="button"
                  className="btn"
                  disabled={!canRunAiReview || aiReviewLoading}
                  onClick={onRunAiReview}
                >
                  {aiReviewLoading
                    ? "Reviewing…"
                    : aiReviewUsed
                      ? "Run AI Deep Review with your key"
                      : "Run AI Deep Review (1 free per project)"}
                </button>
              </>
            )}
          </section>
        )}
      </div>
    </details>
  );
}
