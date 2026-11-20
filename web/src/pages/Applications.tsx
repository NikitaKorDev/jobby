import { useCallback, useEffect, useState, type CSSProperties } from "react";
import { api, errorMessage, formatDate, relativeTime, resumeUrl, type Application, type Outcome } from "../api";
import {
  Avatar,
  Empty,
  ErrorBox,
  Icon,
  ListingLink,
  Loading,
  PageHead,
  confetti,
  useCountUp,
  useToast,
  type IconName,
} from "../ui";

const OUTCOMES: { value: Outcome; label: string; icon: IconName }[] = [
  { value: "no_response", label: "No response", icon: "minusCircle" },
  { value: "rejected", label: "Rejected", icon: "xCircle" },
  { value: "accepted", label: "Accepted", icon: "checkCircle" },
];

type Bucket = "pending" | Outcome;
type Filter = "all" | Bucket;

// Bar and legend order: still open first, then the outcomes.
const BUCKETS: { key: Bucket; label: string }[] = [
  { key: "pending", label: "Awaiting reply" },
  { key: "no_response", label: "No response" },
  { key: "rejected", label: "Rejected" },
  { key: "accepted", label: "Accepted" },
];

const bucketOf = (a: Application): Bucket => a.outcome ?? "pending";

export default function Applications({ onChange }: { onChange: () => void }) {
  const toast = useToast();
  const [items, setItems] = useState<Application[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [filter, setFilter] = useState<Filter>("all");

  const load = useCallback(() => {
    setError(null);
    api
      .applications()
      .then((r) => setItems(r.items))
      .catch((e) => setError(errorMessage(e)));
  }, []);

  useEffect(load, [load]);

  const setOutcome = async (app: Application, outcome: Outcome, button: HTMLElement) => {
    if (app.outcome === outcome) return;
    const previous = app.outcome;
    setBusy((b) => ({ ...b, [app.job_id]: true }));
    setItems((xs) => xs?.map((x) => (x.job_id === app.job_id ? { ...x, outcome } : x)) ?? xs);
    if (outcome === "accepted") confetti(button, 44);
    try {
      const r = await api.setOutcome(app.job_id, outcome);
      if (!r.ok) throw new Error("The server did not accept the outcome (application not found?).");
      const label = OUTCOMES.find((o) => o.value === outcome)?.label ?? outcome;
      toast(
        outcome === "accepted"
          ? `Congratulations! ${app.company ?? app.title ?? "Application"}: accepted`
          : `${app.company ?? app.title ?? "Application"}: ${label.toLowerCase()}`,
        "success",
      );
      onChange();
      // Pick up the server's outcome_at; a failure here does not undo the saved outcome.
      api
        .applications()
        .then((fresh) => setItems(fresh.items))
        .catch(() => {});
    } catch (e) {
      setItems((xs) => xs?.map((x) => (x.job_id === app.job_id ? { ...x, outcome: previous } : x)) ?? xs);
      toast(`Could not save outcome: ${errorMessage(e)}`, "error");
    } finally {
      setBusy((b) => {
        const copy = { ...b };
        delete copy[app.job_id];
        return copy;
      });
    }
  };

  const counts: Record<Bucket, number> = { pending: 0, no_response: 0, rejected: 0, accepted: 0 };
  for (const a of items ?? []) counts[bucketOf(a)]++;
  const visible = (items ?? []).filter((a) => filter === "all" || bucketOf(a) === filter);

  return (
    <section>
      <PageHead eyebrow="Step 3 · Track" title="Applications">
        Everything you've sent. Record the outcome when you hear back.
      </PageHead>

      {items === null ? (
        error ? (
          <ErrorBox message={error} onRetry={load} />
        ) : (
          <Loading text="Loading applications…" />
        )
      ) : (
        <>
          {error && <ErrorBox message={error} onRetry={load} />}
          {items.length === 0 ? (
            <Empty icon="send" title="No applications yet">
              <p>
                When a resume is ready on the <a href="#/tailored">Tailored</a> page, send it on the listing's site and
                press <strong>Mark as applied</strong>.
              </p>
            </Empty>
          ) : (
            <>
              <OutcomePanel total={items.length} counts={counts} filter={filter} onFilter={setFilter} />
              {visible.length === 0 ? (
                <Empty icon="inbox" title="Nothing here">
                  <p>
                    No applications match this filter.{" "}
                    <button type="button" className="btn-link" onClick={() => setFilter("all")}>
                      Show all
                    </button>
                  </p>
                </Empty>
              ) : (
                <ul className="rows">
                  {visible.map((a, i) => (
                    <li key={a.job_id} className="enter row-gap" style={{ "--i": Math.min(i, 8) } as CSSProperties}>
                      <article className={`card card-row outcome-${bucketOf(a)}`}>
                        <Avatar name={a.company ?? a.title} />
                        <div className="row-main">
                          <div className="row-title">
                            <h3>{a.title ?? "Untitled listing"}</h3>
                          </div>
                          <div className="row-sub">
                            <span className="company">{a.company ?? "Unknown company"}</span>
                            <span className="sep">·</span>
                            <span title={formatDate(a.applied_at)}>Applied {relativeTime(a.applied_at)}</span>
                            <span className="sep">·</span>
                            <ListingLink url={a.url} />
                          </div>
                          {a.file_name && (
                            <a className="file file-compact" href={resumeUrl(a.job_id)} download={a.file_name}>
                              <span className="file-icon">
                                <Icon name="doc" size={14} />
                              </span>
                              <span className="file-name">{a.file_name}</span>
                              <Icon name="download" size={14} className="file-dl" />
                            </a>
                          )}
                        </div>
                        <div className="row-aside row-aside-outcome">
                          <div
                            className="outcome-seg"
                            role="radiogroup"
                            aria-label={`Outcome for ${a.title ?? a.job_id}`}
                          >
                            {OUTCOMES.map((o) => {
                              const on = a.outcome === o.value;
                              return (
                                <button
                                  key={o.value}
                                  type="button"
                                  role="radio"
                                  aria-checked={on}
                                  className={on ? `oc oc-${o.value} on` : `oc oc-${o.value}`}
                                  disabled={!!busy[a.job_id]}
                                  onClick={(e) => setOutcome(a, o.value, e.currentTarget)}
                                >
                                  <Icon name={o.icon} size={14} />
                                  <span>{o.label}</span>
                                </button>
                              );
                            })}
                          </div>
                          <div className="outcome-note muted small">
                            {a.outcome_at ? (
                              <span title={formatDate(a.outcome_at)}>Updated {relativeTime(a.outcome_at)}</span>
                            ) : (
                              "Awaiting reply"
                            )}
                          </div>
                        </div>
                      </article>
                    </li>
                  ))}
                </ul>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}

function OutcomePanel({
  total,
  counts,
  filter,
  onFilter,
}: {
  total: number;
  counts: Record<Bucket, number>;
  filter: Filter;
  onFilter: (f: Filter) => void;
}) {
  const shown = useCountUp(total);
  const heard = counts.rejected + counts.accepted;
  const pct = (n: number) => `${Math.round((n / total) * 100)}%`;
  const summary = BUCKETS.map((b) => `${counts[b.key]} ${b.label.toLowerCase()}`).join(", ");
  return (
    <div className="panel outcome-panel">
      <div className="hero">
        <div className="hero-value">{shown}</div>
        <div className="hero-label">{total === 1 ? "application sent" : "applications sent"}</div>
        <div className="hero-sub">
          {heard > 0 ? (
            <>
              Heard back on <strong>{pct(heard)}</strong>
            </>
          ) : (
            "No replies recorded yet"
          )}
        </div>
      </div>
      <div className="outcome-viz">
        <div className="segbar" role="img" aria-label={`Outcomes: ${summary}`}>
          {BUCKETS.filter((b) => counts[b.key] > 0).map((b) => (
            <span
              key={b.key}
              className={`segbar-part b-${b.key}`}
              style={{ flexGrow: counts[b.key] }}
              title={`${b.label}: ${counts[b.key]} (${pct(counts[b.key])})`}
            />
          ))}
        </div>
        <div className="legend" role="group" aria-label="Filter by outcome">
          <button
            type="button"
            className={filter === "all" ? "legend-item on" : "legend-item"}
            aria-pressed={filter === "all"}
            onClick={() => onFilter("all")}
          >
            <span>All</span>
            <span className="legend-count">{total}</span>
          </button>
          {BUCKETS.map((b) => (
            <button
              key={b.key}
              type="button"
              className={filter === b.key ? "legend-item on" : "legend-item"}
              aria-pressed={filter === b.key}
              onClick={() => onFilter(filter === b.key ? "all" : b.key)}
            >
              <span className={`legend-dot b-${b.key}`} aria-hidden="true" />
              <span>{b.label}</span>
              <span className="legend-count">{counts[b.key]}</span>
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
