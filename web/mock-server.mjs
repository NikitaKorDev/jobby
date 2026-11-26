#!/usr/bin/env node
// In-memory mock of Jobby's HTTP API. No dependencies.
//
//   node mock-server.mjs                 # http://127.0.0.1:8000
//   PORT=8123 node mock-server.mjs
//   MOCK_FAST=1 node mock-server.mjs     # resume generation takes ~0.5 s instead of ~9 s
//   MOCK_ERRORS=/api/stats,/api/queue node mock-server.mjs   # those GETs answer 500
//
// Scripted behaviours (by job_id):
//   jj-1004   apply -> "gone" (removed like a reject)
//   nfj-2003  apply -> "inconclusive" unless {"force": true}
//   pr-3002   first generation attempt fails, retry succeeds
//
// If ./dist exists it is served at "/", like the FastAPI backend does.

import { createServer } from "node:http";
import { readFile, stat } from "node:fs/promises";
import { extname, join, normalize, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const PORT = Number(process.env.PORT || 8000);
const HOST = process.env.HOST || "127.0.0.1";
const FAST = !!process.env.MOCK_FAST;
const QUEUED_MS = FAST ? 150 : 3000;
const GENERATING_MS = FAST ? 350 : 6000;
const BROKEN = new Set((process.env.MOCK_ERRORS || "").split(",").map((s) => s.trim()).filter(Boolean));
const DIST = join(dirname(fileURLToPath(import.meta.url)), "dist");

const now = () => new Date().toISOString().replace(/\.\d{3}Z$/, "+00:00");
const ago = (minutes) => new Date(Date.now() - minutes * 60_000).toISOString().replace(/\.\d{3}Z$/, "+00:00");

// -- sample data ----------------------------------------------------------------

/** status per job_id: processed | rejected | queued | generating | ready | failed | applied */
const state = new Map();
/** determinator results for listings still in the database */
const listings = new Map();
/** resume queue entries */
const resumes = new Map();
/** applications */
const applications = new Map();
const WORTH_IT_NO = 37;

const sample = [
  {
    job_id: "jj-1001",
    title: "Junior Python Developer",
    company: "Northwind Analytics",
    board: "justjoin",
    url: "https://justjoin.it/job-offer/northwind-analytics-junior-python-developer-krakow-python",
    city: "Kraków",
    work_mode: "hybrid",
    seniority: "junior",
    chance: 82,
    reasoning: "Required stack (Python, SQL, Git) fully matches the resume; junior level and hybrid in Kraków meet the criteria.",
    role_summary: "Build and maintain internal data pipelines and REST services in Python for the analytics team.",
    missing_required: [],
  },
  {
    job_id: "nfj-2001",
    title: "Python Developer (Django)",
    company: "Harbor Logistics",
    board: "nofluffjobs",
    url: "https://nofluffjobs.com/pl/job/python-developer-django-harbor-logistics-remote",
    city: null,
    work_mode: "remote",
    seniority: "junior, mid",
    chance: 74,
    reasoning: "Fully remote; Python and PostgreSQL match. Django is listed as required but appears in the resume only in a side project.",
    role_summary: "Extend a Django back office for shipment tracking and integrate carrier APIs.",
    missing_required: [],
  },
  {
    job_id: "jj-1004",
    title: "Data Engineer Intern",
    company: "Brightline Energy",
    board: "justjoin",
    url: "https://justjoin.it/job-offer/brightline-energy-data-engineer-intern-expired",
    city: "Wrocław",
    work_mode: "office",
    seniority: "intern",
    chance: 69,
    reasoning: "Internship with Python and SQL; office in Wrocław is within the accepted locations.",
    role_summary: "Help migrate batch ETL jobs from cron scripts to Airflow.",
    missing_required: [],
  },
  {
    job_id: "nfj-2003",
    title: "Backend Engineer, Python",
    company: "Quayside Health",
    board: "nofluffjobs",
    url: "https://nofluffjobs.com/pl/job/backend-engineer-python-quayside-health-warszawa",
    city: "Warszawa",
    work_mode: "hybrid",
    seniority: "mid",
    chance: 61,
    reasoning: "Mid-level role; Python, FastAPI and Docker match, but one required technology is missing.",
    role_summary: "Own FastAPI services behind a patient scheduling product; on-call rotation once a quarter.",
    missing_required: ["Kubernetes"],
  },
  {
    job_id: "pr-3002",
    title: "Młodszy Programista Python",
    company: "Vistula Software",
    board: "pracuj",
    url: "https://www.pracuj.pl/praca/mlodszy-programista-python-gdansk,oferta,3002",
    city: "Gdańsk",
    work_mode: "hybrid",
    seniority: "junior",
    chance: 58,
    reasoning: "Junior Python role with Polish as the working language; pandas and SQL match.",
    role_summary: "Automate reporting for finance clients using Python and pandas.",
    missing_required: [],
  },
  {
    job_id: "jj-1007",
    title: "Automation Engineer (Python/Selenium)",
    company: "Kestrel QA",
    board: "justjoin",
    url: "https://justjoin.it/job-offer/kestrel-qa-automation-engineer-python-remote",
    city: null,
    work_mode: "remote",
    seniority: "junior",
    chance: 47,
    reasoning: "Remote junior role; Python matches, but two required tools are not in the resume.",
    role_summary: "Write and maintain end-to-end UI tests for a SaaS invoicing platform.",
    missing_required: ["Selenium", "Jenkins"],
  },
  {
    job_id: "nfj-2008",
    title: "Junior Data Analyst",
    company: "Lumen Retail",
    board: "nofluffjobs",
    url: "https://nofluffjobs.com/pl/job/junior-data-analyst-lumen-retail-poznan",
    city: "Poznań",
    work_mode: "office",
    seniority: "junior",
    chance: 41,
    reasoning: "SQL and Python match; analyst role is adjacent to the target roles, lower priority.",
    role_summary: "Prepare weekly sales dashboards and ad-hoc SQL analyses for category managers.",
    missing_required: ["Power BI"],
  },
];

// Listings from boards outside Poland (the "Foreign" filter on the Review page).
sample.push(
  {
    job_id: "him-4001",
    title: "Junior Backend Engineer (Python)",
    company: "Corvid Labs",
    board: "himalayas",
    url: "https://himalayas.app/companies/corvid-labs/jobs/junior-backend-engineer-python",
    city: null,
    work_mode: "remote",
    seniority: "junior",
    chance: 78,
    reasoning: "Fully remote across the EU; Python, FastAPI and PostgreSQL all match the resume.",
    role_summary: "Ship API endpoints for a developer-tools product used by small engineering teams.",
    missing_required: [],
  },
  {
    job_id: "wf-5001",
    title: "Software Engineer, Data Platform",
    company: "Maple & Finch",
    board: "wellfound",
    url: "https://wellfound.com/jobs/5001-software-engineer-data-platform",
    city: "Berlin",
    work_mode: "remote",
    seniority: "junior, mid",
    chance: 63,
    reasoning: "Remote with a Berlin hub; Python and SQL match, Airflow is listed as nice to have.",
    role_summary: "Build ingestion jobs and data quality checks for a seed-stage analytics startup.",
    missing_required: ["Airflow"],
  },
  {
    job_id: "eur-6001",
    title: "Python Developer",
    company: "Nordlicht Software",
    board: "euremotejobs",
    url: "https://euremotejobs.com/job/python-developer-nordlicht-software",
    city: null,
    work_mode: null,
    seniority: "mid",
    chance: 52,
    reasoning: "EU-remote Python role; the work mode is not stated in the listing.",
    role_summary: "Maintain Django services for a logistics marketplace.",
    missing_required: [],
  },
);

const POLISH_BOARDS = new Set(["justjoin", "nofluff", "nofluffjobs", "bulldogjobs", "pracuj", "praca", "olx"]);
const originOf = (board) => (board && !POLISH_BOARDS.has(board.toLowerCase()) ? "foreign" : "polish");
const day = (daysAgo) => new Date(Date.now() - daysAgo * 86_400_000).toISOString().slice(0, 10);

sample.forEach((l, i) => {
  listings.set(l.job_id, { ...l, origin: originOf(l.board), date_posted: i % 4 === 3 ? null : day(i % 6), processed_at: ago(90 - i * 7) });
  state.set(l.job_id, "processed");
});

// Pre-existing queue and applications so every page has content.
const seededQueue = [
  { job_id: "jj-0901", company: "Fernhill Systems", title: "Python Developer", url: "https://justjoin.it/job-offer/fernhill-systems-python-developer", status: "ready", attempts: 1, error: null },
  { job_id: "nfj-1901", company: "Ostrava Labs", title: "Junior Backend Developer", url: "https://nofluffjobs.com/pl/job/junior-backend-developer-ostrava-labs", status: "failed", attempts: 1, error: "Ollama request timed out after 600 s" },
];
for (const q of seededQueue) {
  resumes.set(q.job_id, { ...q, file_name: q.status === "ready" ? fileName(q) : null, updated_at: ago(30) });
  state.set(q.job_id, q.status);
}
const seededApps = [
  { job_id: "jj-0801", company: "Tidewater Bank", title: "Junior Python Engineer", url: "https://justjoin.it/job-offer/tidewater-bank-junior-python-engineer", applied_at: ago(60 * 24 * 9), outcome: "no_response", outcome_at: ago(60 * 24 * 2) },
  { job_id: "pr-2801", company: "Granary Foods", title: "Programista Python", url: "https://www.pracuj.pl/praca/programista-python,oferta,2801", applied_at: ago(60 * 24 * 3), outcome: null, outcome_at: null },
];
for (const a of seededApps) {
  applications.set(a.job_id, { job_id: a.job_id, applied_at: a.applied_at, outcome: a.outcome, outcome_at: a.outcome_at });
  resumes.set(a.job_id, { job_id: a.job_id, company: a.company, title: a.title, url: a.url, status: "ready", attempts: 1, error: null, file_name: fileName(a), updated_at: a.applied_at });
  state.set(a.job_id, "applied");
}
state.set("jj-0701", "rejected");

function fileName({ company, title, job_id }) {
  const clean = (s) => String(s ?? "").replace(/[<>:"/\\|?*\x00-\x1f]/g, "").replace(/\s+/g, " ").trim();
  return `${clean(company)} - ${clean(title)} - ${clean(job_id)}.docx`;
}

// -- queue worker simulation ------------------------------------------------------

function setResumeStatus(jobId, status, extra = {}) {
  const r = resumes.get(jobId);
  if (!r) return;
  Object.assign(r, { status, updated_at: now() }, extra);
  state.set(jobId, status);
}

function startGeneration(jobId) {
  setResumeStatus(jobId, "queued", { error: null, file_name: null });
  setTimeout(() => {
    const r = resumes.get(jobId);
    if (!r || r.status !== "queued") return;
    setResumeStatus(jobId, "generating", { attempts: r.attempts + 1 });
    setTimeout(() => {
      const r2 = resumes.get(jobId);
      if (!r2 || r2.status !== "generating") return;
      if (jobId === "pr-3002" && r2.attempts === 1) {
        setResumeStatus(jobId, "failed", { error: "Model output dropped a required section (Experience); refusing to save." });
      } else {
        setResumeStatus(jobId, "ready", { file_name: fileName(r2) });
      }
    }, GENERATING_MS);
  }, QUEUED_MS);
}

// -- helpers ----------------------------------------------------------------------

function send(res, status, body) {
  const data = JSON.stringify(body);
  res.writeHead(status, { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(data) });
  res.end(data);
}

const fail = (res, status, detail) => send(res, status, { detail });

async function readJson(req) {
  const chunks = [];
  for await (const c of req) chunks.push(c);
  const raw = Buffer.concat(chunks).toString("utf8").trim();
  if (!raw) return {};
  return JSON.parse(raw);
}

function counts() {
  const out = {};
  for (const s of ["applied", "failed", "generating", "processed", "queued", "ready", "rejected"]) out[s] = 0;
  for (const s of state.values()) out[s] = (out[s] ?? 0) + 1;
  out.processed += WORTH_IT_NO; // worth_it = no listings stay "processed"
  out.worth_it_yes = [...listings.keys()].filter((id) => state.get(id) === "processed").length;
  out.worth_it_no = WORTH_IT_NO;
  out.applications = applications.size;
  return out;
}

function removeLikeReject(jobId) {
  listings.delete(jobId);
  state.set(jobId, "rejected");
}

// -- routes -----------------------------------------------------------------------

const routes = [
  ["GET", /^\/api\/stats$/, () => [200, {
    counts: counts(),
    last_run: { started_at: ago(130), finished_at: ago(95), processed: WORTH_IT_NO + sample.length, stopped_early: false },
  }]],

  ["GET", /^\/api\/listings$/, (_m, _b, url) => {
    const limit = Number(url.searchParams.get("limit") ?? 50);
    const offset = Number(url.searchParams.get("offset") ?? 0);
    if (!Number.isInteger(limit) || limit < 1 || limit > 500 || !Number.isInteger(offset) || offset < 0) {
      return [422, { detail: "limit must be 1..500 and offset >= 0" }];
    }
    const p = url.searchParams;
    const sort = p.get("sort") ?? "fit";
    if (!["fit", "newest"].includes(sort)) return [422, { detail: "sort: Input should be 'fit' or 'newest'" }];
    const boards = p.getAll("board").map((b) => b.toLowerCase());
    const q = (p.get("q") ?? "").trim().toLowerCase();
    const minChance = p.get("min_chance") === null ? null : Number(p.get("min_chance"));
    const levels = (l) => (l.seniority ?? "").split(",").map((s) => s.trim().toLowerCase()).filter(Boolean);
    const all = [...listings.values()]
      .filter((l) => state.get(l.job_id) === "processed")
      .filter((l) => !p.get("origin") || l.origin === p.get("origin"))
      .filter((l) => !boards.length || boards.includes((l.board ?? "").toLowerCase()))
      .filter((l) => !p.get("work_mode") || (l.work_mode ?? "unknown") === p.get("work_mode"))
      .filter((l) => !p.get("seniority") || (p.get("seniority") === "unknown" ? !levels(l).length : levels(l).includes(p.get("seniority"))))
      .filter((l) => !q || [l.title, l.company, l.role_summary].some((v) => (v ?? "").toLowerCase().includes(q)))
      .filter((l) => minChance === null || l.chance >= minChance)
      .sort(sort === "newest"
        ? (a, b) => (!a.date_posted) - (!b.date_posted) || (b.date_posted ?? "").localeCompare(a.date_posted ?? "") || b.chance - a.chance
        : (a, b) => b.chance - a.chance || a.processed_at.localeCompare(b.processed_at));
    return [200, { items: all.slice(offset, offset + limit), total: all.length }];
  }],

  ["GET", /^\/api\/listings\/facets$/, () => {
    const open = [...listings.values()].filter((l) => state.get(l.job_id) === "processed");
    const tally = (values) => values.reduce((acc, v) => ((acc[v] = (acc[v] ?? 0) + 1), acc), {});
    const boards = tally(open.map((l) => l.board));
    return [200, {
      total: open.length,
      origin: { foreign: 0, polish: 0, ...tally(open.map((l) => l.origin)) },
      boards: Object.entries(boards).sort((a, b) => b[1] - a[1]).map(([board, count]) => ({ board, origin: originOf(board), count })),
      work_modes: tally(open.map((l) => l.work_mode ?? "unknown")),
      seniority: tally(open.flatMap((l) => { const s = (l.seniority ?? "").split(",").map((x) => x.trim()).filter(Boolean); return s.length ? s : ["unknown"]; })),
    }];
  }],

  ["POST", /^\/api\/listings\/([^/]+)\/reject$/, ([id]) => {
    if (state.get(id) !== "processed" || !listings.has(id)) return [404, { detail: `listing ${id} is not awaiting review` }];
    removeLikeReject(id);
    return [200, { ok: true }];
  }],

  ["POST", /^\/api\/listings\/([^/]+)\/apply$/, ([id], body) => {
    const l = listings.get(id);
    if (!l || state.get(id) !== "processed") return [404, { detail: `listing ${id} is not awaiting review` }];
    if (id === "jj-1004") {
      removeLikeReject(id);
      return [200, { result: "gone", detail: "HTTP 404 from justjoin.it" }];
    }
    if (id === "nfj-2003" && !body.force) {
      return [200, { result: "inconclusive", detail: "Timed out after 5 s waiting for nofluffjobs.com" }];
    }
    resumes.set(id, { job_id: id, company: l.company, title: l.title, url: l.url, status: "queued", attempts: 0, error: null, file_name: null, updated_at: now() });
    listings.delete(id);
    startGeneration(id);
    return [200, { result: "queued", detail: body.force ? "Queued without a confirmed online check" : "Listing is online" }];
  }],

  ["GET", /^\/api\/queue$/, () => [200, {
    items: [...resumes.values()]
      .filter((r) => state.get(r.job_id) !== "applied")
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at))
      .map(({ job_id, status, company, title, url, file_name, error, attempts, updated_at }) => ({ job_id, status, company, title, url, file_name, error, attempts, updated_at })),
  }]],

  ["POST", /^\/api\/queue\/([^/]+)\/retry$/, ([id]) => {
    if (!resumes.has(id)) return [404, { detail: `no queue entry for ${id}` }];
    if (state.get(id) !== "failed") return [200, { ok: false }];
    startGeneration(id);
    return [200, { ok: true }];
  }],

  ["POST", /^\/api\/listings\/([^/]+)\/applied$/, ([id]) => {
    if (!resumes.has(id)) return [404, { detail: `no queue entry for ${id}` }];
    if (state.get(id) !== "ready") return [200, { ok: false }];
    applications.set(id, { job_id: id, applied_at: now(), outcome: null, outcome_at: null });
    state.set(id, "applied");
    return [200, { ok: true }];
  }],

  ["GET", /^\/api\/applications$/, () => [200, {
    items: [...applications.values()]
      .sort((a, b) => b.applied_at.localeCompare(a.applied_at))
      .map((a) => {
        const r = resumes.get(a.job_id) ?? {};
        return { job_id: a.job_id, company: r.company ?? null, title: r.title ?? null, url: r.url ?? null, file_name: r.file_name ?? null, applied_at: a.applied_at, outcome: a.outcome, outcome_at: a.outcome_at };
      }),
  }]],

  ["POST", /^\/api\/applications\/([^/]+)\/outcome$/, ([id], body) => {
    if (!["rejected", "accepted", "no_response"].includes(body.outcome)) {
      return [422, { detail: "outcome must be one of ['accepted', 'no_response', 'rejected']" }];
    }
    const a = applications.get(id);
    if (!a) return [200, { ok: false }];
    Object.assign(a, { outcome: body.outcome, outcome_at: now() });
    return [200, { ok: true }];
  }],
];

function resumeFile(res, id) {
  const r = resumes.get(id);
  if (!r || !r.file_name || !["ready", "applied"].includes(state.get(id))) {
    return fail(res, 404, `no resume file for ${id}`);
  }
  // Not a real DOCX: the mock only checks that the download link works.
  const body = Buffer.from(`Mock tailored resume for ${r.title} at ${r.company} (${id}).\n`);
  res.writeHead(200, {
    "Content-Type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "Content-Disposition": `attachment; filename*=UTF-8''${encodeURIComponent(r.file_name)}`,
    "Content-Length": body.length,
  });
  res.end(body);
}

const MIME = { ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".png": "image/png", ".json": "application/json" };

async function serveStatic(res, pathname) {
  const rel = normalize(decodeURIComponent(pathname)).replace(/^([/\\]|\.\.[/\\])+/, "");
  let file = join(DIST, rel || "index.html");
  if (!file.startsWith(DIST)) return fail(res, 404, "Not Found");
  try {
    if (!(await stat(file)).isFile()) file = join(DIST, "index.html");
  } catch {
    file = join(DIST, "index.html");
  }
  try {
    const data = await readFile(file);
    res.writeHead(200, { "Content-Type": MIME[extname(file)] ?? "application/octet-stream" });
    res.end(data);
  } catch {
    fail(res, 404, "Not Found (no dist/ build; use the Vite dev server)");
  }
}

const server = createServer(async (req, res) => {
  const url = new URL(req.url, `http://${req.headers.host || "localhost"}`);
  const path = url.pathname;
  const started = Date.now();
  res.on("finish", () => console.log(`${req.method} ${req.url} -> ${res.statusCode} (${Date.now() - started} ms)`));

  if (!path.startsWith("/api/")) {
    if (req.method !== "GET" && req.method !== "HEAD") return fail(res, 405, "Method Not Allowed");
    return serveStatic(res, path);
  }
  if (BROKEN.has(path)) return fail(res, 500, `Simulated failure for ${path}`);

  const fileMatch = path.match(/^\/api\/resumes\/([^/]+)\/file$/);
  if (fileMatch && req.method === "GET") return resumeFile(res, decodeURIComponent(fileMatch[1]));

  let body = {};
  if (req.method === "POST") {
    try {
      body = await readJson(req);
    } catch {
      return fail(res, 422, "Request body is not valid JSON");
    }
  }
  for (const [method, pattern, handler] of routes) {
    const m = path.match(pattern);
    if (!m) continue;
    if (req.method !== method) return fail(res, 405, "Method Not Allowed");
    const [status, payload] = handler(m.slice(1).map(decodeURIComponent), body ?? {}, url);
    return send(res, status, payload);
  }
  fail(res, 404, "Not Found");
});

server.listen(PORT, HOST, () => {
  console.log(`Jobby mock API on http://${HOST}:${PORT}${FAST ? " (fast mode)" : ""}`);
});
