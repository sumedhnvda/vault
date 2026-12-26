import { useEffect, useState } from "react";
import {
  ArrowUpRight,
  CirclePlay,
  Database,
  Eye,
  FolderOpen,
  LockKeyhole,
  RefreshCw,
  Search,
  Sparkles,
  Users,
  X,
  type LucideIcon,
} from "lucide-react";
import {
  api,
  ApiError,
  Avatar,
  formatBytes,
  Link,
  Modal,
  type Project,
  type User,
} from "./common";
import { config } from "./firebase";

type Member = User & {
  projectCount: number;
  publishedCount: number;
  draftCount: number;
  freeAiSetupsUsed: number;
  createdAt: number;
  freeHostingUntil: number;
};
type Entry = Pick<
  Project,
  | "id"
  | "title"
  | "category"
  | "ownerHandle"
  | "ownerName"
  | "published"
  | "created"
  | "live"
> & {
  ownerUid: string;
  ownerEmail: string;
  views: number;
  runs: number;
};
type Stats = {
  totalUsers: number;
  userGoal: number;
  freeUsers: number;
  proUsers: number;
  totalProjects: number;
  projectGoal: number;
  publishedProjects: number;
  draftProjects: number;
  totalViews: number;
  totalRuns: number;
  totalFreeAiSetupsUsed: number;
  dbSizeBytes: number;
  storageSizeBytes: number;
  freeProjectLimit: number;
  freeAiSetups: number;
};
type Overview = {
  guard: Guard;
  stats: Stats;
  users: Member[];
  projects: Entry[];
  viewerUid: string;
};
const number = new Intl.NumberFormat("en-US").format;
const date = (epoch: number) =>
  new Date(epoch * 1000).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
const pageSize = 30;

function Metric({
  label,
  icon: Icon,
  value,
  detail,
  goal,
}: {
  label: string;
  icon: LucideIcon;
  value: number | string;
  detail?: string;
  goal?: number;
}) {
  return (
    <section className={"panel metric" + (goal ? " goal" : "")}>
      <h2 className="row">
        <Icon />
        {label}
      </h2>
      <div>
        <strong>{typeof value === "number" ? number(value) : value}</strong>
        {goal && <small> / {number(goal)}</small>}
      </div>
      {goal && <progress aria-label={label} max={goal} value={value} />}
      {detail && <small>{detail}</small>}
    </section>
  );
}

function Metrics({ stats: s }: { stats: Stats }) {
  return (
    <div className="metrics">
      <Metric
        label="Users"
        icon={Users}
        value={s.totalUsers}
        goal={s.userGoal}
        detail={number(s.freeUsers) + " Free · " + number(s.proUsers) + " Pro"}
      />
      <Metric
        label="Projects"
        icon={FolderOpen}
        value={s.totalProjects}
        goal={s.projectGoal}
        detail={
          number(s.publishedProjects) +
          " published · " +
          number(s.draftProjects) +
          " drafts"
        }
      />
      <Metric label="Total views" icon={Eye} value={s.totalViews} />
      <Metric label="Total live runs" icon={CirclePlay} value={s.totalRuns} />
      <Metric
        label="AI setups used"
        icon={Sparkles}
        value={s.totalFreeAiSetupsUsed}
        detail="UI & cover setups"
      />
      <Metric
        label="Storage"
        icon={Database}
        value={formatBytes(s.storageSizeBytes)}
        detail={"DB · " + formatBytes(s.dbSizeBytes)}
      />
    </div>
  );
}

const switches = {
  pauseSignups: "Pause new signups",
  pauseLiveRuns: "Pause live runs (Compute)",
  pauseFreeAi: "Pause free AI (AI access)",
} as const;
type Guard = Record<keyof typeof switches, boolean> & {
  notice: string;
  globalFreeAiSetupsUsed: number;
  globalFreeAiSetupsCap: number;
  globalComputeSecondsUsed: number;
  globalComputeSecondsCap: number;
};

