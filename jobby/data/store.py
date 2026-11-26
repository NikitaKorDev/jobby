"""Jobby's own SQLite state.

Three concerns, three tables:
  listing_state     - the lifecycle status, one row per listing Jobby has seen
  listing_results   - determinator output + display fields (deleted on Reject)
  resumes           - the tailoring queue and generated file paths
  applications      - listings that were actually applied to, and their outcome

Rejecting a listing deletes its result, resume row and application row and
keeps only listing_state(job_id, 'rejected'), the one record kept of a rejection.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

# -- statuses -----------------------------------------------------------------
PROCESSED = "processed"
REJECTED = "rejected"
QUEUED = "queued"
GENERATING = "generating"
READY = "ready"
FAILED = "failed"
APPLIED = "applied"

LISTING_STATUSES = {PROCESSED, REJECTED, QUEUED, GENERATING, READY, FAILED, APPLIED}

OUTCOMES = {"rejected", "accepted", "no_response"}

EVAL_OK = "ok"
EVAL_SKIPPED_TOO_LONG = "skipped_too_long"
EVAL_FAILED = "failed"
# Decided by the rules alone (the board's required technologies were enough to
# say no), so no extraction from the model is stored.
EVAL_RULES_ONLY = "rules_only"

SCHEMA = """
CREATE TABLE IF NOT EXISTS listing_state (
    job_id      TEXT PRIMARY KEY,
    status      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS listing_results (
    job_id           TEXT PRIMARY KEY REFERENCES listing_state(job_id) ON DELETE CASCADE,
    board            TEXT,
    title            TEXT,
    company          TEXT,
    url              TEXT,
    city             TEXT,
    work_mode        TEXT,
    seniority        TEXT,
    role_summary     TEXT,
    extraction       TEXT,
    search_score     REAL,
    date_posted      TEXT,
    description_chars INTEGER,
    eval_status      TEXT NOT NULL DEFAULT 'ok',
    worth_it         TEXT,
    chance           INTEGER,
    reasoning        TEXT,
    missing_required TEXT,
    known_tags       TEXT,
    model            TEXT,
    prompt_version   TEXT,
    tags_hash        TEXT,
    note             TEXT,
    processed_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resumes (
    job_id     TEXT PRIMARY KEY REFERENCES listing_state(job_id) ON DELETE CASCADE,
    status     TEXT NOT NULL,
    file_path  TEXT,
    error      TEXT,
    attempts   INTEGER NOT NULL DEFAULT 0,
    company    TEXT,
    title      TEXT,
    url        TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    job_id     TEXT PRIMARY KEY REFERENCES listing_state(job_id) ON DELETE CASCADE,
    applied_at TEXT NOT NULL,
    outcome    TEXT,
    outcome_at TEXT
);

CREATE TABLE IF NOT EXISTS search_index (
    job_id     TEXT PRIMARY KEY,
    board      TEXT,
    title      TEXT,
    company    TEXT,
    date       TEXT,
    score      REAL NOT NULL,
    band       TEXT NOT NULL,
    excluded   TEXT,
    dup_of     TEXT,
    signals    TEXT,
    features   TEXT,
    built_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_state_status ON listing_state(status);
CREATE INDEX IF NOT EXISTS idx_results_chance ON listing_results(worth_it, chance DESC);
CREATE INDEX IF NOT EXISTS idx_resumes_status ON resumes(status, created_at);
"""

# Columns added after the first release; added to existing databases on open.
_RESULT_COLUMNS_V2 = {
    "city": "TEXT",
    "work_mode": "TEXT",
    "seniority": "TEXT",
    "role_summary": "TEXT",
    "extraction": "TEXT",
    "search_score": "REAL",
    "date_posted": "TEXT",
}

# Display/extraction fields save_result() accepts as optional keyword arguments.
OPTIONAL_RESULT_FIELDS = tuple(_RESULT_COLUMNS_V2)

# Review-page filter values for a missing work mode / seniority.
UNKNOWN = "unknown"
LISTING_SORTS = ("fit", "newest")
_SORT_SQL = {
    "fit": "r.chance desc, r.processed_at asc, r.job_id",
    "newest": "r.date_posted is null, r.date_posted desc, r.chance desc, r.job_id",
}


@dataclass(frozen=True)
class ListingFilter:
    """Filters for the worth-it listings (the web UI's Review page).

    ``origin`` is 'foreign' or 'polish', decided by ``polish_boards`` exactly
    like config.SearchConfig.origin: a known board outside the list is foreign.
    ``work_mode`` / ``seniority`` take a value or 'unknown' (not stated).
    ``query`` matches title, company and role summary, case-insensitively.
    """

    origin: str | None = None
    polish_boards: tuple[str, ...] = ()
    boards: tuple[str, ...] = ()
    work_mode: str | None = None
    seniority: str | None = None
    query: str | None = None
    min_chance: int | None = None

    def sql(self) -> tuple[str, list[Any]]:
        """(" and ..." clauses, params) over listing_results aliased as r."""
        clauses: list[str] = []
        params: list[Any] = []
        if self.origin in ("foreign", "polish"):
            board = "lower(trim(coalesce(r.board, '')))"
            marks = ",".join("?" for _ in self.polish_boards)
            in_polish = f"{board} in ({marks})" if marks else "0"
            if self.origin == "foreign":
                clauses.append(f"{board} <> '' and not {in_polish}")
            else:
                clauses.append(f"({board} = '' or {in_polish})")
            params.extend(name.lower() for name in self.polish_boards)
        if self.boards:
            clauses.append(f"lower(r.board) in ({','.join('?' for _ in self.boards)})")
            params.extend(name.lower() for name in self.boards)
        if self.work_mode:
            if self.work_mode == UNKNOWN:
                clauses.append("coalesce(r.work_mode, '') = ''")
            else:
                clauses.append("lower(r.work_mode) = ?")
                params.append(self.work_mode.lower())
        if self.seniority:
            if self.seniority == UNKNOWN:
                clauses.append("coalesce(r.seniority, '') = ''")
            else:
                # Stored as one level or a list ("junior, mid").
                clauses.append("(',' || replace(lower(r.seniority), ' ', '') || ',') like ?")
                params.append(f"%,{self.seniority.lower()},%")
        if self.query and self.query.strip():
            needle = "%" + self.query.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            clauses.append(
                "(lower(coalesce(r.title, '')) like ? escape '\\' "
                "or lower(coalesce(r.company, '')) like ? escape '\\' "
                "or lower(coalesce(r.role_summary, '')) like ? escape '\\')"
            )
            params.extend([needle, needle, needle])
        if self.min_chance is not None:
            clauses.append("r.chance >= ?")
            params.append(int(self.min_chance))
        return "".join(f" and {clause}" for clause in clauses), params


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_list(value: Any) -> str:
    if value is None:
        return "[]"
    if isinstance(value, str):
        return json.dumps([value], ensure_ascii=False)
    return json.dumps([str(item) for item in value], ensure_ascii=False)


class Store:
    """Thread-safe wrapper around the Jobby SQLite database."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        with self._lock:
            self._conn.executescript(SCHEMA)
            present = {
                str(row["name"])
                for row in self._conn.execute("pragma table_info(listing_results)")
            }
            for name, kind in _RESULT_COLUMNS_V2.items():
                if name not in present:
                    self._conn.execute(f"alter table listing_results add column {name} {kind}")
            self._conn.commit()

    # -- plumbing ---------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _rows(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def _row(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    # -- generic state ----------------------------------------------------
    def state(self, job_id: str) -> str | None:
        row = self._row("select status from listing_state where job_id = ?", (job_id,))
        return str(row["status"]) if row else None

    def known_ids(self) -> set[str]:
        return {str(row["job_id"]) for row in self._rows("select job_id from listing_state")}

    def set_status(self, job_id: str, status: str) -> None:
        if status not in LISTING_STATUSES:
            raise ValueError(f"unknown status {status!r}")
        now = utcnow()
        with self._tx() as conn:
            conn.execute(
                """
                insert into listing_state(job_id, status, created_at, updated_at)
                values (?, ?, ?, ?)
                on conflict(job_id) do update set status = excluded.status,
                                                 updated_at = excluded.updated_at
                """,
                (job_id, status, now, now),
            )

    def states(self, statuses: Iterable[str]) -> set[str]:
        wanted = list(statuses)
        if not wanted:
            return set()
        marks = ",".join("?" for _ in wanted)
        return {
            str(row["job_id"])
            for row in self._rows(
                f"select job_id from listing_state where status in ({marks})", wanted
            )
        }

    def counts(self) -> dict[str, int]:
        counts = {status: 0 for status in sorted(LISTING_STATUSES)}
        for row in self._rows("select status, count(*) n from listing_state group by status"):
            counts[str(row["status"])] = int(row["n"])
        counts["worth_it_yes"] = int(
            self._row(
                "select count(*) n from listing_results r join listing_state s using(job_id) "
                "where r.worth_it = 'yes' and s.status = 'processed'"
            )["n"]
        )
        counts["worth_it_no"] = int(
            self._row("select count(*) n from listing_results where worth_it = 'no'")["n"]
        )
        counts["applications"] = int(self._row("select count(*) n from applications")["n"])
        return counts

    # -- determinator results ---------------------------------------------
    def save_result(
        self,
        *,
        job_id: str,
        board: str | None,
        title: str | None,
        company: str | None,
        url: str | None,
        description_chars: int,
        worth_it: str | None,
        chance: int | None,
        reasoning: str | None,
        missing_required: Sequence[str],
        known_tags: Sequence[str],
        model: str | None,
        prompt_version: str | None,
        tags_hash: str | None,
        eval_status: str = EVAL_OK,
        note: str | None = None,
        **extra: Any,
    ) -> bool:
        """Persist one listing's evaluation. Returns False if it was rejected meanwhile.

        ``extra`` may carry any of OPTIONAL_RESULT_FIELDS; ``extraction`` may be a
        dict and is stored as JSON.
        """
        unknown = set(extra) - set(OPTIONAL_RESULT_FIELDS)
        if unknown:
            raise TypeError(f"unknown result field(s): {sorted(unknown)}")
        if isinstance(extra.get("extraction"), (dict, list)):
            extra["extraction"] = json.dumps(extra["extraction"], ensure_ascii=False)
        optional = {name: extra.get(name) for name in OPTIONAL_RESULT_FIELDS}
        now = utcnow()
        with self._tx() as conn:
            state = conn.execute(
                "select status from listing_state where job_id = ?", (job_id,)
            ).fetchone()
            if state is None:
                conn.execute(
                    "insert into listing_state(job_id, status, created_at, updated_at) "
                    "values (?, ?, ?, ?)",
                    (job_id, PROCESSED, now, now),
                )
            elif state["status"] == REJECTED:
                return False
            conn.execute(
                """
                insert into listing_results(
                    job_id, board, title, company, url, description_chars, eval_status,
                    worth_it, chance, reasoning, missing_required, known_tags, model,
                    prompt_version, tags_hash, note, processed_at,
                    city, work_mode, seniority, role_summary, extraction, search_score,
                    date_posted
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          ?, ?, ?, ?, ?, ?, ?)
                on conflict(job_id) do update set
                    board = excluded.board, title = excluded.title,
                    company = excluded.company, url = excluded.url,
                    description_chars = excluded.description_chars,
                    eval_status = excluded.eval_status,
                    worth_it = excluded.worth_it, chance = excluded.chance,
                    reasoning = excluded.reasoning,
                    missing_required = excluded.missing_required,
                    known_tags = excluded.known_tags, model = excluded.model,
                    prompt_version = excluded.prompt_version,
                    tags_hash = excluded.tags_hash, note = excluded.note,
                    processed_at = excluded.processed_at,
                    city = excluded.city, work_mode = excluded.work_mode,
                    seniority = excluded.seniority, role_summary = excluded.role_summary,
                    extraction = excluded.extraction, search_score = excluded.search_score,
                    date_posted = excluded.date_posted
                """,
                (
                    job_id,
                    board,
                    title,
                    company,
                    url,
                    int(description_chars),
                    eval_status,
                    worth_it,
                    chance,
                    reasoning,
                    _json_list(missing_required),
                    _json_list(known_tags),
                    model,
                    prompt_version,
                    tags_hash,
                    note,
                    now,
                    *(optional[name] for name in OPTIONAL_RESULT_FIELDS),
                ),
            )
            return True

    def result(self, job_id: str) -> dict[str, Any] | None:
        row = self._row(
            "select r.*, s.status from listing_results r join listing_state s using(job_id) "
            "where r.job_id = ?",
            (job_id,),
        )
        return self._result_dict(row) if row else None

    def worth_it_listings(
        self,
        *,
        limit: int | None = None,
        offset: int = 0,
        filters: ListingFilter | None = None,
        sort: str = "fit",
    ) -> list[dict[str, Any]]:
        if sort not in _SORT_SQL:
            raise ValueError(f"sort must be one of {LISTING_SORTS}")
        where, extra = (filters or ListingFilter()).sql()
        sql = (
            "select r.*, s.status from listing_results r join listing_state s using(job_id) "
            f"where r.worth_it = 'yes' and s.status = ?{where} "
            f"order by {_SORT_SQL[sort]}"
        )
        params: list[Any] = [PROCESSED, *extra]
        if limit is not None:
            sql += " limit ? offset ?"
            params.extend([int(limit), int(offset)])
        return [self._result_dict(row) for row in self._rows(sql, params)]

    def count_worth_it(self, filters: ListingFilter | None = None) -> int:
        where, extra = (filters or ListingFilter()).sql()
        row = self._row(
            "select count(*) n from listing_results r join listing_state s using(job_id) "
            f"where r.worth_it = 'yes' and s.status = ?{where}",
            [PROCESSED, *extra],
        )
        return int(row["n"])

    def worth_it_facets(self, polish_boards: Sequence[str]) -> dict[str, Any]:
        """Counts per origin, board, work mode and seniority over all worth-it listings."""
        polish = {name.lower() for name in polish_boards}
        boards: Counter[str] = Counter()
        modes: Counter[str] = Counter()
        levels: Counter[str] = Counter()
        rows = self._rows(
            "select r.board, r.work_mode, r.seniority from listing_results r "
            "join listing_state s using(job_id) where r.worth_it = 'yes' and s.status = ?",
            (PROCESSED,),
        )
        for row in rows:
            boards[(row["board"] or "").strip().lower()] += 1
            modes[(row["work_mode"] or "").strip().lower() or UNKNOWN] += 1
            named = [part.strip().lower() for part in (row["seniority"] or "").split(",") if part.strip()]
            levels.update(named or [UNKNOWN])

        def origin(board: str) -> str:
            return "foreign" if board and board not in polish else "polish"

        origins = Counter({"foreign": 0, "polish": 0})
        for board, n in boards.items():
            origins[origin(board)] += n
        return {
            "total": len(rows),
            "origin": dict(origins),
            "boards": [
                {"board": board, "origin": origin(board), "count": n}
                for board, n in sorted(boards.items(), key=lambda kv: (-kv[1], kv[0]))
                if board
            ],
            "work_modes": dict(modes.most_common()),
            "seniority": dict(levels.most_common()),
        }

    def all_results(self) -> list[dict[str, Any]]:
        sql = (
            "select r.*, s.status from listing_results r join listing_state s using(job_id) "
            "order by r.processed_at desc"
        )
        return [self._result_dict(row) for row in self._rows(sql)]

    @staticmethod
    def _result_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        for key in ("missing_required", "known_tags"):
            try:
                data[key] = json.loads(data.get(key) or "[]")
            except json.JSONDecodeError:
                data[key] = []
        try:
            data["extraction"] = json.loads(data["extraction"]) if data.get("extraction") else None
        except json.JSONDecodeError:
            data["extraction"] = None
        return data

    def stale_missing(self, gained_tags: Iterable[str]) -> list[str]:
        """Rejected-by-model listings whose missing_required contains a newly learned tag."""
        gained = {str(tag).strip().lower() for tag in gained_tags if str(tag).strip()}
        if not gained:
            return []
        stale: list[str] = []
        for row in self._rows(
            "select job_id, missing_required from listing_results where worth_it = 'no'"
        ):
            try:
                missing = {
                    str(item).strip().lower()
                    for item in json.loads(row["missing_required"] or "[]")
                }
            except json.JSONDecodeError:
                continue
            if missing & gained:
                stale.append(str(row["job_id"]))
        return stale

    def clear_results(self, job_ids: Iterable[str]) -> int:
        ids = [(str(item),) for item in job_ids]
        if not ids:
            return 0
        now = utcnow()
        with self._tx() as conn:
            conn.executemany("delete from listing_results where job_id = ?", ids)
            conn.executemany(
                "update listing_state set status = ?, updated_at = ? where job_id = ? and status = ?",
                [(PROCESSED, now, item, PROCESSED) for (item,) in ids],
            )
        return len(ids)

    def reject(self, job_id: str) -> list[str]:
        """Delete stored data, keep the minimal key+status record. Returns removed resume paths."""
        files = [
            str(row["file_path"])
            for row in self._rows(
                "select file_path from resumes where job_id = ? and file_path is not null", (job_id,)
            )
        ]
        now = utcnow()
        with self._tx() as conn:
            conn.execute("delete from listing_results where job_id = ?", (job_id,))
            conn.execute("delete from resumes where job_id = ?", (job_id,))
            conn.execute("delete from applications where job_id = ?", (job_id,))
            conn.execute(
                """
                insert into listing_state(job_id, status, created_at, updated_at)
                values (?, ?, ?, ?)
                on conflict(job_id) do update set status = excluded.status,
                                                 updated_at = excluded.updated_at
                """,
                (job_id, REJECTED, now, now),
            )
        return files

    # -- resume queue ------------------------------------------------------
    def queue_resume(self, *, job_id: str, company: str | None, title: str | None, url: str | None) -> None:
        now = utcnow()
        with self._tx() as conn:
            conn.execute(
                """
                insert into resumes(job_id, status, attempts, company, title, url, created_at, updated_at)
                values (?, ?, 0, ?, ?, ?, ?, ?)
                on conflict(job_id) do update set
                    status = excluded.status, error = null,
                    company = excluded.company, title = excluded.title, url = excluded.url,
                    updated_at = excluded.updated_at
                """,
                (job_id, QUEUED, company, title, url, now, now),
            )
            conn.execute(
                "update listing_state set status = ?, updated_at = ? where job_id = ?",
                (QUEUED, now, job_id),
            )

    def claim_next_resume(self) -> dict[str, Any] | None:
        now = utcnow()
        with self._tx() as conn:
            row = conn.execute(
                "select * from resumes where status = ? order by created_at, job_id limit 1",
                (QUEUED,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "update resumes set status = ?, attempts = attempts + 1, updated_at = ? where job_id = ?",
                (GENERATING, now, row["job_id"]),
            )
            conn.execute(
                "update listing_state set status = ?, updated_at = ? where job_id = ?",
                (GENERATING, now, row["job_id"]),
            )
            claimed = dict(row)
            claimed["status"] = GENERATING
            claimed["attempts"] = int(row["attempts"]) + 1
            return claimed

    def finish_resume(self, job_id: str, file_path: str) -> bool:
        """Mark a generating resume ready. False if it was rejected or changed meanwhile."""
        now = utcnow()
        with self._tx() as conn:
            changed = conn.execute(
                "update resumes set status = ?, file_path = ?, error = null, updated_at = ? "
                "where job_id = ? and status = ?",
                (READY, file_path, now, job_id, GENERATING),
            ).rowcount
            if not changed:
                return False
            conn.execute(
                "update listing_state set status = ?, updated_at = ? where job_id = ? and status = ?",
                (READY, now, job_id, GENERATING),
            )
            return True

    def fail_resume(self, job_id: str, error: str) -> bool:
        """Mark a generating resume failed. False if it was rejected or changed meanwhile."""
        now = utcnow()
        with self._tx() as conn:
            changed = conn.execute(
                "update resumes set status = ?, error = ?, updated_at = ? where job_id = ? and status = ?",
                (FAILED, error[:2000], now, job_id, GENERATING),
            ).rowcount
            if not changed:
                return False
            conn.execute(
                "update listing_state set status = ?, updated_at = ? where job_id = ? and status = ?",
                (FAILED, now, job_id, GENERATING),
            )
            return True

    def retry_resume(self, job_id: str) -> bool:
        now = utcnow()
        with self._tx() as conn:
            row = conn.execute("select status from resumes where job_id = ?", (job_id,)).fetchone()
            if row is None or row["status"] != FAILED:
                return False
            conn.execute(
                "update resumes set status = ?, error = null, updated_at = ? where job_id = ?",
                (QUEUED, now, job_id),
            )
            conn.execute(
                "update listing_state set status = ?, updated_at = ? where job_id = ?",
                (QUEUED, now, job_id),
            )
            return True

    def recover_stuck_resumes(self) -> int:
        now = utcnow()
        with self._tx() as conn:
            rows = conn.execute(
                "select job_id from resumes where status = ?", (GENERATING,)
            ).fetchall()
            for row in rows:
                conn.execute(
                    "update resumes set status = ?, updated_at = ? where job_id = ?",
                    (QUEUED, now, row["job_id"]),
                )
                conn.execute(
                    "update listing_state set status = ?, updated_at = ? where job_id = ?",
                    (QUEUED, now, row["job_id"]),
                )
            return len(rows)

    def queue_rows(self) -> list[dict[str, Any]]:
        # Applied listings keep their resumes row (status 'ready') so the
        # Applications page can still offer the file; they leave the queue.
        rows = self._rows(
            """
            select r.*, s.status as state_status
            from resumes r join listing_state s using(job_id)
            where s.status <> ?
            order by
                case r.status when 'generating' then 0 when 'queued' then 1
                              when 'ready' then 2 when 'failed' then 3 else 4 end,
                r.updated_at desc
            """,
            (APPLIED,),
        )
        return [dict(row) for row in rows]

    def resume(self, job_id: str) -> dict[str, Any] | None:
        row = self._row("select * from resumes where job_id = ?", (job_id,))
        return dict(row) if row else None

    # -- applied + outcomes ------------------------------------------------
    def mark_applied(self, job_id: str) -> bool:
        now = utcnow()
        with self._tx() as conn:
            state = conn.execute(
                "select status from listing_state where job_id = ?", (job_id,)
            ).fetchone()
            if state is None or state["status"] not in {READY, APPLIED}:
                return False
            conn.execute(
                "insert into applications(job_id, applied_at) values (?, ?) "
                "on conflict(job_id) do nothing",
                (job_id, now),
            )
            conn.execute(
                "update listing_state set status = ?, updated_at = ? where job_id = ?",
                (APPLIED, now, job_id),
            )
            return True

    def applications(self) -> list[dict[str, Any]]:
        rows = self._rows(
            """
            select a.*, r.company, r.title, r.url, r.file_path,
                   l.status as state_status
            from applications a
            join listing_state l using(job_id)
            left join resumes r using(job_id)
            order by a.applied_at desc
            """
        )
        return [dict(row) for row in rows]

    def set_outcome(self, job_id: str, outcome: str) -> bool:
        if outcome not in OUTCOMES:
            raise ValueError(f"outcome must be one of {sorted(OUTCOMES)}")
        now = utcnow()
        with self._tx() as conn:
            row = conn.execute(
                "select job_id from applications where job_id = ?", (job_id,)
            ).fetchone()
            if row is None:
                return False
            conn.execute(
                "update applications set outcome = ?, outcome_at = ? where job_id = ?",
                (outcome, now, job_id),
            )
            return True

    def evaluated_ids(self) -> set[str]:
        """Listings the batch must skip: they have a result or a non-processed status."""
        rows = self._rows(
            "select job_id from listing_results "
            "union select job_id from listing_state where status <> ?",
            (PROCESSED,),
        )
        return {str(row["job_id"]) for row in rows}

    def results_with_status(self, status: str = PROCESSED) -> list[dict[str, Any]]:
        rows = self._rows(
            "select r.*, s.status from listing_results r join listing_state s using(job_id) "
            "where s.status = ?",
            (status,),
        )
        return [self._result_dict(row) for row in rows]

    # -- search index ------------------------------------------------------
    def replace_search_index(self, rows: Iterable[dict[str, Any]]) -> int:
        now = utcnow()
        values = [
            (
                str(row["job_id"]), row.get("board"), row.get("title"), row.get("company"),
                row.get("date"), float(row["score"]), str(row["band"]), row.get("excluded"),
                row.get("dup_of"), json.dumps(row.get("signals") or [], ensure_ascii=False),
                json.dumps(row.get("features") or {}, ensure_ascii=False, default=str), now,
            )
            for row in rows
        ]
        with self._tx() as conn:
            conn.execute("delete from search_index")
            conn.executemany(
                "insert into search_index(job_id, board, title, company, date, score, band, "
                "excluded, dup_of, signals, features, built_at) "
                "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )
        return len(values)

    def search_rows(self, job_ids: Iterable[str] | None = None) -> list[dict[str, Any]]:
        if job_ids is None:
            rows = self._rows("select * from search_index")
        else:
            ids = [str(item) for item in job_ids]
            rows = []
            for start in range(0, len(ids), 500):
                chunk = ids[start : start + 500]
                marks = ",".join("?" for _ in chunk)
                rows.extend(self._rows(f"select * from search_index where job_id in ({marks})", chunk))
        out = []
        for row in rows:
            data = dict(row)
            data["signals"] = json.loads(data.get("signals") or "[]")
            data["features"] = json.loads(data.get("features") or "{}")
            out.append(data)
        return out

    # -- run metadata ------------------------------------------------------
    def meta_get(self, key: str) -> str | None:
        row = self._row("select value from run_meta where key = ?", (key,))
        return str(row["value"]) if row else None

    def meta_set(self, key: str, value: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "insert into run_meta(key, value) values (?, ?) "
                "on conflict(key) do update set value = excluded.value",
                (key, value),
            )

    def meta_json(self, key: str, default: Any = None) -> Any:
        raw = self.meta_get(key)
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return default
