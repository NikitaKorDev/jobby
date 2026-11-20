"""Read-only access to the DuckDB job database.

Jobby never writes to it and reads only current SCD2 rows (is_current), so one
listing is never processed twice. The Phase 0
columns (technologies_required, technologies_nice, seniority_levels) are used
when present and treated as NULL otherwise.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

import duckdb

from ..config import Config

REQUIRED_COLUMNS = (
    "job_id",
    "url",
    "title",
    "company",
    "description",
    "technologies",
    "is_current",
)

# Columns used when present; missing ones simply stay empty.
OPTIONAL_COLUMNS = (
    "job_board",
    "city",
    "seniority",
    "work_mode",
    "employment_types",
    "salary_month",
    "salary_hour",
    "currency",
    "salary_type",
    "date_posted",
    "effective_from",
    "surrogate_key",
)

DESCRIPTION_PREVIEW_CHARS = 160


class SourceError(RuntimeError):
    """Raised when the source database cannot be used by Jobby."""


@dataclass(frozen=True)
class Listing:
    job_id: str
    url: str | None
    title: str
    company: str
    description: str
    technologies: tuple[str, ...] = ()
    board: str | None = None
    city: str | None = None
    seniority: str | None = None
    work_mode: str | None = None
    employment_types: tuple[str, ...] = ()
    salary_month: float | None = None
    salary_hour: float | None = None
    currency: str | None = None
    salary_type: str | None = None
    date_posted: Any = None
    effective_from: Any = None
    # Phase 0 columns; None when the board or the
    # database does not provide them.
    technologies_required: tuple[str, ...] | None = None
    technologies_nice: tuple[str, ...] | None = None
    seniority_levels: tuple[str, ...] | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def description_chars(self) -> int:
        return len(self.description)

    @property
    def name(self) -> str:
        return f"{self.company} — {self.title}" if self.company else self.title


def connect(path: str | Path) -> duckdb.DuckDBPyConnection:
    db_path = Path(path)
    if not db_path.is_file():
        raise SourceError(f"source database not found: {db_path}")
    try:
        return duckdb.connect(str(db_path), read_only=True)
    except Exception as exc:  # duckdb raises its own error types
        raise SourceError(f"cannot open {db_path} read-only: {exc}") from exc


def missing_columns(columns: Iterable[str]) -> list[str]:
    present = set(columns)
    return [name for name in REQUIRED_COLUMNS if name not in present]


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    return [part.strip() for part in text.split(",") if part.strip()] if text else []


def _as_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_date_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _as_opt_tuple(value: Any) -> tuple[str, ...] | None:
    return None if value is None else tuple(_as_list(value))


def listing_from_row(row: dict[str, Any]) -> Listing:
    return Listing(
        job_id=str(row["job_id"]),
        url=_as_str(row.get("url")),
        title=_as_str(row.get("title")) or "(untitled)",
        company=_as_str(row.get("company")) or "",
        description=_as_str(row.get("description")) or "",
        technologies=tuple(_as_list(row.get("technologies"))),
        board=_as_str(row.get("job_board")),
        city=_as_str(row.get("city")),
        seniority=_as_str(row.get("seniority")),
        work_mode=_as_str(row.get("work_mode")),
        employment_types=tuple(_as_list(row.get("employment_types"))),
        salary_month=_as_float(row.get("salary_month")),
        salary_hour=_as_float(row.get("salary_hour")),
        currency=_as_str(row.get("currency")),
        salary_type=_as_str(row.get("salary_type")),
        date_posted=_as_date_str(row.get("date_posted")),
        effective_from=_as_date_str(row.get("effective_from")),
        technologies_required=_as_opt_tuple(row.get("technologies_required")),
        technologies_nice=_as_opt_tuple(row.get("technologies_nice")),
        seniority_levels=_as_opt_tuple(row.get("seniority_levels")),
        raw=row,
    )


class Source:
    """A read-only view over the current version of every listing."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.table = config.source.table
        self._conn: duckdb.DuckDBPyConnection | None = None
        self._columns: set[str] | None = None

    # -- lifecycle ---------------------------------------------------------
    @classmethod
    def open(cls, config: Config) -> "Source":
        source = cls(config)
        source._conn = connect(config.source.path)
        source.ensure_ready()
        return source

    def __enter__(self) -> "Source":
        self._conn = connect(self.config.source.path)
        self.ensure_ready()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    @property
    def conn(self) -> duckdb.DuckDBPyConnection:
        if self._conn is None:
            raise SourceError("source is not open; use it as a context manager")
        return self._conn

    # -- schema ------------------------------------------------------------
    def columns(self) -> set[str]:
        if self._columns is None:
            rows = self.conn.execute(
                """
                select column_name
                from information_schema.columns
                where table_name = ?
                """,
                [self.table],
            ).fetchall()
            self._columns = {str(row[0]) for row in rows}
            if not self._columns:
                raise SourceError(
                    f"table '{self.table}' not found in {self.config.source.path}"
                )
        return self._columns

    def ensure_ready(self) -> None:
        missing = missing_columns(self.columns())
        if missing:
            present = ", ".join(sorted(self.columns()))
            raise SourceError(
                "source database cannot be used by Jobby: missing column(s) "
                + ", ".join(missing)
                + f". Present columns: {present}. "
                "Jobby needs at least: " + ", ".join(REQUIRED_COLUMNS) + "."
            )

    # -- reads -------------------------------------------------------------
    def tech_index(self) -> list[tuple[str, list[str]]]:
        """(job_id, technologies) for every current listing, newest first."""
        order = "effective_from desc nulls last, job_id" if "effective_from" in self.columns() else "job_id"
        rows = self.conn.execute(
            f"select job_id, technologies from {self.table} where is_current order by {order}"
        ).fetchall()
        return [(str(job_id), _as_list(techs)) for job_id, techs in rows]

    def ids(self) -> set[str]:
        rows = self.conn.execute(
            f"select job_id from {self.table} where is_current"
        ).fetchall()
        return {str(row[0]) for row in rows}

    def get(self, job_id: str) -> Listing | None:
        rows = self.fetch([job_id])
        return rows.get(str(job_id))

    def fetch(self, job_ids: Sequence[str]) -> dict[str, Listing]:
        ids = [str(item) for item in job_ids]
        if not ids:
            return {}
        self.conn.execute("create or replace temp table _jobby_ids(job_id varchar)")
        self.conn.executemany("insert into _jobby_ids values (?)", [(item,) for item in ids])
        rows = self.conn.execute(
            f"""
            select t.* from {self.table} t
            join _jobby_ids i on i.job_id = t.job_id
            where t.is_current
            """
        ).fetchall()
        names = [desc[0] for desc in self.conn.description]
        result: dict[str, Listing] = {}
        for row in rows:
            record = dict(zip(names, row))
            listing = listing_from_row(record)
            result[listing.job_id] = listing
        return result

    def current(self) -> Iterator[Listing]:
        """Every current listing, newest first. Streams via fetchmany-like batches."""
        order = "effective_from desc nulls last, job_id" if "effective_from" in self.columns() else "job_id"
        cursor = self.conn.execute(
            f"select * from {self.table} where is_current order by {order}"
        )
        names = [desc[0] for desc in cursor.description]
        while True:
            batch = cursor.fetchmany(500)
            if not batch:
                break
            for row in batch:
                yield listing_from_row(dict(zip(names, row)))

    def counts(self) -> dict[str, int]:
        total = self.conn.execute(f"select count(*) from {self.table}").fetchone()[0]
        current = self.conn.execute(
            f"select count(*) from {self.table} where is_current"
        ).fetchone()[0]
        described = self.conn.execute(
            f"""
            select count(*) from {self.table}
            where is_current and description is not null and length(trim(description)) > 0
            """
        ).fetchone()[0]
        return {"rows": int(total), "current": int(current), "with_description": int(described)}
