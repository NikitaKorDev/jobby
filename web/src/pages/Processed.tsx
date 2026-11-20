import { useCallback, useEffect, useState, type CSSProperties } from "react";
import { api, errorMessage, formatDate, relativeTime, type Listing, type Stats } from "../api";
import {
  Empty,
  ErrorBox,
  Icon,
  ListingLink,
  Loading,
  PageHead,
  ScoreRing,
  Spinner,
  StatTile,
  scoreTier,
  useConfirm,
  useLeaving,
  useToast,
} from "../ui";

const PAGE_SIZE = 50;

export default function Processed({ stats, onChange }: { stats: Stats | null; onChange: () => void }) {
  const toast = useToast();
  const confirm = useConfirm();
  const { leaving, leave } = useLeaving();
  const [items, setItems] = useState<Listing[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<Record<string, string>>({});

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    api
      .listings(PAGE_SIZE, 0)
      .then((r) => {
        setItems(r.items);
        setTotal(r.total);
      })
      .catch((e) => setError(errorMessage(e)))
      .finally(() => setLoading(false));
  }, []);

  useEffect(load, [load]);

  // Rows removed by Apply/Reject are gone on the server too, so the next page
  // starts at the number of rows still shown.
  const loadMore = () => {
    setLoadingMore(true);
    api
      .listings(PAGE_SIZE, items.length)
      .then((r) => {
        setItems((prev) => {
          const seen = new Set(prev.map((x) => x.job_id));
          return [...prev, ...r.items.filter((x) => !seen.has(x.job_id))];
        });
        setTotal(r.total);
      })
      .catch((e) => toast(errorMessage(e), "error"))
      .finally(() => setLoadingMore(false));
  };

  const removeRow = async (jobId: string) => {
    await leave(jobId);
    setItems((prev) => prev.filter((x) => x.job_id !== jobId));
    setTotal((t) => Math.max(0, t - 1));
    onChange();
  };

  const setRowBusy = (jobId: string, what: string | null) =>
    setBusy((b) => {
      const copy = { ...b };
      if (what) copy[jobId] = what;
      else delete copy[jobId];
      return copy;
    });

  const name = (l: Listing) => `${l.title ?? "Untitled"}${l.company ? ` at ${l.company}` : ""}`;

  const reject = async (l: Listing) => {
    const ok = await confirm({
      title: "Reject this listing?",
      message: (
        <>
          <strong>{name(l)}</strong>
          <br />
          Its stored data is deleted and it won't be shown again.
        </>
      ),
      confirmLabel: "Reject",
      tone: "danger",
      icon: "xCircle",
    });
    if (!ok) return;
    setRowBusy(l.job_id, "reject");
    try {
      await api.reject(l.job_id);
      toast(`Rejected: ${name(l)}`);
      await removeRow(l.job_id);
    } catch (e) {
      toast(`Reject failed: ${errorMessage(e)}`, "error");
    } finally {
      setRowBusy(l.job_id, null);
    }
  };

  const apply = async (l: Listing, force = false): Promise<void> => {
    setRowBusy(l.job_id, "apply");
    try {
      const r = await api.apply(l.job_id, force);
      if (r.result === "queued") {
        toast(`Tailoring a resume for ${name(l)}`, "success");
        await removeRow(l.job_id);
      } else if (r.result === "gone") {
        toast(`${name(l)} is no longer online and was removed.${r.detail ? ` (${r.detail})` : ""}`, "info");
        await removeRow(l.job_id);
      } else if (r.result === "inconclusive") {
        setRowBusy(l.job_id, null);
        const ok = await confirm({
          title: "Couldn't confirm it's still online",
          message: (
            <>
              <strong>{name(l)}</strong>
              <br />
              {r.detail || "The check was inconclusive."}
            </>
          ),
          confirmLabel: "Tailor anyway",
          icon: "globe",
        });
        if (ok) await apply(l, true);
        return;
      } else {
        toast(`Unexpected apply result: ${String((r as { result: unknown }).result)}`, "error");
      }
    } catch (e) {
      toast(`Apply failed: ${errorMessage(e)}`, "error");
    } finally {
      setRowBusy(l.job_id, null);
    }
  };

  const toReview = stats ? (stats.counts.worth_it_yes ?? 0) : total;

  return (
    <section>
      <PageHead eyebrow="Step 1 · Review" title="Worth a look">
        Listings the model judged worth applying to, best fit first. Apply to get a tailored resume, or reject to clear
        it out.
      </PageHead>

      <div className="tiles">
        <StatTile label="To review" value={toReview} icon="sparkles" tone="blue" />
        <StatTile
          label="Filtered out"
          value={stats?.counts.worth_it_no ?? 0}
          icon="layers"
          tone="gray"
          title="Listings the model judged not worth applying to"
        />
        <StatTile label="Rejected by you" value={stats?.counts.rejected ?? 0} icon="xCircle" tone="red" />
      </div>

      {loading ? (
        <Loading text="Loading listings…" />
      ) : error ? (
        <ErrorBox message={error} onRetry={load} />
      ) : items.length === 0 ? (
        <Empty icon="checkCircle" title="You're all caught up">
          <p>Run the determinator batch to process new listings, then come back here.</p>
        </Empty>
      ) : (
        <>
          <div className="list-meta">
            Showing <strong>{items.length}</strong> of {total} · sorted by fit score
          </div>
          <ul className="cards">
            {items.map((l, i) => (
              <ListingCard
                key={l.job_id}
                index={i}
                listing={l}
                busy={busy[l.job_id]}
                leaving={leaving.has(l.job_id)}
                onApply={() => apply(l)}
                onReject={() => reject(l)}
              />
            ))}
          </ul>
          {items.length < total && (
            <div className="more">
              <button type="button" className="btn btn-fill btn-lg" onClick={loadMore} disabled={loadingMore}>
                {loadingMore ? <Spinner /> : null}
                {loadingMore ? "Loading…" : `Show more · ${total - items.length} left`}
              </button>
            </div>
          )}
        </>
      )}
    </section>
  );
}

