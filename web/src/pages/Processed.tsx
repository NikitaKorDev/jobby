import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import {
  api,
  errorMessage,
  formatDate,
  relativeDay,
  relativeTime,
  type Facets,
  type Listing,
  type ListingQuery,
  type ListingSort,
  type Origin,
  type SeniorityFilter,
  type Stats,
  type WorkModeFilter,
} from "../api";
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
  type IconName,
} from "../ui";

const PAGE_SIZE = 50;

// -- filters -------------------------------------------------------------------------

interface Filters {
  origin: Origin | null;
  board: string | null;
  work_mode: WorkModeFilter | null;
  seniority: SeniorityFilter | null;
  q: string;
  min_chance: number | null;
  sort: ListingSort;
}

const DEFAULT_FILTERS: Filters = {
  origin: null,
  board: null,
  work_mode: null,
  seniority: null,
  q: "",
  min_chance: null,
  sort: "fit",
};

const STORAGE_KEY = "jobby.review.filters";

const ORIGINS: { value: Origin | null; label: string; icon?: IconName }[] = [
  { value: null, label: "All" },
  { value: "foreign", label: "Foreign", icon: "globe" },
  { value: "polish", label: "Polish" },
];

const SORTS: { value: ListingSort; label: string }[] = [
  { value: "fit", label: "Best fit" },
  { value: "newest", label: "Newest" },
];

const WORK_MODES: WorkModeFilter[] = ["remote", "hybrid", "office", "unknown"];
const LEVELS: SeniorityFilter[] = ["intern", "junior", "mid", "senior", "lead", "expert", "manager", "unknown"];
const MIN_CHANCE = [
  { value: 40, label: "Fit 40+" },
  { value: 70, label: "Fit 70+" },
];

const WORK_MODE_LABEL: Record<string, string> = { remote: "Remote", hybrid: "Hybrid", office: "On-site", unknown: "Not stated" };

const capitalize = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const levelLabel = (level: string) => (level === "unknown" ? "Not stated" : capitalize(level));

function pick<T extends string>(value: unknown, allowed: readonly T[]): T | null {
  return typeof value === "string" && (allowed as readonly string[]).includes(value) ? (value as T) : null;
}

/** Filters from the last visit; anything malformed falls back to the default. */
function loadFilters(): Filters {
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "null") as Record<string, unknown> | null;
    if (!raw || typeof raw !== "object") return DEFAULT_FILTERS;
    const chance = Number(raw.min_chance);
    return {
      origin: pick(raw.origin, ["foreign", "polish"] as const),
      board: typeof raw.board === "string" && raw.board ? raw.board : null,
      work_mode: pick(raw.work_mode, WORK_MODES),
      seniority: pick(raw.seniority, LEVELS),
      q: typeof raw.q === "string" ? raw.q.slice(0, 200) : "",
      min_chance: raw.min_chance != null && Number.isInteger(chance) && chance >= 0 && chance <= 100 ? chance : null,
      sort: pick(raw.sort, ["fit", "newest"] as const) ?? "fit",
    };
  } catch {
    return DEFAULT_FILTERS;
  }
}

/** True when any filter (not the sort order) narrows the list. */
const isFiltered = (f: Filters) =>
  f.origin !== null || f.board !== null || f.work_mode !== null || f.seniority !== null || f.q.trim() !== "" || f.min_chance !== null;

function useDebounced<T>(value: T, delay: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delay);
    return () => window.clearTimeout(timer);
  }, [value, delay]);
  return debounced;
}

// -- page ----------------------------------------------------------------------------