function TrafficGuard({
  guard,
  busy,
  update,
}: {
  guard: Guard;
  busy: boolean;
  update: (changes: Partial<Guard>) => void;
}) {
  const [draft, setDraft] = useState<string>();
  const notice = draft ?? guard.notice;
  useEffect(() => setDraft(undefined), [guard.notice]);
  const usedHrs = guard.globalComputeSecondsUsed / 3600;
  const capHrs = guard.globalComputeSecondsCap / 3600;
  const formatHrs = (h: number) =>
    h >= 10 || h === 0 ? h.toFixed(1) : h.toFixed(2);
  return (
    <section className="panel traffic-guard" aria-labelledby="guard-title">
      <div className="guard-usage">
        <div>
          <h2 id="guard-title">Traffic &amp; Cost Guard</h2>
          <small>Separate limits for Compute &amp; AI access</small>
        </div>
        <div>
          <span>
            {formatHrs(usedHrs)} / {formatHrs(capHrs)} free hrs Compute
          </span>
          <progress
            aria-label="Compute"
            value={guard.globalComputeSecondsUsed}
            max={guard.globalComputeSecondsCap || 1}
          />
        </div>
        <div>
          <span>
            {number(guard.globalFreeAiSetupsUsed)} /{" "}
            {number(guard.globalFreeAiSetupsCap)} AI setups
          </span>
          <progress
            aria-label="AI setups"
            value={guard.globalFreeAiSetupsUsed}
            max={guard.globalFreeAiSetupsCap || 1}
          />
        </div>
      </div>
      <div className="guard-controls">
        {(Object.keys(switches) as (keyof typeof switches)[]).map((key) => (
          <button
            key={key}
            className="row"
            role="switch"
            aria-checked={guard[key]}
            disabled={busy}
            onClick={() => update({ [key]: !guard[key] })}
          >
            <span aria-hidden="true" />
            {switches[key]}
          </button>
        ))}
      </div>
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          update({ notice });
        }}
      >
        <input
          aria-label="Banner message"
          placeholder="Optional banner while any pause is active"
          value={notice}
          maxLength={240}
          disabled={busy}
          onChange={(e) => setDraft(e.target.value)}
        />
        <button className="btn" disabled={busy || guard.notice === notice}>
          Save
        </button>
      </form>
    </section>
  );
}

function MemberRow({
  u,
  viewerUid,
  stats,
  base,
  busy,
  update,
  rename,
  filter,
}: {
  u: Member;
  viewerUid: string;
  stats: Stats;
  base: string;
  busy: boolean;
  update: (changes: object) => void;
  rename: () => void;
  filter: () => void;
}) {
  const pro = u.plan === "pro";
  const left = Math.ceil((u.freeHostingUntil * 1000 - Date.now()) / 86400000);
  const vault = "/@" + u.handle;
  const url = base + vault;
  return (
    <tr>
      <td>
        <div className="row">
          <Avatar owner={u} />
          <div className="owner-person">
            <strong>{u.name}</strong>
            <small>
              {u.email ||
                (u.uid === "local-admin" ? "Local admin" : "No email")}
            </small>
          </div>
        </div>
      </td>
      <td>
        <Link className="creator" to={vault}>
          @{u.handle}
        </Link>
        <a
          className="owner-url"
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          title={url}
        >
          {new URL(base).host}
          {vault}
          <ArrowUpRight />
        </a>
      </td>
      <td>
        <span className={pro ? "plan" : "plan muted"}>
          {pro ? "Pro" : "Free"}
        </span>
      </td>
      <td title={u.publishedCount + " published · " + u.draftCount + " drafts"}>
        {u.projectCount}/{pro ? "∞" : stats.freeProjectLimit}
      </td>
      <td>
        {u.freeAiSetupsUsed}/{stats.freeAiSetups}
      </td>
      <td title={date(u.freeHostingUntil)}>
        {pro ? "Pro" : left > 0 ? left + "d left" : "Expired"}
      </td>
      <td>{date(u.createdAt)}</td>
      <td>
        <div className="row owner-actions">
          {u.uid !== "local-admin" && u.uid !== viewerUid && (
            <button
              disabled={busy}
              className="btn"
              onClick={() => update({ plan: pro ? "free" : "pro" })}
            >
              {pro ? "Set Free" : "Promote Pro"}
            </button>
          )}
          {!pro && (
            <button
              disabled={busy}
              className="btn"
              title="Extend hosting by 90 days"
              onClick={() => update({ extendHostingDays: 90 })}
            >
              +90d
            </button>
          )}
          <button disabled={busy} className="text-button" onClick={rename}>
            Edit name
          </button>
          <button className="text-button" onClick={filter}>
            Filter projects
          </button>
        </div>
      </td>
    </tr>
  );
}

