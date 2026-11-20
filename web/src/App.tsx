import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, errorMessage, formatDate, relativeTime, type Stats } from "./api";
import { ConfirmProvider, Icon, ToastProvider, type IconName } from "./ui";
import Processed from "./pages/Processed";
import Tailored from "./pages/Tailored";
import Applications from "./pages/Applications";

type Route = "processed" | "tailored" | "applications";

const ROUTES: { id: Route; label: string; icon: IconName }[] = [
  { id: "processed", label: "Review", icon: "sparkles" },
  { id: "tailored", label: "Tailored", icon: "doc" },
  { id: "applications", label: "Applied", icon: "send" },
];

function currentRoute(): Route {
  const h = window.location.hash.replace(/^#\/?/, "");
  return ROUTES.some((r) => r.id === h) ? (h as Route) : "processed";
}

export const count = (stats: Stats | null, key: string) => stats?.counts?.[key] ?? 0;

export default function App() {
  const [route, setRoute] = useState<Route>(currentRoute);
  const [stats, setStats] = useState<Stats | null>(null);
  const [statsError, setStatsError] = useState<string | null>(null);

  const refreshStats = useCallback(() => {
    api
      .stats()
      .then((s) => {
        setStats(s);
        setStatsError(null);
      })
      .catch((e) => setStatsError(errorMessage(e)));
  }, []);

  useEffect(() => {
    const onHash = () => setRoute(currentRoute());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  // Refresh the header counts on every navigation.
  useEffect(() => {
    refreshStats();
    const label = ROUTES.find((r) => r.id === route)?.label;
    document.title = label ? `${label} · Jobby` : "Jobby";
    window.scrollTo({ top: 0 });
  }, [route, refreshStats]);

  return (
    <ToastProvider>
      <ConfirmProvider>
        <div className="ambient" aria-hidden="true">
          <span className="blob blob-a" />
          <span className="blob blob-b" />
          <span className="blob blob-c" />
        </div>
        <header className="topbar">
          <div className="topbar-inner">
            <a className="brand" href="#/processed" aria-label="Jobby home">
              <span className="brand-mark">
                <Icon name="briefcase" size={17} />
              </span>
              <span className="brand-name">Jobby</span>
            </a>
            <SegmentedNav route={route} stats={stats} />
            <LastRun stats={stats} error={statsError} />
          </div>
        </header>
        {statsError && (
          <div className="stats-error" role="alert">
            <Icon name="alert" size={15} /> Counts unavailable: {statsError}
          </div>
        )}
        <main className="main" key={route}>
          {route === "processed" && <Processed stats={stats} onChange={refreshStats} />}
          {route === "tailored" && <Tailored onChange={refreshStats} />}
          {route === "applications" && <Applications onChange={refreshStats} />}
        </main>
      </ConfirmProvider>
    </ToastProvider>
  );
}

function navCount(route: Route, stats: Stats | null): number | null {
  if (!stats) return null;
  if (route === "processed") return count(stats, "worth_it_yes");
  if (route === "tailored")
    return count(stats, "queued") + count(stats, "generating") + count(stats, "ready") + count(stats, "failed");
  return count(stats, "applications");
}

function SegmentedNav({ route, stats }: { route: Route; stats: Stats | null }) {
  const links = useRef<Partial<Record<Route, HTMLAnchorElement | null>>>({});
  const [thumb, setThumb] = useState<{ x: number; w: number } | null>(null);
  const [animate, setAnimate] = useState(false);

  useLayoutEffect(() => {
    const measure = () => {
      const el = links.current[route];
      if (el) setThumb({ x: el.offsetLeft, w: el.offsetWidth });
    };
    measure();
    const observer = new ResizeObserver(measure);
    Object.values(links.current).forEach((el) => el && observer.observe(el));
    return () => observer.disconnect();
  }, [route, stats]);

  // Only slide once the first position is painted, so it doesn't fly in from the left.
  useEffect(() => {
    if (thumb && !animate) requestAnimationFrame(() => setAnimate(true));
  }, [thumb, animate]);

  return (
    <nav className="seg" aria-label="Pages">
      {thumb && (
        <span
          className={animate ? "seg-thumb seg-thumb-anim" : "seg-thumb"}
          style={{ transform: `translateX(${thumb.x}px)`, width: thumb.w }}
          aria-hidden="true"
        />
      )}
      {ROUTES.map((r) => {
        const value = navCount(r.id, stats);
        const active = r.id === route;
        return (
          <a
            key={r.id}
            ref={(el) => {
              links.current[r.id] = el;
            }}
            href={`#/${r.id}`}
            className={active ? "seg-item active" : "seg-item"}
            aria-current={active ? "page" : undefined}
          >
            <Icon name={r.icon} size={15} />
            <span>{r.label}</span>
            {value !== null && <span className="seg-count">{value}</span>}
          </a>
        );
      })}
    </nav>
  );
}

function lastRunAt(lastRun: Record<string, unknown> | null): string | null {
  if (!lastRun) return null;
  for (const key of ["finished_at", "ended_at", "stopped_at", "started_at", "at"]) {
    const v = lastRun[key];
    if (typeof v === "string" && v) return v;
  }
  return null;
}

function LastRun({ stats, error }: { stats: Stats | null; error: string | null }) {
  if (error) {
    return (
      <span className="last-run last-run-error" title={error}>
        <span className="dot" /> Offline
      </span>
    );
  }
  if (!stats?.last_run) return <span className="last-run last-run-empty" />;
  const at = lastRunAt(stats.last_run);
  return (
    <span className="last-run" title={`Last determinator run\n${JSON.stringify(stats.last_run, null, 2)}`}>
      <span className="dot" />
      <span className="last-run-label">Last run</span>
      <span className="last-run-time">{at ? relativeTime(at) : "recorded"}</span>
      {at && <span className="sr-only">({formatDate(at)})</span>}
    </span>
  );
}