export default function Processed({ stats, onChange }: { stats: Stats | null; onChange: () => void }) {
  const toast = useToast();
  const confirm = useConfirm();
  const { leaving, leave } = useLeaving();
  const [items, setItems] = useState<Listing[]>([]);
  const [total, setTotal] = useState(0);
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<Record<string, string>>({});
  const [filters, setFilters] = useState<Filters>(loadFilters);
  const [facets, setFacets] = useState<Facets | null>(null);

  const search = useDebounced(filters.q.trim(), 250);
  const query = useMemo<ListingQuery>(
    () => ({
      origin: filters.origin,
      board: filters.board,
      work_mode: filters.work_mode,
      seniority: filters.seniority,
      q: search,
      min_chance: filters.min_chance,
      sort: filters.sort,
    }),
    [filters.origin, filters.board, filters.work_mode, filters.seniority, search, filters.min_chance, filters.sort],
  );

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(filters));
    } catch {
      // storage full or disabled: filters just won't survive a reload
    }
  }, [filters]);

  const refreshFacets = useCallback(() => {
    api
      .facets()
      .then(setFacets)
      .catch(() => setFacets(null)); // counts are a nicety; filtering still works without them
  }, []);

  useEffect(refreshFacets, [refreshFacets]);

  // A newer filter change supersedes any request still in flight.
  const requestId = useRef(0);
  const load = useCallback(() => {
    const id = ++requestId.current;
    setLoading(true);
    setError(null);
    api
      .listings(PAGE_SIZE, 0, query)
      .then((r) => {
        if (id !== requestId.current) return;
        setItems(r.items);
        setTotal(r.total);
        setLoaded(true);
      })
      .catch((e) => {
        if (id === requestId.current) setError(errorMessage(e));
      })
      .finally(() => {
        if (id === requestId.current) setLoading(false);
      });
  }, [query]);

  useEffect(load, [load]);

  // Rows removed by Apply/Reject are gone on the server too, so the next page
  // starts at the number of rows still shown.
  const loadMore = () => {
    const id = requestId.current;
    setLoadingMore(true);
    api
      .listings(PAGE_SIZE, items.length, query)
      .then((r) => {
        if (id !== requestId.current) return;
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
    refreshFacets();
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
  const filtered = isFiltered(filters);
  const clearFilters = () => setFilters((f) => ({ ...DEFAULT_FILTERS, sort: f.sort }));

  let body: ReactNode;
  if (!loaded && loading) {
    body = <Loading text="Loading listings…" />;
  } else if (error) {
    body = <ErrorBox message={error} onRetry={load} />;
  } else if (items.length === 0) {
    body = filtered ? (
      <Empty icon="search" title="No listings match these filters">
        <p>
          <button type="button" className="btn-link" onClick={clearFilters}>
            Clear the filters
          </button>{" "}
          to see all {toReview.toLocaleString()} listings to review.
        </p>
      </Empty>
    ) : (
      <Empty icon="checkCircle" title="You're all caught up">
        <p>Run the determinator batch to process new listings, then come back here.</p>
      </Empty>
    );
  } else {
    body = (
      <>
        <div className="list-meta" aria-live="polite">
          Showing <strong>{items.length}</strong> of {total.toLocaleString()}
          {filtered ? " matching" : ""} · sorted by {filters.sort === "newest" ? "newest posting" : "fit score"}
          {loading && <Spinner />}
        </div>
        <ul className={loading ? "cards is-refreshing" : "cards"} aria-busy={loading}>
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
            <button type="button" className="btn btn-fill btn-lg" onClick={loadMore} disabled={loadingMore || loading}>
              {loadingMore ? <Spinner /> : null}
              {loadingMore ? "Loading…" : `Show more · ${(total - items.length).toLocaleString()} left`}
            </button>
          </div>
        )}
      </>
    );
  }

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

      <FilterBar filters={filters} facets={facets} onChange={setFilters} onClear={clearFilters} />

      {body}
    </section>
  );
}

// -- filter bar ----------------------------------------------------------------------