const WORK_MODE_LABEL: Record<string, string> = { remote: "Remote", hybrid: "Hybrid", office: "On-site" };

const capitalize = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

function ListingCard({
  listing: l,
  index,
  busy,
  leaving,
  onApply,
  onReject,
}: {
  listing: Listing;
  index: number;
  busy: string | undefined;
  leaving: boolean;
  onApply: () => void;
  onReject: () => void;
}) {
  const missing = l.missing_required ?? [];
  const tier = scoreTier(l.chance);
  const style = { "--i": index % PAGE_SIZE > 8 ? 8 : index % PAGE_SIZE } as CSSProperties;
  return (
    <li className={leaving ? "enter collapse is-leaving" : "enter collapse"} style={style}>
      <div className="collapse-inner">
      <article className="card card-listing">
        <div className="card-head">
          <ScoreRing value={l.chance} />
          <div className="card-title">
            <div className={`tier tier-${tier.key}`}>{tier.label}</div>
            <h2>{l.title ?? "Untitled listing"}</h2>
            <div className="company">{l.company ?? "Unknown company"}</div>
          </div>
        </div>

        <div className="meta">
          {l.city && (
            <span className="meta-item">
              <Icon name="pin" size={14} /> {l.city}
            </span>
          )}
          {l.work_mode && (
            <span className="meta-item">
              <Icon name="laptop" size={14} /> {WORK_MODE_LABEL[l.work_mode] ?? capitalize(l.work_mode)}
            </span>
          )}
          {l.seniority && (
            <span className="meta-item">
              <Icon name="user" size={14} /> {capitalize(l.seniority)}
            </span>
          )}
          {l.board && (
            <span className="meta-item">
              <Icon name="globe" size={14} /> {l.board}
            </span>
          )}
        </div>

        {l.role_summary && <p className="summary">{l.role_summary}</p>}

        {l.reasoning && (
          <div className="why">
            <div className="why-label">
              <Icon name="sparkles" size={13} /> Why it fits
            </div>
            <p>{l.reasoning}</p>
          </div>
        )}

        {missing.length > 0 && (
          <div className="chips" aria-label="Missing required technologies">
            <span className="chips-label">Missing</span>
            {missing.map((m) => (
              <span key={m} className="chip chip-warn">
                {m}
              </span>
            ))}
          </div>
        )}

        <footer className="card-foot">
          <div className="card-links">
            <ListingLink url={l.url} />
            {l.processed_at && (
              <span className="muted small" title={formatDate(l.processed_at)}>
                Processed {relativeTime(l.processed_at)}
              </span>
            )}
          </div>
          <div className="actions">
            <button type="button" className="btn btn-fill" onClick={onReject} disabled={!!busy}>
              {busy === "reject" ? <Spinner /> : <Icon name="x" size={15} />}
              {busy === "reject" ? "Rejecting…" : "Reject"}
            </button>
            <button type="button" className="btn btn-primary" onClick={onApply} disabled={!!busy}>
              {busy === "apply" ? <Spinner /> : null}
              {busy === "apply" ? "Checking…" : "Apply"}
              {busy !== "apply" && <Icon name="arrowRight" size={15} />}
            </button>
          </div>
        </footer>
      </article>
      </div>
    </li>
  );
}
