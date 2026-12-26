import { useState, useEffect, useRef, lazy, Suspense } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowDownWideNarrow,
  CirclePlay,
  ChevronDown,
  LayoutGrid,
  List,
  ArrowUpRight,
  Moon,
  Search,
  Sun,
  X,
  LibraryBig,
  Settings2,
  SearchX,
} from "lucide-react";
import "@fontsource-variable/inter";
import "./style.css";
import {
  api,
  Link,
  categories,
  Category,
  Cover,
  Format,
  Tags,
  type Project,
  type Creator,
  Avatar,
  CreatorLink,
} from "./common";
const Owner = lazy(() => import("./Owner"));
const Admin = lazy(() => import("./Admin"));
const loadReader = () => import("./Reader");
const Reader = lazy(loadReader);
function Card({ p, paused }: { p: Project; paused: boolean }) {
  return (
    <article
      className="card"
      onPointerEnter={() => loadReader()}
      onFocus={() => loadReader()}
    >
      <div className="media">
        <Cover p={p} />
      </div>
      <div className="info">
        <div className="row between meta">
          <Category name={p.category} />
          <CreatorLink p={p} />
        </div>
        <h2>
          <Link to={"/project/" + p.id} title={p.title}>
            {p.title}
          </Link>
        </h2>
        <p>{p.summary}</p>
        <div className="row between bottom">
          <Tags tags={p.tags} max={2} />
          {p.live && !paused ? (
            <span className="try">
              <CirclePlay />
              Try demo
            </span>
          ) : (
            <Format p={p} />
          )}
        </div>
      </div>
    </article>
  );
}

