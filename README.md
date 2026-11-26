# jobby

Local-first job triage. Jobby reads thousands of job listings, decides which
ones are worth your time, and prepares a tailored copy of your resume for the
ones you choose to apply to. The language model runs on your own machine
through [Ollama](https://ollama.com), so your resume is never sent to a cloud
model. The optional [Telegram bot](#telegram-bot) does send data through
Telegram; see [Privacy](#privacy).

Listings come from
[job-market-analysis](https://github.com/NikitaKorDev/job-market-analysis),
a set of scrapers for Polish job boards (justjoin.it, No Fluff Jobs,
Bulldogjob, OLX; the pracuj.pl scraper is currently disabled) and remote-first
boards abroad (Himalayas, Wellfound, EU Remote Jobs, WorkRemotely.eu, We Work
Remotely, RemoteOK, Remotive, Welcome to the Jungle). Jobby only reads that
data. It does no scraping of its own.

## Try it

The repository ships a demo: 12 real listings and three fictional candidates,
each with a resume, a skills list and their own criteria.

| Sample | Candidate | Typically matches |
|---|---|---|
| `it-support` | Junior IT support technician, 2 years | support and data-center roles, on site |
| `java-fullstack` | Senior Java / Angular developer, 7 years | Java and full-stack roles, remote or hybrid |
| `python-backend` | Senior Python backend developer, 8 years | the senior Python role |

With Docker, one command builds the app, starts Ollama, pulls the models and
evaluates the listings:

```bash
docker compose --profile ollama up --build
# open http://127.0.0.1:8000 once the log says "Uvicorn running"
```

If Ollama already runs on your machine, leave out `--profile ollama`. Pick
another candidate with `JOBBY_SAMPLE=it-support docker compose up`.

Without Docker, after [setup](#setup):

```bash
python main.py --sample java-fullstack
```

The first start evaluates the listings before the UI opens, which takes a few
minutes on a CPU. Results are kept, so later starts are immediate. A sample
writes only to `data/demo/<name>/` and never touches your own data. Without a
reachable Ollama, Jobby makes only the decisions its rules can make and stops
at the first listing that needs the model.

## Principles

- **Local by default.** Inference runs on Ollama and state lives in SQLite.
  Without the Telegram bot, the only requests that leave your machine while
  Jobby runs are short checks that a listing is still online.
- **The model extracts, the rules decide.** The model reads a listing and
  reports facts: work mode, required years, languages, seniority,
  technologies. Plain Python then applies your criteria, so every rejection
  names the rule behind it, and changing a rule never needs the model again.
- **Tailoring can't invent.** The model can reorder, rephrase and emphasize
  what your resume already says. A separate check rejects any edit that adds
  a technology, employer, number or date your resume doesn't contain.
- **Careful where mistakes are costly.** A listing is dropped only on strong
  evidence; when something is unclear, the listing stays in. Jobby never
  guesses that an offer has expired, because a false "expired" deletes it.
- **Your original resume is read-only.** Every tailored version is a new file.

## How it works

```mermaid
flowchart LR
    A[(Listings<br/>DuckDB)] --> B[Pre-search<br/>normalize, dedupe, rank]
    B --> C{Board lists required<br/>tech you lack?}
    C -- too many missing --> N[No]
    C -- otherwise --> D[Model extracts facts<br/>from the description]
    D --> E[Rules from<br/>criteria.yaml]
    E --> N
    E --> Y[Worth it]
    Y --> F[Web UI]
    F -- Apply --> G[Online check]
    G --> H[Tailor resume<br/>model + guard]
    H --> I[DOCX ready]
```

1. **Pre-search** (`jobby/search/`). Each current listing is normalized: tags
   split and aliased, seniority taken from the board field or title, work mode
   and years of experience read from the description. Listings are scored and
   ranked. The same job posted on several boards or for several cities is
   evaluated once. Listings from foreign boards (any board not in
   `search.polish_boards`) are evaluated first, then the most recent posting
   date first, with the score band ordering listings of the same day
   (`batch.foreign_first`, `batch.newest_first`).
2. **Rules before the model.** When a board lists required technologies and
   more of them are missing from your skills than `max_missing_required`
   allows, the listing is a "no" without a model call. For boards without
   such lists, a small trained model (`jobby/determinator/tech_model.py`,
   ~15 ms per listing) predicts them from the description first, when
   `determinator.tech_extractor` is `logreg` (see [Tech model](#tech-model)).
3. **Extraction** (`jobby/determinator/extract.py`). The model reads the
   description and returns structured JSON, checked against a schema. It
   reports facts and doesn't judge.
4. **Decision** (`jobby/determinator/decide.py`). Python applies
   `config/criteria.yaml`. The result is a yes or no, the reasons, and a fit
   score used for ranking (it isn't a probability).
5. **Review and apply.** In the web UI you go through the "worth it"
   listings. **Apply** first checks the offer is still online, then queues a
   tailored resume. justjoin.it, No Fluff Jobs, Bulldogjob and OLX have their
   own checks; other boards get a generic one that looks at the HTTP status,
   redirects and the posting's expiry date, so it can miss a closed offer.
6. **Tailoring** (`jobby/tailor/`). A background worker copies your DOCX, asks
   the model for a plan of edits, drops every edit the guard rejects, and
   applies the rest with the original formatting kept.

The batch can be stopped at any time with Ctrl+C. Everything evaluated so far
is saved, and the next run continues where it left off.

## Web UI

A small Vite + React app served by the FastAPI backend at
`http://127.0.0.1:8000`.

| Page | What it does |
|---|---|
| **Review** | Listings judged worth applying to, best fit or newest first. Filter by origin (Foreign / Polish), board, work mode, level, minimum fit and a text search; filters are kept between visits. Apply or reject each one. |
| **Tailored** | The resume queue. Download finished DOCX files, retry failures, mark a listing as applied. |
| **Applied** | Listings you applied to, with an outcome per listing (no response, rejected, accepted). |

See [`web/README.md`](web/README.md) for frontend development, including a
dependency-free mock API.

## Telegram bot

Jobby also has an [aiogram](https://aiogram.dev) bot, so you can triage
listings from your phone. It is a remote control for the first two web pages (Review and Tailored),
not a separate application: it calls the same local `/api` as the web UI, so
the SQLite store and the resume worker still live on your PC.

| Page | What it does |
|---|---|
| **Review** | One listing at a time, best fit first. **Generate resume** queues a tailored DOCX; **Decline** deletes it. The listing link is in every message. |
| **Resumes** | One queue item at a time. Download the finished DOCX, open the listing, then **Mark applied**. Failed entries can be retried. |

The bot is off until you give it a token. Once it is on, what it shows you
passes through Telegram's servers, including the tailored resumes you
download. Bot chats are not end-to-end encrypted.

There is intentionally no Applied page in the bot. The bot never shows
outcomes; **Mark applied** just moves the listing to the web UI's Applied page.

### Setup

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy its token.
2. Copy `.env.example` to `.env` and put the token there:

   ```bash
   cp .env.example .env
   $EDITOR .env          # set JOBBY_TELEGRAM_TOKEN
   python main.py
   ```

3. The allowlist starts empty, which means nobody can use the bot. Message the
   bot once (`/start`); it replies with your Telegram ID. Put that ID in
   `JOBBY_TELEGRAM_ALLOWED_IDS` in `.env` (comma-separated) or in
   `telegram.allowed_user_ids` in `config/jobby.yaml`, then restart.

`python main.py` and `python -m jobby` load `.env` automatically. It is
gitignored, and real environment variables override it.

The bot starts together with the API by default. To keep it off, use
`python main.py --no-bot`, `python -m jobby serve --no-bot`, or set
`JOBBY_TELEGRAM_ENABLED=0`. To run only the bot against an API that is already
running, use `python -m jobby bot`.

Only the listed Telegram user IDs are answered. Keep the token secret: anyone
who has it can impersonate the bot, though they still cannot get past the
allowlist.

## Requirements

- Python 3.14 (the version Jobby is developed and tested on)
- [Ollama](https://ollama.com), with the models named in `config/jobby.yaml`
  pulled (by default `qwen3.5:2b` for evaluation and `qwen3:4b` for tailoring)
- Node.js 22, only to build the web UI
- Your resume as a `.docx` file, or one of the sample candidates
- A listings database from job-market-analysis, or the bundled demo database

Docker with Compose covers all of the above for the demo.

Jobby runs on CPU-only hardware. Expect tens of seconds per evaluated listing
and a minute or two per tailored resume.

## Setup

```bash
git clone https://github.com/NikitaKorDev/jobby.git
cd jobby
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cd web && npm ci && npm run build && cd ..
```

Put your resume at `resume/resume.docx`, or set `resume.source_path` in
`config/jobby.yaml` to its location.

### Local settings (`.env`)

Secrets and machine-specific overrides belong in `.env`, not in git or in a
shell session:

```bash
cp .env.example .env
$EDITOR .env
```

The entry points (`python main.py` and `python -m jobby`) load it automatically.
Real environment variables take precedence, so a one-off
`JOBBY_TELEGRAM_TOKEN=... python main.py` still wins. `.env` is gitignored;
`.env.example` is the committed template.

### Listings source

By default Jobby reads the job-market-analysis database one level up:

```yaml
source:
  mode: duckdb                  # or "fixture" for the demo database
  path: ../job_listings.duckdb  # relative to this folder
  table: dim_job_listings
```

To try Jobby without the scrapers, set `mode: fixture`. That uses
`fixtures/sample.duckdb`, which holds 12 real listings from four boards.
`python fixtures/build_fixture.py` rebuilds it.

### Ollama

`ollama.url: auto` tries `OLLAMA_URL` (or `OLLAMA_HOST`), then `localhost`,
then the WSL default gateway. That last one finds Ollama running on the
Windows side of a WSL setup without extra configuration. Set an explicit URL
to skip the search.

## Usage

```bash
python main.py              # evaluate new listings, then open the web UI and bot
python main.py --ui-only    # open the web UI only
python main.py --no-bot     # open the web UI without the Telegram bot
python main.py --limit 50   # evaluate at most 50 listings, then open the UI
```

The `python -m jobby` command gives finer control:

| Command | Purpose |
|---|---|
| `run [--limit N] [--dry-run] [--redecide] [--model M] [--text-only] [--tech-extractor llm\|logreg]` | Rank and evaluate listings. `--dry-run` only reports what would be evaluated. `--redecide` re-applies the criteria to stored results without the model. For the last two options see [Tech model](#tech-model). |
| `serve [--no-bot]` | Start the web UI, API and Telegram bot. `--no-bot` leaves the bot off. |
| `bot` | Start only the Telegram bot. The API must already be running. |
| `search [--top N]` | Show the pre-search summary and the top-ranked listings. |
| `tags [--refresh]` | Show the technologies Jobby thinks you know. `--refresh` re-extracts them from the resume and overwrites your edits. |
| `label [--count N] [--seed S]` | Label real listings yes or no, for benchmarking. |
| `bench [--models A B ...]` | Compare models against your labels. |

Every command takes `--config PATH` to use a different `jobby.yaml`, and
`--sample NAME` to run as a sample candidate (for example
`python -m jobby --sample it-support search`).

Environment variables override the config, mainly for containers:
`JOBBY_SAMPLE`, `JOBBY_API_HOST`, `JOBBY_OPEN_BROWSER` (`0` or `1`), and
`OLLAMA_URL`, which accepts a comma-separated list of addresses to try in
order. The Telegram bot reads `JOBBY_TELEGRAM_TOKEN` (or
`TELEGRAM_BOT_TOKEN`), `JOBBY_TELEGRAM_ALLOWED_IDS` and
`JOBBY_TELEGRAM_ENABLED` (`0` or `1`). Put local values in `.env` instead of
exporting them each time; see [Local settings](#local-settings-env).

## Configuration

The main settings and rules are in `config/`. Some logic lives only in the
code, such as the fit score weights (`jobby/determinator/decide.py`) and the
online checks (`jobby/online.py`).

| File | Contents |
|---|---|
| `jobby.yaml` | Data source, models, context window, batch size, search thresholds, API host and port, Telegram bot settings, paths. |
| `criteria.yaml` | Your rules: allowed work modes, languages, seniority levels, maximum years of experience, how many required technologies may be missing. |
| `tag_aliases.yaml` | Maps technology name variants to one name (`js` → `javascript`), plus terms that never count as a skill match. |
| `resume_tags.yaml` | Technologies you know. Extracted from your resume on the first run, then edited by hand. Gitignored. |

Edit `criteria.yaml`, then run `python -m jobby run --redecide`: every stored
result is re-judged in seconds, without the model. When you add a technology
to `resume_tags.yaml`, the next run re-decides only the listings that were
rejected because it was missing.

## Choosing a model

Small models vary a lot on this task, so Jobby includes a way to measure them
on your own data:

```bash
python -m jobby label --count 30                  # label 30 real listings yes/no
python -m jobby bench --models qwen3.5:2b qwen3:4b
```

For each model, the benchmark reports agreement with your labels, the
listings it got wrong and why, and seconds per listing. It also checks that
the pre-search never excludes, merges away or buries a listing you labeled
"yes". Results go to `bench/<timestamp>/report.md` (gitignored, since they
contain verdicts about your resume).

## Tech model

Boards like bulldog and olx publish no technology lists, so the LLM used to
read them from the description (~20 s per listing). A small logistic
regression (a few MB) trained on justjoin and nofluff listings, whose boards do publish
required and nice-to-have lists, does the same job in ~15 ms. On held-out
companies it matched qwen3.5:2b (required-technology F1 0.466 vs 0.460).
Details: `experiments/tiny_extractor/README.md`.

```yaml
determinator:
  tech_extractor: logreg            # or llm
  tech_model: models/tech_extractor.json
```

Build the model file (gitignored: its vocabulary includes your resume
technologies) with the experiment scripts, then `export_model`. Without the
file Jobby logs a warning and uses the LLM. `python -m jobby run --text-only`
evaluates only listings without board lists; `--tech-extractor llm|logreg`
overrides the setting for one run.

## Privacy

Jobby keeps your personal data on your machine, with these exceptions:

- **Telegram bot** (only with a token set): listing cards with Jobby's
  assessment, the resume queue and every tailored DOCX you download go through
  Telegram. Use `--no-bot` or `JOBBY_TELEGRAM_ENABLED=0` to keep it off.
- **Remote Ollama:** if `ollama.url`, `OLLAMA_URL` or `OLLAMA_HOST` points to
  another machine, your resume and the listings are sent there.
- **Online check:** **Apply** requests the listing's page, so that site sees
  your IP address.

These paths hold personal data or secrets and are kept out of git:

| Path | Contents |
|---|---|
| `resume/` | Your source resume |
| `resumes/` | Generated tailored resumes |
| `data/` | Jobby's SQLite database: results, queue, applications |
| `bench/` | Benchmark reports |
| `config/resume_tags.yaml`, `config/labels.yaml` | Your skills and labels |
| `.env` | Telegram token and allowed user IDs |
| `models/` | Tech model; its vocabulary includes your resume technologies |
| `experiments/tiny_extractor/out/` | Experiment datasets and predictions |

## Project layout

```
jobby/
├── main.py              batch, then web UI
├── config/              all settings and rules
├── jobby/
│   ├── search/          normalization, deduplication, ranking
│   ├── determinator/    extraction, rules, batch runner, resume tags
│   ├── tailor/          DOCX editing, guard, background worker
│   ├── api/             FastAPI backend
│   ├── bot/             aiogram Telegram bot (a client of the API)
│   ├── data/            DuckDB reader, SQLite store
│   ├── online.py        "is this offer still up?" per board
│   ├── config.py        loads jobby.yaml, criteria and .env
│   ├── resume.py        reads the resume DOCX
│   ├── tags.py          technology names and aliases
│   ├── bench.py         labeling and model benchmark
│   └── ollama_client.py
├── web/                 Vite + React + TypeScript UI
├── experiments/         the tiny tech extractor study and model export
├── fixtures/            demo listings database and its builder
├── samples/             fictional candidates for the demo, and their builder
├── Dockerfile           two stages: build the UI, then the Python app
├── compose.yaml         demo stack, with optional Ollama
└── tests/
```

`.dockerignore` keeps these paths out of the Docker image too. It is a separate
list from `.gitignore`, so add any new private file to both.

## Development

```bash
pytest                  # backend tests, no Ollama needed
cd web && npm run mock  # full API with sample data, no Python needed
```

The tests replace the model with stubs and build their own resume and
listings, so they run offline in a few seconds. They also check that every
sample candidate runs through the whole pipeline, and that a sample's skills
list claims nothing its resume doesn't say.

The sample resumes are generated, so edit the profiles in
`samples/build_samples.py` and run `python samples/build_samples.py` instead
of editing the DOCX files by hand.
