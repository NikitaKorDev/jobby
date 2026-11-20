// Typed client for Jobby's HTTP API (see jobby/api/app.py).

export type QueueStatus = "queued" | "generating" | "ready" | "failed";
export type Outcome = "rejected" | "accepted" | "no_response";
export type ApplyResult = "queued" | "gone" | "inconclusive";

export interface Listing {
  job_id: string;
  title: string | null;
  company: string | null;
  board: string | null;
  url: string | null;
  city: string | null;
  work_mode: string | null;
  seniority: string | null;
  chance: number | null;
  reasoning: string | null;
  role_summary: string | null;
  missing_required: string[] | null;
  processed_at: string | null;
}

export interface QueueItem {
  job_id: string;
  status: QueueStatus;
  company: string | null;
  title: string | null;
  url: string | null;
  file_name: string | null;
  error: string | null;
  attempts: number | null;
  updated_at: string | null;
}

export interface Application {
  job_id: string;
  company: string | null;
  title: string | null;
  url: string | null;
  file_name: string | null;
  applied_at: string | null;
  outcome: Outcome | null;
  outcome_at: string | null;
}

export interface Stats {
  counts: Record<string, number>;
  last_run: Record<string, unknown> | null;
}

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

function detailText(detail: unknown): string | null {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    // FastAPI validation errors: [{loc, msg, type}, ...]
    const msgs = detail
      .map((d) => (d && typeof d === "object" && "msg" in d ? String((d as { msg: unknown }).msg) : null))
      .filter((m): m is string => !!m);
    if (msgs.length) return msgs.join("; ");
  }
  if (detail != null) return JSON.stringify(detail);
  return null;
}

async function request<T>(method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      method,
      headers: body === undefined ? { Accept: "application/json" } : { Accept: "application/json", "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("Cannot reach the Jobby API. Is the backend running?", 0);
  }
  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }
  if (!res.ok) {
    const detail = data && typeof data === "object" ? detailText((data as { detail?: unknown }).detail) : null;
    throw new ApiError(detail ?? `Request failed: ${res.status} ${res.statusText}`.trim(), res.status);
  }
  if (data === null) {
    throw new ApiError(`Unexpected non-JSON response from ${path}`, res.status);
  }
  return data as T;
}

const id = (jobId: string) => encodeURIComponent(jobId);

export const api = {
  stats: () => request<Stats>("GET", "/api/stats"),
  listings: (limit: number, offset: number) =>
    request<{ items: Listing[]; total: number }>("GET", `/api/listings?limit=${limit}&offset=${offset}`),
  reject: (jobId: string) => request<{ ok: boolean }>("POST", `/api/listings/${id(jobId)}/reject`),
  apply: (jobId: string, force = false) =>
    request<{ result: ApplyResult; detail: string }>("POST", `/api/listings/${id(jobId)}/apply`, { force }),
  queue: () => request<{ items: QueueItem[] }>("GET", "/api/queue"),
  retry: (jobId: string) => request<{ ok: boolean }>("POST", `/api/queue/${id(jobId)}/retry`),
  markApplied: (jobId: string) => request<{ ok: boolean }>("POST", `/api/listings/${id(jobId)}/applied`),
  applications: () => request<{ items: Application[] }>("GET", "/api/applications"),
  setOutcome: (jobId: string, outcome: Outcome) =>
    request<{ ok: boolean }>("POST", `/api/applications/${id(jobId)}/outcome`, { outcome }),
};

export const resumeUrl = (jobId: string) => `/api/resumes/${id(jobId)}/file`;

export function errorMessage(err: unknown): string {
  if (err instanceof Error) return err.message;
  return String(err);
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

const RELATIVE_UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 31_536_000],
  ["month", 2_592_000],
  ["week", 604_800],
  ["day", 86_400],
  ["hour", 3_600],
  ["minute", 60],
];
const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });

/** "3 days ago", "yesterday", "just now". Pair with formatDate() in a title for the exact time. */
export function relativeTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const seconds = (d.getTime() - Date.now()) / 1000;
  for (const [unit, size] of RELATIVE_UNITS) {
    if (Math.abs(seconds) >= size) return rtf.format(Math.round(seconds / size), unit);
  }
  return "just now";
}

/** Only allow http(s) links from listing data to be rendered as hrefs. */
export function safeUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const u = new URL(url);
    return u.protocol === "http:" || u.protocol === "https:" ? u.href : null;
  } catch {
    return null;
  }
}
