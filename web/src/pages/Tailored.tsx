import { useCallback, useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { api, errorMessage, formatDate, relativeTime, resumeUrl, type QueueItem } from "../api";
import {
  Avatar,
  Empty,
  ErrorBox,
  Icon,
  ListingLink,
  Loading,
  PageHead,
  SectionHead,
  Spinner,
  StatTile,
  confetti,
  prefersReducedMotion,
  useLeaving,
  useToast,
} from "../ui";

const POLL_MS = 3000;
const ACTIVE = new Set(["queued", "generating"]);
// How long the "Applied ✓" state shows before the card collapses.
const DONE_PAUSE_MS = 650;

type Busy = "applied" | "done" | "retry";

const wait = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms));

export default function Tailored({ onChange }: { onChange: () => void }) {
  const toast = useToast();
  const { leaving, leave } = useLeaving();
  const [items, setItems] = useState<QueueItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<Record<string, Busy>>({});
  const timer = useRef<number | undefined>(undefined);
  const alive = useRef(true);
  const lastActive = useRef(false);

  const fetchQueue = useCallback(async () => {
    window.clearTimeout(timer.current);
    try {
      const r = await api.queue();
      if (!alive.current) return;
      setItems(r.items);
      setError(null);
      const active = r.items.some((x) => ACTIVE.has(x.status));
      // A job finished since the last poll: header counts changed.
      if (lastActive.current && !active) onChange();
      lastActive.current = active;
      if (active) timer.current = window.setTimeout(fetchQueue, POLL_MS);
    } catch (e) {
      if (!alive.current) return;
      setError(errorMessage(e));
      // Keep polling through transient errors while work is in flight.
      if (lastActive.current) timer.current = window.setTimeout(fetchQueue, POLL_MS);
    }
  }, [onChange]);

  useEffect(() => {
    alive.current = true;
    fetchQueue();
    return () => {
      alive.current = false;
      window.clearTimeout(timer.current);
    };
  }, [fetchQueue]);

  const setRowBusy = (jobId: string, what: Busy | null) =>
    setBusy((b) => {
      const copy = { ...b };
      if (what) copy[jobId] = what;
      else delete copy[jobId];
      return copy;
    });

  const name = (it: QueueItem) => `${it.title ?? "Untitled"}${it.company ? ` at ${it.company}` : ""}`;

  const markApplied = async (it: QueueItem, button: HTMLElement) => {
    setRowBusy(it.job_id, "applied");
    try {
      const r = await api.markApplied(it.job_id);
      if (!r.ok) {
        toast(`Could not mark ${name(it)} as applied (it is not ready).`, "error");
        await fetchQueue();
        return;
      }
      setRowBusy(it.job_id, "done");
      confetti(button, 20);
      toast(`Applied: ${name(it)}. It's on the Applied page now.`, "success");
      if (!prefersReducedMotion()) await wait(DONE_PAUSE_MS);
      await leave(it.job_id);
      // Gone from the queue: drop it locally instead of waiting for the refetch.
      setItems((xs) => xs?.filter((x) => x.job_id !== it.job_id) ?? xs);
      onChange();
      void fetchQueue();
    } catch (e) {
      toast(`Mark as applied failed: ${errorMessage(e)}`, "error");
    } finally {
      setRowBusy(it.job_id, null);
    }
  };

  const retry = async (it: QueueItem) => {
    setRowBusy(it.job_id, "retry");
    try {
      const r = await api.retry(it.job_id);
      if (r.ok) toast(`Retrying: ${name(it)}`, "success");
      else toast(`Could not retry ${name(it)} (it is not in a failed state).`, "error");
      onChange();
      await fetchQueue();
    } catch (e) {
      toast(`Retry failed: ${errorMessage(e)}`, "error");
    } finally {
      setRowBusy(it.job_id, null);
    }
  };

  const all = items ?? [];
  const ready = all.filter((x) => x.status === "ready");
  const active = all.filter((x) => ACTIVE.has(x.status));
  const failed = all.filter((x) => x.status === "failed");
  const polling = active.length > 0;

  const row = (it: QueueItem, i: number, body: ReactNode, aside?: ReactNode) => (
    <li
      key={it.job_id}
      className={leaving.has(it.job_id) ? "enter collapse is-leaving" : "enter collapse"}
      style={{ "--i": Math.min(i, 8) } as CSSProperties}
    >
      <div className="collapse-inner">
      <article className={`card card-row status-${it.status}`}>
        <Avatar name={it.company ?? it.title} />
        <div className="row-main">
          <div className="row-title">
            <h3>{it.title ?? "Untitled listing"}</h3>
          </div>
          <div className="row-sub">
            <span className="company">{it.company ?? "Unknown company"}</span>
            <span className="sep">·</span>
            <span title={formatDate(it.updated_at)}>Updated {relativeTime(it.updated_at)}</span>
            {(it.attempts ?? 0) > 1 && (
              <>
                <span className="sep">·</span>
                <span>Attempt {it.attempts}</span>
              </>
            )}
            <span className="sep">·</span>
            <ListingLink url={it.url} />
          </div>
          {body}
        </div>
        {aside && <div className="row-aside">{aside}</div>}
      </article>
      </div>
    </li>
  );

  return (
    <section>
      <PageHead
        eyebrow={
          <>
            Step 2 · Tailor
            {polling && (
              <span className="live-pill">
                <span className="live-dot" /> Live
              </span>
            )}
          </>
        }
        title="Tailored resumes"
      >
        Download a ready resume, send it on the listing's site, then mark it as applied.
        {polling && <span className="muted"> Refreshing every 3 s while resumes are generated.</span>}
      </PageHead>

      <div className="tiles">
        <StatTile label="Ready to send" value={ready.length} icon="doc" tone="green" />
        <StatTile label="In progress" value={active.length} icon="sparkles" tone="indigo" />
        <StatTile label="Failed" value={failed.length} icon="alert" tone="red" />
      </div>

      {error && items && <ErrorBox message={error} onRetry={fetchQueue} />}
      {items === null ? (
        error ? (
          <ErrorBox message={error} onRetry={fetchQueue} />
        ) : (
          <Loading text="Loading queue…" />
        )
      ) : items.length === 0 ? (
        <Empty icon="doc" title="No resumes in the queue">
          <p>
            Press <strong>Apply</strong> on a listing in <a href="#/processed">Review</a> to generate a tailored resume.
          </p>
        </Empty>
      ) : (
        <>
          {ready.length > 0 && (
            <div className="section">
              <SectionHead title="Ready to send" count={ready.length} />
              <ul className="rows">
                {ready.map((it, i) => {
                  const state = busy[it.job_id];
                  return row(
                    it,
                    i,
                    <a className="file" href={resumeUrl(it.job_id)} download={it.file_name ?? undefined}>
                      <span className="file-icon">
                        <Icon name="doc" size={16} />
                      </span>
                      <span className="file-name">{it.file_name ?? "Tailored resume.docx"}</span>
                      <Icon name="download" size={15} className="file-dl" />
                    </a>,
                    <button
                      type="button"
                      className={state === "done" ? "btn btn-success" : "btn btn-primary"}
                      disabled={!!state}
                      onClick={(e) => markApplied(it, e.currentTarget)}
                    >
                      {state === "applied" ? <Spinner /> : <Icon name={state === "done" ? "check" : "send"} size={15} />}
                      {state === "applied" ? "Saving…" : state === "done" ? "Applied" : "Mark as applied"}
                    </button>,
                  );
                })}
              </ul>
            </div>
          )}

          {active.length > 0 && (
            <div className="section">
              <SectionHead title="In progress" count={active.length} />
              <ul className="rows">
                {active.map((it, i) =>
                  row(
                    it,
                    i,
                    <div className="progress-line">
                      <div className={`progress ${it.status === "generating" ? "progress-run" : "progress-wait"}`}>
                        <span />
                      </div>
                      <span className="progress-label">
                        {it.status === "generating" ? "Writing your resume…" : "Waiting for the worker…"}
                      </span>
                    </div>,
                    <span className={`pill pill-${it.status}`}>
                      {it.status === "generating" ? <Spinner /> : <Icon name="clock" size={13} />}
                      {it.status === "generating" ? "Generating" : "Queued"}
                    </span>,
                  ),
                )}
              </ul>
            </div>
          )}

          {failed.length > 0 && (
            <div className="section">
              <SectionHead title="Needs attention" count={failed.length} />
              <ul className="rows">
                {failed.map((it, i) =>
                  row(
                    it,
                    i,
                    <div className="error-detail">{it.error || "Generation failed (no error message)."}</div>,
                    <button
                      type="button"
                      className="btn btn-fill"
                      disabled={!!busy[it.job_id]}
                      onClick={() => retry(it)}
                    >
                      {busy[it.job_id] ? <Spinner /> : <Icon name="refresh" size={15} />}
                      {busy[it.job_id] ? "Retrying…" : "Retry"}
                    </button>,
                  ),
                )}
              </ul>
            </div>
          )}
        </>
      )}
    </section>
  );
}
