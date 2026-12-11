import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { Link, NavLink, Route, Routes, useLocation } from "react-router";
import { api, Settings, Stats } from "./api";
import { Icon, IconName } from "./components/Icons";
import { Empty, PageSkeleton } from "./components/ui";
import Dashboard from "./pages/Dashboard";
import Projects from "./pages/Projects";
import ProjectDetail from "./pages/ProjectDetail";
import Builds from "./pages/Builds";
import BuildDetail from "./pages/BuildDetail";
// The image wizards, Models and Settings load on first visit; the pages
// people watch (dashboard, images, builds) are in the main bundle.
const NewProject = lazy(() => import("./pages/NewProject"));
const SettingsPage = lazy(() => import("./pages/Settings"));
const Models = lazy(() => import("./pages/Models"));
const SecurityPage = lazy(() => import("./pages/SecurityPage"));
const StoragePage = lazy(() => import("./pages/StoragePage"));

const NAV: { group?: string; to: string; label: string; icon: IconName; end?: boolean; count?: boolean }[] = [
  { to: "/", label: "Dashboard", icon: "dashboard", end: true },
  { group: "Build", to: "/projects", label: "Images", icon: "layers" },
  { to: "/projects/new", label: "New image", icon: "plus", end: true },
  { to: "/builds", label: "Builds", icon: "hammer", count: true },
  { group: "Assets", to: "/security", label: "Security", icon: "shield" },
  { to: "/models", label: "Models", icon: "model" },
  { to: "/storage", label: "Storage", icon: "disk" },
  { group: "System", to: "/settings", label: "Settings", icon: "settings" },
];

function section(pathname: string): string | null {
  if (pathname === "/") return "Dashboard";
  if (pathname === "/projects/new") return "New image";
  if (pathname.startsWith("/projects")) return "Images";
  if (pathname.startsWith("/builds")) return "Builds";
  if (pathname.startsWith("/models")) return "Models";
  if (pathname.startsWith("/security")) return "Security";
  if (pathname.startsWith("/storage")) return "Storage";
  if (pathname.startsWith("/settings")) return "Settings";
  return null;
}

/** Running and queued builds for the sidebar count and the top bar; polled faster while work is running. */
function useActivity() {
  const [stats, setStats] = useState<Stats | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => api.stats()
    .then((value) => { setStats(value); setError(null); })
    .catch((exc: Error) => setError(exc.message)), []);
  const busy = Boolean(stats && stats.active.length);
  useEffect(() => {
    load();
    const timer = setInterval(load, busy ? 5000 : 20000);
    return () => clearInterval(timer);
  }, [load, busy]);
  return { stats, error, reload: load };
}

export default function App() {
  const location = useLocation();
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem("layersmith.sidebar") === "collapsed");
  const [drawer, setDrawer] = useState(false);
  const [settings, setSettings] = useState<Settings | null>(null);
  const { stats: activity, error: activityError, reload: reloadActivity } = useActivity();
  const here = section(location.pathname);
  const active = activity?.active.length ?? 0;

  useEffect(() => { api.settings().then(setSettings).catch(() => undefined); }, []);
  useEffect(() => localStorage.setItem("layersmith.sidebar", collapsed ? "collapsed" : "expanded"), [collapsed]);
  // The drawer closes on navigation and on Escape.
  useEffect(() => setDrawer(false), [location.pathname, location.search]);
  useEffect(() => {
    if (!drawer) return;
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && setDrawer(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [drawer]);
  useEffect(() => {
    document.title = here && here !== "Dashboard" ? `${here} · LayerSmith` : "LayerSmith";
  }, [here]);

  return (
    <div className={`app${collapsed ? " collapsed" : ""}${drawer ? " drawer-open" : ""}`}>
      <aside className="sidebar" id="sidebar" aria-label="Main">
        <div className="sidebar-head">
          <Link to="/" className="brand" aria-label="LayerSmith dashboard">
            <img src="/logo-mark.svg" alt="" width={26} height={26} />
            <span className="brand-name">Layer<span>Smith</span></span>
          </Link>
        </div>
        <nav className="side-nav">
          {NAV.map((item) => (
            <div key={item.to} style={{ display: "contents" }}>
              {item.group && <div className="side-group">{item.group}</div>}
              <NavLink
                to={item.to} end={item.end} title={collapsed ? item.label : undefined}
                // /projects/new is its own entry; Images is not also lit there.
                className={({ isActive }) => (isActive && !(item.to === "/projects" && location.pathname === "/projects/new") ? "active" : "")}
              >
                <Icon name={item.icon} size={18} />
                <span className="label">{item.label}</span>
                {item.count && active > 0 && <span className="count" aria-label={`${active} active`}>{active}</span>}
              </NavLink>
            </div>
          ))}
        </nav>
        <div className="side-foot">
          <span className="version" title={settings?.revision}>{settings ? `v${settings.version}` : ""}</span>
          <button
            type="button" className="ghost icon-button collapse-toggle"
            onClick={() => setCollapsed((value) => !value)}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"} aria-expanded={!collapsed}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            <Icon name={collapsed ? "chevronsRight" : "chevronsLeft"} />
          </button>
        </div>
      </aside>
      <div className="scrim" onClick={() => setDrawer(false)} aria-hidden="true" />

      <div className="workspace">
        <header className="topbar">
          <button
            type="button" className="ghost icon-button menu-button" onClick={() => setDrawer(true)}
            aria-label="Open menu" aria-controls="sidebar" aria-expanded={drawer}
          >
            <Icon name="menu" size={20} />
          </button>
          <Link to="/" className="topbar-brand" aria-label="LayerSmith dashboard">
            <img src="/logo-mark.svg" alt="" width={22} height={22} />
          </Link>
          <div className="crumbs">{here && <strong>{here}</strong>}</div>
          <span className="spacer" />
          {activity && active > 0 && (
            <Link className="activity-chip" to="/builds" title="Running and queued builds">
              <span className="pill running" style={{ padding: 0, background: "none" }}><span className="dot" /></span>
              {[activity.running > 0 && `${activity.running} building`, activity.queued > 0 && `${activity.queued} queued`]
                .filter(Boolean).join(" · ")}
            </Link>
          )}
          {location.pathname !== "/projects/new" && (
            <Link className="button primary" to="/projects/new" aria-label="New image">
              <Icon name="plus" /><span className="label-wide">New image</span>
            </Link>
          )}
        </header>

        <main className="main" id="main">
          <Suspense fallback={<PageSkeleton />}>
          <Routes>
            <Route path="/" element={<Dashboard activity={activity} error={activityError} />} />
            <Route path="/projects" element={<Projects />} />
            <Route path="/projects/new" element={<NewProject />} />
            <Route path="/projects/:id" element={<ProjectDetail />} />
            <Route path="/builds" element={<Builds />} />
            <Route path="/builds/:id" element={<BuildDetail />} />
            <Route path="/models" element={<Models />} />
            <Route path="/security" element={<SecurityPage stats={activity} error={activityError} />} />
            <Route path="/storage" element={<StoragePage stats={activity} error={activityError} reload={reloadActivity} />} />
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="*" element={<Empty icon="info">Page not found. <Link to="/">Go to the dashboard</Link>.</Empty>} />
          </Routes>
          </Suspense>
        </main>

        <footer className="footer">
          <span>LayerSmith{settings ? ` ${settings.version}` : ""}</span>
          <span>Build container images with purpose.</span>
          <span className="spacer" />
          <span>by xnett.org</span>
        </footer>
      </div>
    </div>
  );
}
