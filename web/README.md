# Jobby web UI

Vite + React + TypeScript frontend for Jobby. It talks to the FastAPI backend
through the HTTP API served by `jobby/api/app.py`. There is no
UI framework and no router library: plain CSS and hash routing (`#/processed`,
`#/tailored`, `#/applications`).

## Node.js

Use a Linux Node.js 22 LTS (not the Windows `npm` under `/mnt/c`). It is installed
per user, without sudo, in `~/.local/opt/node`:

```bash
VER=v22.23.5   # or the newest v22 in https://nodejs.org/dist/latest-v22.x/
cd "$(mktemp -d)"
curl -fsSLO https://nodejs.org/dist/$VER/node-$VER-linux-x64.tar.xz
curl -fsSLO https://nodejs.org/dist/$VER/SHASUMS256.txt
grep " node-$VER-linux-x64.tar.xz\$" SHASUMS256.txt | sha256sum -c -
mkdir -p ~/.local/opt/node
tar -xJf node-$VER-linux-x64.tar.xz -C ~/.local/opt/node --strip-components=1
```

Put it on `PATH` for the shell you work in (or add the line to `~/.bashrc`):

```bash
export PATH="$HOME/.local/opt/node/bin:$PATH"
node -v   # v22.x
```

## Install

```bash
cd web
npm ci          # exact versions from package-lock.json
```

## Develop

Start the backend (or the mock, below) on `127.0.0.1:8000`, then:

```bash
npm run dev     # http://127.0.0.1:5173, /api is proxied to http://127.0.0.1:8000
```

Point the proxy elsewhere with `JOBBY_API=http://127.0.0.1:8123 npm run dev`
(the same variable works for `npm run preview`).

```bash
npm run typecheck   # tsc --noEmit
```

## Build

```bash
npm run build       # type-checks, then writes web/dist/
npm run preview     # serves web/dist on http://127.0.0.1:4173 with the same /api proxy
```

Assets use relative paths, so FastAPI can serve `web/dist` at `/`. API calls go to
absolute `/api/...` paths.

## Mock API

`mock-server.mjs` implements the whole API with in-memory sample data (no
dependencies), so the UI can be used without the Python backend. State resets
when it restarts.

```bash
npm run mock                          # http://127.0.0.1:8000
PORT=8123 node mock-server.mjs        # another port (then JOBBY_API=http://127.0.0.1:8123 npm run dev)
MOCK_FAST=1 node mock-server.mjs      # resume "generation" takes ~0.5 s instead of ~9 s
MOCK_ERRORS=/api/queue node mock-server.mjs   # these paths answer 500 {"detail": ...}
```

If `web/dist` exists the mock also serves it at `/`, like the backend, so
`npm run build && npm run mock` and opening http://127.0.0.1:8000 tests the
production build.

Scripted cases in the sample data:

| job_id | behaviour |
|---|---|
| `jj-1004` (Data Engineer Intern) | Apply answers `gone`; the listing is removed |
| `nfj-2003` (Backend Engineer, Python) | Apply answers `inconclusive` until re-sent with `{"force": true}` |
| `pr-3002` (Młodszy Programista Python) | First generation fails, Retry succeeds |

The downloaded "DOCX" from the mock is a short text file, only for checking the link.

## Pages

The nav reads as a pipeline: **Review → Tailored → Applied** (routes stay
`#/processed`, `#/tailored`, `#/applications`).

- **Review** (`#/processed`): `worth_it = yes` listings, sorted by best fit
  score or newest posting, 50 at a time ("Show more"). Filters: origin (All /
  Foreign / Polish), text search, board, work mode, level and minimum fit; they
  are kept in `localStorage`. Counts come from `/api/listings/facets`. The fit score ring is tiered Strong (70+), Good
  (40–69) and Stretch (<40); it is a ranking aid, not a probability. Apply checks
  the listing is still online: queued (moves to Tailored), gone (removed) or
  inconclusive (a confirm sheet offers "Tailor anyway" and re-sends with
  `force`). Reject asks for confirmation in a sheet.
- **Tailored** (`#/tailored`): resume queue grouped into Ready to send, In
  progress and Needs attention. Refreshes every 3 s while anything is queued or
  generating. Ready rows offer the DOCX and **Mark as applied**, which removes the
  row (applied listings are excluded from `/api/queue`); failed rows show the
  error and **Retry**.
- **Applied** (`#/applications`): applied listings with an outcome control (no
  response, rejected, accepted). The outcome bar's legend also filters the list.

The header shows counts from `/api/stats`, refreshed on every page change and
after each action, and when the determinator last ran.

Fonts: Apple devices use the system SF font; elsewhere the bundled Inter
(`@fontsource-variable/inter`) is used, so the UI needs no network access.