function ProjectRow({
  p,
  busy,
  toggle,
  remove,
}: {
  p: Entry;
  busy: boolean;
  toggle: () => void;
  remove: () => void;
}) {
  return (
    <tr>
      <td>
        <strong className="owner-title">{p.title}</strong>
      </td>
      <td>
        {p.ownerHandle ? (
          <Link className="creator" to={"/@" + p.ownerHandle}>
            @{p.ownerHandle}
          </Link>
        ) : (
          "Unknown"
        )}
      </td>
      <td>{p.category}</td>
      <td>
        <span className={p.published ? "plan" : "plan muted"}>
          {p.published ? "Published" : "Draft"}
        </span>
      </td>
      <td>{number(p.views)}</td>
      <td>{number(p.runs)}</td>
      <td>{date(p.created)}</td>
      <td>
        <div className="row owner-actions">
          <Link className="text-button" to={"/project/" + p.id}>
            Open
          </Link>
          <Link className="text-button" to={"/studio?edit=" + p.id}>
            Edit
          </Link>
          <button className="btn" disabled={busy} onClick={toggle}>
            {p.published ? "Unpublish" : "Publish"}
          </button>
          <button
            className="text-button danger"
            disabled={busy}
            onClick={remove}
          >
            Delete
          </button>
        </div>
      </td>
    </tr>
  );
}

