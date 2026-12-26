import { useCallback, useEffect, useState } from "react";
import { Navigate, NavLink, Route, Routes, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, BASE, demoMode, initApi, type InitResult } from "./api";
import BackendUnavailable from "./screens/BackendUnavailable";
import FirstRun from "./screens/FirstRun";
import Home from "./screens/Home";
import Data from "./screens/Data";
import Spec from "./screens/Spec";
import Generate from "./screens/Generate";
import Review from "./screens/Review";
import Export from "./screens/Export";
import Settings from "./screens/Settings";
import { PipelineStrip } from "./pipeline";

function ProjectLayout() {
  // pid always comes from the URL — the app only mounts here after the
  // resolved project id is known (demo project, adopted, or first-created).
  const { pid = "" } = useParams();
  const base = `/p/${pid}`;
  // The topbar title is the real project name — no hardcoded project anywhere.
  const project = useQuery({ queryKey: ["project"], queryFn: () => api.getProject(), staleTime: Infinity });
  // Six task-oriented destinations, ordered by the flow they support. The
  // seven pipeline stages live inside them (see pipeline.tsx) and stay
  // visible as the strip under the topbar on every page.
  const links: { to: string; label: string; icon: string; end?: boolean; section?: string }[] = [
    { to: base, label: "Home", icon: "◎", end: true },
    { to: `${base}/data`, label: "Your data", icon: "⬆", section: "pipeline" },
    { to: `${base}/spec`, label: "Good responses", icon: "✎", section: "pipeline" },
    { to: `${base}/cases/generate`, label: "Test cases", icon: "⚙", section: "pipeline" },
    { to: `${base}/export`, label: "Export", icon: "📦", section: "pipeline" },
    { to: `${base}/advanced`, label: "Advanced", icon: "✱", section: "project" },
  ];
  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <span className="logo">T</span> Testset Generator
        </div>
        <nav>
          {links.map((l) => (
            <div key={l.to}>
              {l.section && <div className="nav-section">{l.section === "pipeline" ? "Pipeline" : "Project"}</div>}
              <NavLink
                to={l.to}
                end={l.end}
                className={({ isActive }) => `nav-link${isActive ? " active" : ""}`}
              >
                <span>{l.icon}</span> {l.label}
              </NavLink>
            </div>
          ))}
        </nav>
      </aside>
      <div className="main">
        <header className="topbar">
          <div style={{ fontWeight: 600 }}>{project.data ? `Project: ${project.data.name}` : "Project"}</div>
          <div className="topbar-right">
            {/* Mode badge is authoritative from initApi: DEMO chip only when the
                demo client is actually active; a subtle live dot otherwise. */}
            {demoMode.value ? (
              <span className="badge badge-warn" title="Demo mode — in-memory mock data, not from a backend">
                demo
              </span>
            ) : (
              <span className="live-dot" title={`Live — connected to ${BASE}`} />
            )}
            <ThemeToggle />
          </div>
        </header>
        <PipelineStrip />
        {demoMode.value && (
          <div className="banner-demo">
            ⚠ Demo mode — API not connected. The data below is an illustrative built-in mock: it does not come from the
            pipeline and may not match real backend output.
          </div>
        )}
        <div className="content">
          <Routes>
            <Route index element={<Home />} />
            <Route path="data" element={<Data />} />
            <Route path="spec" element={<Spec />} />
            <Route path="cases">
              <Route index element={<Navigate to="generate" replace />} />
              <Route path="generate" element={<Generate />} />
              <Route path="review" element={<Review />} />
            </Route>
            <Route path="export" element={<Export />} />
            <Route path="advanced" element={<Settings />} />
            {/* Legacy paths from the pre-consolidation IA — old links and
                bookmarks keep working after the nav was reduced to six items. */}
            <Route path="analysis" element={<Navigate to={`${base}/data`} replace />} />
            <Route path="generate" element={<Navigate to={`${base}/cases/generate`} replace />} />
            <Route path="review" element={<Navigate to={`${base}/cases/review`} replace />} />
            <Route path="testsets" element={<Navigate to={`${base}/export`} replace />} />
            <Route path="settings" element={<Navigate to={`${base}/advanced`} replace />} />
            <Route path="*" element={<Navigate to={base} replace />} />
          </Routes>
        </div>
      </div>
    </div>
  );
}

function ThemeToggle() {
  const [dark, setDark] = useState(() => document.documentElement.classList.contains("dark"));
  return (
    <button
      className="theme-toggle"
      aria-label="Toggle dark mode"
      title="Toggle dark mode"
      onClick={() => {
        const next = document.documentElement.classList.toggle("dark");
        localStorage.setItem("theme", next ? "dark" : "light");
        setDark(next);
      }}
    >
      {dark ? (
        // Sun (shown in dark mode)
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            d="M12 3v1m0 16v1m9-9h-1M4 12H3m15.364 6.364l-.707-.707M6.343 6.343l-.707-.707m12.728 0l-.707.707M6.343 17.657l-.707.707M16 12a4 4 0 11-8 0 4 4 0 018 0z"
          />
        </svg>
      ) : (
        // Moon (shown in light mode)
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            d="M20.354 15.354A9 9 0 018.646 3.646 9.003 9.003 0 0012 21a9.003 9.003 0 008.354-5.646z"
          />
        </svg>
      )}
    </button>
  );
}

type BootPhase = "loading" | "unreachable" | "first-run" | "ready";

export default function App() {
  const [phase, setPhase] = useState<BootPhase>("loading");
  const [init, setInit] = useState<InitResult | null>(null);
  const [pid, setPid] = useState<string | null>(null);
  // Optional in-project landing path for the first-run hand-off — the demo
  // entry routes straight into the Data screen so the seeded pipeline is
  // visibly running instead of opening on a static dashboard.
  const [landing, setLanding] = useState<string | null>(null);

  // Boot: pick the client explicitly. VITE_DEMO → demo; else probe the API —
  // reachable → adopt the first project, empty → first-run screen, unreachable
  // → BackendUnavailable (never a silent demo fallback). Retry re-runs this.
  const boot = useCallback(() => {
    setPhase("loading");
    initApi()
      .then((res) => {
        setInit(res);
        if (res.unreachable) {
          setPhase("unreachable");
        } else if (res.needsProject) {
          setPhase("first-run");
        } else {
          setPid(res.project?.id ?? null);
          setPhase("ready");
        }
      })
      .catch(() => {
        setInit({ demo: false, unreachable: true, error: "startup probe failed" });
        setPhase("unreachable");
      });
  }, []);
  // boot is an imperative "probe the API on mount and on retry" action; the
  // setState calls are the point of the effect, not a render cascade.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(boot, [boot]);

  if (phase === "loading") return <div style={{ padding: 40, color: "var(--muted)" }}>Connecting to API…</div>;
  if (phase === "unreachable") return <BackendUnavailable error={init?.error} onRetry={boot} />;
  if (phase === "first-run" || pid === null) {
    return (
      <FirstRun
        onCreated={(p, opts) => {
          setPid(p.id);
          setLanding(opts?.landing ?? null);
          setPhase("ready");
        }}
      />
    );
  }
  return (
    <Routes>
      <Route path="/" element={<Navigate to={landing ? `/p/${pid}/${landing}` : `/p/${pid}`} replace />} />
      <Route path="/p/:pid/*" element={<ProjectLayout />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