function App() {
  const [path, setPath] = useState(location.pathname);
  const [data, setData] = useState<{
    owner?: Creator;
    notice: string;
    pauseLiveRuns: boolean;
    route: string;
    signedIn?: boolean;
    projects: Project[];
  }>();
  const [error, err] = useState("");
  const [dark, theme] = useState(localStorage.getItem("theme") === "dark");
  const [list, view] = useState(localStorage.getItem("view") === "list");
  const [cat, filter] = useState("All projects");
  const [search, query] = useState("");
  const [sort, order] = useState("Newest first");
  const input = useRef<HTMLInputElement>(null);
  const owner = path === "/owner" || path === "/owner/";
  const studio = path === "/admin" || path === "/studio";
  const handle = path.match(/^\/@([^/]+)\/?$/)?.[1];
  const id = path.match(/^\/project\/([\w-]+)$/)?.[1];
  const studioLink = !!data?.signedIn;
  const explore = !owner && !studio && !handle && !id;
  const [attempt, retry] = useState(0);
  useEffect(() => {
    let current = true;
    err("");
    setData(undefined);
    if (owner || studio || id) return;
    api(handle ? "vaults/" + encodeURIComponent(handle) : "projects")
      .then((value) => {
        if (current) setData({ ...value, route: path });
      })
      .catch((e) => {
        if (current)
          err(
            handle && e.status === 404
              ? "This Vault is unavailable."
              : e.message,
          );
      });
    return () => {
      current = false;
    };
  }, [path, attempt]);
  useEffect(() => {
    function visit() {
      setPath(location.pathname);
      reset();
      window.scrollTo(0, 0);
    }
    function shortcut(e: KeyboardEvent) {
      const active = document.activeElement as HTMLElement | null;
      const typing =
        active &&
        (active.tagName === "INPUT" ||
          active.tagName === "TEXTAREA" ||
          active.tagName === "SELECT" ||
          active.isContentEditable);
      if (
        e.key === "/" &&
        !e.metaKey &&
        !e.ctrlKey &&
        !e.altKey &&
        !typing &&
        input.current
      ) {
        e.preventDefault();
        input.current.focus();
      }
    }
    addEventListener("popstate", visit);
    addEventListener("keydown", shortcut);
    return () => {
      removeEventListener("popstate", visit);
      removeEventListener("keydown", shortcut);
    };
  }, []);
  useEffect(() => {
    const root = document.documentElement;
    root.classList.add("theme-switching");
    root.dataset.theme = dark ? "dark" : "light";
    localStorage.setItem("theme", dark ? "dark" : "light");
    void getComputedStyle(root).color;
    requestAnimationFrame(() => root.classList.remove("theme-switching"));
  }, [dark]);
  useEffect(() => {
    if (!id)
      document.title =
        (owner
          ? "Platform Admin"
          : studio
            ? "Studio"
            : handle
              ? "@" + handle
              : "Explore") + " · Vault";
  }, [path]);
  const all = (data?.projects || []).filter((p) => p.published);
  const base = all;
  const filtered = base.filter(
    (p) =>
      (cat === "All projects" || p.category === cat) &&
      [
        p.title,
        p.summary,
        p.category,
        p.format,
        p.ownerHandle,
        p.ownerName,
        ...p.tags,
      ]
        .join(" ")
        .toLowerCase()
        .includes(search.trim().toLowerCase()),
  );
  if (sort === "Oldest first") filtered.reverse();
  if (sort === "Name A–Z")
    filtered.sort((a, b) => a.title.localeCompare(b.title));
  const reset = () => {
    query("");
    filter("All projects");
  };
  return (
    <>
      <a className="skip" href="#main">
        Skip to content
      </a>
      <header>
        <div className="wrap top">
          <Link
            to={handle ? "/@" + handle : studio ? "/studio" : "/"}
            className="brand"
          >
            <img src="/vault.svg" alt="" />
            Vault
            {studio && <span className="plan">Studio</span>}
            {owner && <span className="plan">Admin</span>}
          </Link>
          {explore && (
            <nav onClick={reset}>
              <Link to="/" className={path === "/" ? "active" : ""}>
                <LibraryBig />
                Explore
              </Link>
            </nav>
          )}
          <div className="row actions">
            {owner && (
              <Link to="/studio" className="btn admin">
                <Settings2 />
                <span>Studio</span>
              </Link>
            )}
            <button
              type="button"
              className="icon"
              title={dark ? "Switch to light mode" : "Switch to dark mode"}
              aria-label="Change theme"
              onClick={() => theme(!dark)}
            >
              {dark ? <Sun /> : <Moon />}
            </button>
            {explore && (
              <>
                <i aria-hidden="true" />
                <Link
                  className={"btn admin" + (studioLink ? "" : " primary")}
                  to="/studio"
                  title="Studio"
                  aria-label={studioLink ? "Studio" : "Create your Vault"}
                >
                  {studioLink ? <Settings2 /> : <ArrowUpRight />}
                  <span>{studioLink ? "Studio" : "Create your Vault"}</span>
                </Link>
              </>
            )}
          </div>
        </div>
      </header>
      <main id="main" className="wrap">
        {owner ? (
          <Suspense fallback={<p>Opening Platform Admin…</p>}>
            <Owner />
          </Suspense>
        ) : studio ? (
          <Suspense fallback={<p>Opening Studio…</p>}>
            <Admin />
          </Suspense>
        ) : id ? (
          <Suspense fallback={<p>Opening project…</p>}>
            <Reader key={id} id={id} />
          </Suspense>
        ) : error ? (
          <div className="empty">
            <p>{error}</p>
            <button className="btn" onClick={() => retry(attempt + 1)}>
              Try again
            </button>
            <Link to="/">Back to Explore</Link>
          </div>
        ) : data?.route !== path ? (
          <p>Loading projects…</p>
        ) : (
          <>
            {data.notice && (
              <p className="notice guard-banner" role="status">
                {data.notice}
              </p>
            )}
            <div className="intro row between">
              {data.owner ? (
                <div className="row vault-identity">
                  <Avatar owner={data.owner} />
                  <div className="grow">
                    <h1>{data.owner.name}</h1>
                    <p>
                      @{data.owner.handle} · {base.length} published{" "}
                      {base.length === 1 ? "project" : "projects"}
                    </p>
                  </div>
                </div>
              ) : (
                <div>
                  <h1>
                    Explore projects
                    <span className="count">{base.length}</span>
                  </h1>
                  <p>
                    {data.pauseLiveRuns
                      ? "Live runs are taking a short break. Explore saved outputs and source code."
                      : "Try an experiment, change the inputs, and see what happens."}
                  </p>
                </div>
              )}
              <label className="search">
                <Search />
                <input
                  type="search"
                  ref={input}
                  placeholder="Search projects…"
                  value={search}
                  onChange={(e) => query(e.target.value)}
                  aria-label="Search projects"
                />
                {search ? (
                  <button aria-label="Clear search" onClick={() => query("")}>
                    <X />
                  </button>
                ) : (
                  <kbd>/</kbd>
                )}
              </label>
            </div>
            <div className="toolbar row between">
              <div className="filters row">
                {[
                  "All projects",
                  ...categories.filter((c) =>
                    all.some((p) => p.category === c),
                  ),
                ].map((c) => (
                  <button
                    key={c}
                    aria-pressed={cat === c}
                    onClick={() => filter(c)}
                  >
                    {c}
                  </button>
                ))}
              </div>
              <div className="row tools">
                <label className="sort">
                  <ArrowDownWideNarrow />
                  {sort}
                  <ChevronDown />
                  <select
                    aria-label="Sort projects"
                    value={sort}
                    onChange={(e) => order(e.target.value)}
                  >
                    {["Newest first", "Oldest first", "Name A–Z"].map((s) => (
                      <option key={s}>{s}</option>
                    ))}
                  </select>
                </label>
                <div className="row switch">
                  {[LayoutGrid, List].map((Icon, i) => (
                    <button
                      key={i}
                      className="icon"
                      aria-pressed={list === !!i}
                      aria-label={i ? "List view" : "Grid view"}
                      onClick={() => {
                        view(!!i);
                        localStorage.setItem("view", i ? "list" : "grid");
                      }}
                    >
                      <Icon />
                    </button>
                  ))}
                </div>
              </div>
            </div>
            {filtered.length ? (
              <div className={list ? "cards list" : "cards"}>
                {filtered.map((p) => (
                  <Card p={p} key={p.id} paused={data.pauseLiveRuns} />
                ))}
              </div>
            ) : (
              <div className="empty">
                <SearchX />
                <h2>
                  {base.length
                    ? "No matching projects"
                    : "No published projects yet"}
                </h2>
                {base.length > 0 ? (
                  <button className="btn" onClick={reset}>
                    Clear filters
                  </button>
                ) : !handle ? (
                  <Link className="btn" to="/studio">
                    Open Studio
                  </Link>
                ) : null}
              </div>
            )}
          </>
        )}
      </main>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