export default function Owner() {
  const [data, setData] = useState<Overview>();
  const [base, setBase] = useState(location.origin);
  const [busy, setBusy] = useState(true);
  const [restricted, setRestricted] = useState(false);
  const [error, setError] = useState("");
  const [projects, showProjects] = useState(false);
  const [creator, setCreator] = useState<Member>();
  const [query, search] = useState("");
  const [filter, setFilter] = useState("All");
  const [page, setPage] = useState(0);
  const [deleting, confirm] = useState<Entry>();
  const [renaming, setRenaming] = useState<Member>();
  const [newName, setNewName] = useState("");

  function refresh(action?: () => Promise<unknown>) {
    return load(async () => {
      await action?.();
      return api("owner/overview");
    });
  }
  async function load(fetchData: () => Promise<Overview>) {
    setBusy(true);
    setError("");
    try {
      setData(await fetchData());
    } catch (e) {
      if (e instanceof ApiError && (e.status === 401 || e.status === 403)) {
        setData(undefined);
        setRestricted(true);
      } else {
        if (e instanceof ApiError && e.status === 409) setData(undefined);
        setError((e as Error).message);
      }
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    refresh();
    config()
      .then(({ landingUrl }) => {
        if (landingUrl?.startsWith("https://"))
          setBase(new URL(landingUrl).origin);
      })
      .catch(() => {
        /* The current origin also serves public profiles. */
      });
  }, []);
  function switchTab(next: boolean, member?: Member) {
    showProjects(next);
    setCreator(member);
    search("");
    setFilter("All");
    setPage(0);
  }
  if (restricted)
    return (
      <section className="panel empty">
        <LockKeyhole />
        <h1>Restricted access</h1>
        <p>Only a Vault platform owner can open this page.</p>
        <Link to="/studio" className="btn">
          Back to Studio
        </Link>
      </section>
    );
  if (!data)
    return error ? (
      <div className="empty">
        <p role="alert">{error}</p>
        <button className="btn" onClick={() => refresh()}>
          Try again
        </button>
      </div>
    ) : (
      <p>Loading platform activity…</p>
    );
  const account = { uid: data.viewerUid };
  const term = query.trim().toLowerCase();
  const matches = (...values: string[]) =>
    values.join(" ").toLowerCase().includes(term);
  const members = projects
    ? []
    : data.users.filter(
        (u) =>
          (filter === "All" || u.plan === filter.toLowerCase()) &&
          matches(u.name, u.email, "@" + u.handle, u.uid),
      );
  const entries = !projects
    ? []
    : data.projects.filter(
        (p) =>
          (!creator || p.ownerUid === creator.uid) &&
          (filter === "All" || p.published === (filter === "Published")) &&
          matches(
            p.title,
            p.category,
            p.ownerEmail,
            p.ownerName,
            "@" + p.ownerHandle,
            p.id,
          ),
      );
  const total = projects ? entries.length : members.length;
  const current = Math.min(page, Math.max(0, Math.ceil(total / pageSize) - 1));
  const start = current * pageSize;
  const columns = projects
    ? [
        "Title",
        "Creator",
        "Category",
        "Status",
        "Views",
        "Runs",
        "Created",
        "Actions",
      ]
    : [
        "Name & email",
        "Vault",
        "Plan",
        "Projects",
        "AI setups",
        "Free hosting",
        "Joined",
        "Actions",
      ];
  const label = projects ? "Search projects" : "Search users";
  return (
    <div className="owner-console">
      <div className="row between owner-heading">
        <h1>Platform Admin</h1>
        <button className="btn" disabled={busy} onClick={() => refresh()}>
          <RefreshCw className={busy ? "spin" : ""} />
          Refresh
        </button>
      </div>
      <Metrics stats={data.stats} />
      <TrafficGuard
        guard={data.guard}
        busy={busy}
        update={(changes) =>
          load(async () => ({
            ...data,
            ...(await api("owner/guard", "PATCH", changes, account)),
          }))
        }
      />
      <div className="row owner-tabs">
        <button aria-pressed={!projects} onClick={() => switchTab(false)}>
          Users &amp; Vaults
        </button>
        <button aria-pressed={projects} onClick={() => switchTab(true)}>
          All Projects
        </button>
      </div>
      <div className="row between owner-tools">
        <label className="search">
          <Search />
          <input
            type="search"
            aria-label={label}
            placeholder={label + "…"}
            value={query}
            onChange={(e) => {
              search(e.target.value);
              setPage(0);
            }}
          />
          {query && (
            <button
              aria-label="Clear search"
              onClick={() => {
                search("");
                setPage(0);
              }}
            >
              <X />
            </button>
          )}
        </label>
        <div className="filters row">
          {(projects
            ? ["All", "Published", "Draft"]
            : ["All", "Free", "Pro"]
          ).map((f) => (
            <button
              key={f}
              aria-pressed={filter === f}
              onClick={() => {
                setFilter(f);
                setPage(0);
              }}
            >
              {f}
            </button>
          ))}
        </div>
      </div>
      {creator && (
        <button
          className="btn owner-filter"
          aria-label="Clear creator filter"
          onClick={() => {
            setCreator(undefined);
            setPage(0);
          }}
        >
          @{creator.handle}
          <X />
        </button>
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div
        className="panel owner-table"
        role="region"
        aria-label={projects ? "All projects" : "Users and vaults"}
        tabIndex={0}
      >
        <table>
          <thead>
            <tr>
              {columns.map((c) => (
                <th scope="col" key={c}>
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {members.slice(start, start + pageSize).map((u) => (
              <MemberRow
                key={u.uid}
                u={u}
                viewerUid={data.viewerUid}
                base={base}
                stats={data.stats}
                busy={busy}
                rename={() => {
                  setRenaming(u);
                  setNewName(u.name);
                }}
                filter={() => switchTab(true, u)}
                update={(changes) =>
                  refresh(() =>
                    api(
                      "owner/users/" + encodeURIComponent(u.uid),
                      "PATCH",
                      changes,
                      account,
                    ),
                  )
                }
              />
            ))}
            {entries.slice(start, start + pageSize).map((p) => (
              <ProjectRow
                key={p.id}
                p={p}
                busy={busy}
                remove={() => confirm(p)}
                toggle={() =>
                  refresh(() =>
                    api(
                      "projects/" + p.id,
                      "PATCH",
                      { published: !p.published },
                      account,
                    ),
                  )
                }
              />
            ))}
          </tbody>
        </table>
        {!total && (
          <p className="empty">
            No matching {projects ? "projects" : "users"}.
          </p>
        )}
      </div>
      <div className="row between owner-pages">
        <small aria-live="polite">
          {total
            ? number(start + 1) +
              "–" +
              number(Math.min(start + pageSize, total)) +
              " of "
            : ""}
          {number(total)} {projects ? "projects" : "users"}
        </small>
        {total > pageSize && (
          <div className="row">
            <button
              className="btn"
              disabled={!current}
              onClick={() => setPage(current - 1)}
            >
              Previous
            </button>
            <button
              className="btn"
              disabled={start + pageSize >= total}
              onClick={() => setPage(current + 1)}
            >
              Next
            </button>
          </div>
        )}
      </div>
      {renaming && (
        <Modal title="Edit display name" close={() => setRenaming(undefined)}>
          <form
            className="account-form"
            onSubmit={(e) => {
              e.preventDefault();
              const target = renaming;
              setRenaming(undefined);
              refresh(() =>
                api(
                  "owner/users/" + encodeURIComponent(target.uid),
                  "PATCH",
                  { name: newName },
                  account,
                ),
              );
            }}
          >
            <label>
              Display name for @{renaming.handle}
              <input
                required
                maxLength={80}
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
              />
            </label>
            <div className="row end">
              <button
                type="button"
                className="btn"
                onClick={() => setRenaming(undefined)}
              >
                Cancel
              </button>
              <button className="btn primary" disabled={busy}>
                Save name
              </button>
            </div>
          </form>
        </Modal>
      )}
      {deleting && (
        <Modal title="Delete project?" close={() => confirm(undefined)}>
          <p>
            “{deleting.title}” by @{deleting.ownerHandle} and all its files will
            be permanently removed from Vault.
          </p>
          <div className="row end">
            <button className="btn" onClick={() => confirm(undefined)}>
              Cancel
            </button>
            <button
              className="btn danger"
              disabled={busy}
              onClick={() => {
                confirm(undefined);
                refresh(() =>
                  api("projects/" + deleting.id, "DELETE", undefined, account),
                );
              }}
            >
              Delete project
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}