function FilterBar({
  filters,
  facets,
  onChange,
  onClear,
}: {
  filters: Filters;
  facets: Facets | null;
  onChange: (next: Filters) => void;
  onClear: () => void;
}) {
  const set = <K extends keyof Filters>(key: K, value: Filters[K]) => onChange({ ...filters, [key]: value });

  const boardOrigin = (board: string | null) => facets?.boards.find((b) => b.board === board)?.origin ?? null;
  const setOrigin = (origin: Origin | null) => {
    // A board from the other side would leave the list empty; drop it.
    const keepBoard = origin === null || filters.board === null || boardOrigin(filters.board) === origin;
    onChange({ ...filters, origin, board: keepBoard ? filters.board : null });
  };

  const originCount = (origin: Origin | null) => (origin === null ? facets?.total : facets?.origin[origin]);

  const boards = (facets?.boards ?? []).filter((b) => filters.origin === null || b.origin === filters.origin);
  const boardOptions: Option[] = boards.map((b) => ({ value: b.board, label: b.board, count: b.count }));
  if (filters.board && !boards.some((b) => b.board === filters.board)) {
    boardOptions.push({ value: filters.board, label: filters.board });
  }

  const present = (all: readonly string[], counts: Record<string, number> | undefined, selected: string | null) =>
    all.filter((value) => !counts || (counts[value] ?? 0) > 0 || value === selected);

  const modeOptions: Option[] = present(WORK_MODES, facets?.work_modes, filters.work_mode).map((value) => ({
    value,
    label: WORK_MODE_LABEL[value] ?? capitalize(value),
    count: facets?.work_modes[value],
  }));
  const levelOptions: Option[] = present(LEVELS, facets?.seniority, filters.seniority).map((value) => ({
    value,
    label: levelLabel(value),
    count: facets?.seniority[value],
  }));
  const chanceOptions: Option[] = MIN_CHANCE.map((c) => ({ value: String(c.value), label: c.label }));

  return (
    <div className="filters" role="search" aria-label="Filter listings">
      <div className="filter-row">
        <div className="fseg" role="radiogroup" aria-label="Where the job is listed">
          {ORIGINS.map((o) => {
            const on = filters.origin === o.value;
            const count = originCount(o.value);
            return (
              <button
                key={o.label}
                type="button"
                role="radio"
                aria-checked={on}
                className={on ? "fseg-item on" : "fseg-item"}
                onClick={() => setOrigin(o.value)}
                title={
                  o.value === "foreign"
                    ? "Listings from boards outside Poland (remote boards such as himalayas, wellfound, euremotejobs)"
                    : o.value === "polish"
                      ? "Listings from Polish boards (justjoin, nofluff, bulldogjobs, pracuj, olx)"
                      : undefined
                }
              >
                {o.icon && <Icon name={o.icon} size={14} />}
                {o.label}
                {count !== undefined && <span className="fseg-count">{count.toLocaleString()}</span>}
              </button>
            );
          })}
        </div>

        <div className="fseg" role="radiogroup" aria-label="Sort order">
          {SORTS.map((s) => {
            const on = filters.sort === s.value;
            return (
              <button
                key={s.value}
                type="button"
                role="radio"
                aria-checked={on}
                className={on ? "fseg-item on" : "fseg-item"}
                onClick={() => set("sort", s.value)}
              >
                {s.value === "newest" ? <Icon name="clock" size={14} /> : <Icon name="sparkles" size={14} />}
                {s.label}
              </button>
            );
          })}
        </div>
      </div>

      <div className="filter-row filter-controls">
        <label className="fsearch">
          <Icon name="search" size={15} />
          <input
            type="search"
            value={filters.q}
            maxLength={200}
            placeholder="Search title or company"
            aria-label="Search listings"
            onChange={(e) => set("q", e.target.value)}
          />
        </label>
        <FilterSelect
          label="Board"
          anyLabel={filters.origin ? `Any ${filters.origin} board` : "Any board"}
          value={filters.board}
          options={boardOptions}
          onChange={(v) => set("board", v)}
        />
        <FilterSelect
          label="Work mode"
          anyLabel="Any work mode"
          value={filters.work_mode}
          options={modeOptions}
          onChange={(v) => set("work_mode", pick(v, WORK_MODES))}
        />
        <FilterSelect
          label="Level"
          anyLabel="Any level"
          value={filters.seniority}
          options={levelOptions}
          onChange={(v) => set("seniority", pick(v, LEVELS))}
        />
        <FilterSelect
          label="Minimum fit"
          anyLabel="Any fit"
          value={filters.min_chance === null ? null : String(filters.min_chance)}
          options={chanceOptions}
          onChange={(v) => set("min_chance", v === null ? null : Number(v))}
        />
        {isFiltered(filters) && (
          <button type="button" className="btn btn-small btn-fill" onClick={onClear}>
            <Icon name="x" size={13} /> Clear
          </button>
        )}
      </div>
    </div>
  );
}

interface Option {
  value: string;
  label: string;
  count?: number;
}

function FilterSelect({
  label,
  anyLabel,
  value,
  options,
  onChange,
}: {
  label: string;
  anyLabel: string;
  value: string | null;
  options: Option[];
  onChange: (value: string | null) => void;
}) {
  return (
    <span className={value !== null ? "fselect on" : "fselect"}>
      <select aria-label={label} value={value ?? ""} onChange={(e) => onChange(e.target.value || null)}>
        <option value="">{anyLabel}</option>
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
            {o.count !== undefined ? ` (${o.count.toLocaleString()})` : ""}
          </option>
        ))}
      </select>
      <Icon name="chevronDown" size={14} />
    </span>
  );
}

// -- card ----------------------------------------------------------------------------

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
          {l.origin === "foreign" && (
            <span className="meta-item meta-foreign" title="Listed on a board outside Poland">
              <Icon name="globe" size={14} /> Foreign
            </span>
          )}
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
              <Icon name="layers" size={14} /> {l.board}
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
            {l.date_posted && (
              <span className="muted small" title={`Posted ${l.date_posted}`}>
                Posted {relativeDay(l.date_posted)}
              </span>
            )}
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
