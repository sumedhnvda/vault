import { useState, useEffect, useRef, lazy, Suspense } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowDownWideNarrow,
  CirclePlay,
  ChevronDown,
  LayoutGrid,
  List,
  LockKeyhole,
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
} from "./common";
import Admin from "./Admin";
const loadReader = () => import("./Reader");
const Reader = lazy(loadReader);
const prefetched = new Set<string>();
function warmProject(id: string) {
  loadReader();
  if (prefetched.has(id)) return;
  prefetched.add(id);
  fetch("/api/projects/" + id, { headers: { "X-Vault": "1" } }).catch(() => {
    prefetched.delete(id);
  });
}

function Card({ p }: { p: Project }) {
  return (
    <article
      className="card"
      onPointerEnter={() => warmProject(p.id)}
      onFocus={() => warmProject(p.id)}
    >
      <div className="media">
        <Cover p={p} />
      </div>
      <div className="info">
        <div className="row between meta">
          <Category name={p.category} />
        </div>
        <h2>
          <Link to={"/project/" + p.id} title={p.title}>
            {p.title}
          </Link>
        </h2>
        <p>{p.summary}</p>
        <div className="row between bottom">
          <Tags tags={p.tags} max={2} />
          {p.live ? (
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
    admin: boolean;
    designer: boolean;
    projects: Project[];
  }>();
  const [error, err] = useState("");
  const [dark, theme] = useState(localStorage.getItem("theme") === "dark");
  const [list, view] = useState(localStorage.getItem("view") === "list");
  const [cat, filter] = useState("All projects");
  const [search, query] = useState("");
  const [sort, order] = useState("Newest first");
  const input = useRef<HTMLInputElement>(null);
  const isAdmin = path === "/admin";

  const id = path.match(/^\/project\/([\w-]+)$/)?.[1];
  async function reload() {
    try {
      setData(await api("projects"));
      err("");
    } catch (e) {
      err((e as Error).message);
    }
  }
  useEffect(() => {
    reload();
    function visit() {
      setPath(location.pathname);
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
    document.title =
      "Vault — " +
      (isAdmin
        ? "Admin"
        : id
          ? data?.projects.find((p) => p.id === id)?.title || "Project"
          : "Project library");
  }, [path, data]);
  const all = (data?.projects || []).filter((p) => p.published);
  const base = all;
  const filtered = base.filter(
    (p) =>
      (cat === "All projects" || p.category === cat) &&
      [p.title, p.summary, p.category, p.format, ...p.tags]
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
          <Link to="/" className="brand">
            <img src="/vault.svg" alt="" />
            Vault
          </Link>
          <nav onClick={reset}>
            <Link to="/" className={!isAdmin ? "active" : ""}>
              <LibraryBig />
              Library
            </Link>
          </nav>
          <div className="row actions">
            <button
              type="button"
              className="icon"
              title={dark ? "Switch to light mode" : "Switch to dark mode"}
              aria-label="Change theme"
              onClick={() => theme(!dark)}
            >
              {dark ? <Sun /> : <Moon />}
            </button>
            <i aria-hidden="true" />
            <Link
              className="btn admin"
              to="/admin"
              title="Admin"
              aria-label="Admin"
            >
              {data?.admin ? <Settings2 /> : <LockKeyhole />}
              <span>Admin</span>
            </Link>
          </div>
        </div>
      </header>
      <main id="main" className="wrap">
        {error ? (
          <div className="empty">
            <p>{error}</p>
            <button className="btn" onClick={reload}>
              Try again
            </button>
          </div>
        ) : !data ? (
          <p>Loading library…</p>
        ) : isAdmin ? (
          <Admin {...data} reload={reload} />
        ) : id ? (
          <Suspense fallback={<p>Opening project…</p>}>
            <Reader key={id} id={id} admin={data.admin} />
          </Suspense>
        ) : (
          <>
            <div className="intro row between">
              <div>
                <h1>
                  Project library
                  <span className="count">{base.length}</span>
                </h1>
                <p>
                  Try an experiment, change the inputs, and see what happens.
                </p>
              </div>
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
                  <Card p={p} key={p.id} />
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
                ) : (
                  <Link className="btn" to="/admin">
                    Open admin
                  </Link>
                )}
              </div>
            )}
          </>
        )}
      </main>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
