"""Shared pieces of the tiny-extractor experiment.

Task: given a job description, which technologies does it REQUIRE and which
are only NICE to have? Today qwen3.5:2b answers that (~15 s per listing on the
CPU). The experiment checks whether a much smaller model trained on our own
data can answer it instead.

Framing: technology mentions are found deterministically (the same vocabulary
idea as jobby/search), and the model only labels each mention in its context:
required / nice / other. Labels come for free from justjoin and nofluff, whose
boards list required and nice-to-have technologies separately from the
free-text description (distant supervision).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

from jobby.search.normalize import _TOKEN_RE, build_vocabulary, canonical_techs, identity_key
from jobby.tags import Tags, load_tags

ROOT = Path(__file__).resolve().parents[2]  # jobby/
HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
DUCKDB = ROOT.parent / "job_listings.duckdb"
LABELS = ("required", "nice", "other")

# Words that are technologies on a tag list but ordinary words in prose.
# (Narrower than jobby's AMBIGUOUS_IN_TEXT: sql, git, linux, jira ... stay in,
# because the decision needs them.)
SKIP_IN_TEXT = {
    "go", "r", "c", "d", "it", "less", "make", "rest", "ai", "ml", "ux", "ui", "bi",
    "qa", "net", "data", "cloud", "security", "testing", "design", "analysis", "web",
    "backend", "frontend", "devops", "mobile", "english", "office", "word", "api",
    "rest api", "elm", "ada", "polski", "polish", "angielski", "it support", "support",
    "management", "team", "project", "code", "tools", "software", "system", "systems",
    "network", "database", "databases", "automation", "integration", "communication",
}


def tags() -> Tags:
    return load_tags(ROOT / "config" / "tag_aliases.yaml")


def lower_keep_length(text: str) -> str:
    """Lower-case without changing string length, so offsets map back."""
    return "".join(ch.lower() if len(ch.lower()) == 1 else ch for ch in text)


@dataclass(frozen=True)
class Finder:
    terms: dict[str, str]  # token-joined phrase -> canonical name
    max_words: int

    @classmethod
    def build(cls, tag_lists: Iterable[Iterable[str]], t: Tags, extra: Iterable[str] = ()) -> "Finder":
        vocab = build_vocabulary(tag_lists, t, min_listings=5, extra=list(extra))
        terms: dict[str, str] = {}
        for phrase, canon in vocab.terms.items():
            key = " ".join(_TOKEN_RE.findall(phrase))  # "pl/sql" -> "pl sql"
            if not key or key in SKIP_IN_TEXT or canon in SKIP_IN_TEXT:
                continue
            terms.setdefault(key, canon)
        return cls(terms=terms, max_words=max((len(k.split()) for k in terms), default=1))

    def without(self, drop: set[str]) -> "Finder":
        """A copy without these canonical names and without 1-2 letter fragments."""
        terms = {
            phrase: name for phrase, name in self.terms.items()
            if name not in drop and (len(phrase) > 2 or any(ch in phrase for ch in "#+"))
        }
        return Finder(terms=terms, max_words=max((len(k.split()) for k in terms), default=1))

    def mentions(self, text: str) -> list[tuple[str, int, int]]:
        """(canonical, start, end) for each technology mention, longest match first."""
        low = lower_keep_length(text)
        toks = [(m.group(0), m.start(), m.end()) for m in _TOKEN_RE.finditer(low)]
        out: list[tuple[str, int, int]] = []
        i = 0
        while i < len(toks):
            for size in range(min(self.max_words, len(toks) - i), 0, -1):
                phrase = " ".join(tok for tok, _, _ in toks[i : i + size])
                canon = self.terms.get(phrase)
                if canon:
                    out.append((canon, toks[i][1], toks[i + size - 1][2]))
                    i += size
                    break
            else:
                i += 1
        return out


# -- section cues -------------------------------------------------------------
# Headers / phrases that say what kind of section follows. Used as a feature
# for every model and as the whole of the rule baseline.
CUES = {
    "req": [
        "wymagania", "wymagamy", "oczekujemy", "oczekiwania", "kogo szukamy", "szukamy osoby",
        "twój profil", "twoje kwalifikacje", "kwalifikacje", "niezbędne", "musisz", "potrzebujesz",
        "requirements", "required", "must have", "must-have", "what we expect", "what you need",
        "who you are", "your profile", "qualifications", "we are looking for", "we're looking for",
        "you have", "you bring", "you should have", "key skills", "essential", "umiejętności",
        "posiadasz", "masz", "znasz", "znajomość", "doświadczenie w", "experience with",
        "experience in", "knowledge of", "proficiency",
    ],
    "nice": [
        "mile widziane", "mile widziana", "mile widziany", "mile widziani", "nice to have",
        "nice-to-have", "dodatkowym atutem", "dodatkowy atut", "atutem będzie", "będzie atutem",
        "będzie dodatkowym", "is a plus", "are a plus", "a plus", "will be a plus", "advantage",
        "advantageous", "bonus", "preferred", "plusem", "would be great", "optional", "nice if",
        "dodatkowo", "great if", "is an asset",
    ],
    "duty": [
        "obowiązki", "zakres obowiązków", "twoje zadania", "zadania", "czym będziesz się zajmować",
        "będziesz", "responsibilities", "your tasks", "what you'll do", "what you will do",
        "your role", "day to day", "you will", "you'll",
    ],
    "offer": [
        "oferujemy", "co oferujemy", "we offer", "what we offer", "benefits", "benefity",
        "dlaczego warto", "why join", "zapewniamy", "gwarantujemy",
    ],
    "about": [
        "o nas", "about us", "o firmie", "about the company", "about the role", "o projekcie",
        "about the project", "tech stack", "stack technologiczny", "our stack", "technologie",
        "technologies we use", "środowisko", "environment", "o roli",
    ],
}
_CUE_RE = re.compile(
    "|".join(
        rf"(?P<{kind}_{i}>(?<![a-ząćęłńóśźż]){re.escape(word)}(?![a-ząćęłńóśźż]))"
        for kind, words in CUES.items()
        for i, word in enumerate(sorted(words, key=len, reverse=True))
    )
)


def cue_spans(low: str) -> list[tuple[int, str, str]]:
    """(position, kind, phrase) for every cue in a lower-cased description."""
    out = []
    for m in _CUE_RE.finditer(low):
        kind = m.lastgroup.split("_")[0]
        out.append((m.start(), kind, m.group(0)))
    return out


_SENTENCE_END = re.compile(r"[.;!?\n]|\s-\s|•")


def mention_context(text: str, low: str, cues: list[tuple[int, str, str]], start: int, end: int) -> dict:
    """Everything the models may look at for one mention."""
    # Nearest "header-like" cue before the mention (ignoring the generic
    # requirement verbs, which also appear inside duty sentences).
    header_kinds = [(pos, kind, word) for pos, kind, word in cues if pos < start]
    nearest = header_kinds[-1] if header_kinds else None
    section = next(
        ((kind, word) for pos, kind, word in reversed(header_kinds)
         if word not in {"masz", "znasz", "znajomość", "posiadasz", "doświadczenie w", "experience with",
                         "experience in", "knowledge of", "proficiency", "you will", "you'll", "będziesz",
                         "dodatkowo", "required", "essential", "advantage", "bonus", "preferred", "a plus",
                         "optional", "environment", "środowisko", "zadania"}),
        None,
    )
    # The sentence the mention is in (for inline "X is a plus" / "X mile widziane").
    left_stop = max((m.end() for m in _SENTENCE_END.finditer(low, max(0, start - 300), start)), default=max(0, start - 300))
    right_m = _SENTENCE_END.search(low, end, end + 300)
    right_stop = right_m.start() if right_m else min(len(low), end + 300)
    sentence = low[left_stop:right_stop]
    inline_nice = any(kind == "nice" for pos, kind, _ in cues if left_stop <= pos < right_stop)
    return {
        "left": text[max(0, start - 300) : start],
        "mention": text[start:end],
        "right": text[end : end + 100],
        "sentence": sentence,
        "section_kind": section[0] if section else "none",
        "section_word": section[1] if section else "",
        "nearest_kind": nearest[1] if nearest else "none",
        "inline_nice": inline_nice,
        "rel_pos": round(start / max(1, len(text)), 3),
    }


# -- io -------------------------------------------------------------------------
def company_bucket(company: str | None) -> int:
    key = (identity_key(company, "x") or (company or "").lower()).split("|")[0]
    return int(hashlib.md5(key.encode("utf-8")).hexdigest(), 16) % 100


def split_for(company: str | None) -> str:
    bucket = company_bucket(company)
    return "train" if bucket < 80 else ("dev" if bucket < 90 else "test")


def write_jsonl(path: Path, rows: Iterable[dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return n


def read_jsonl(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def canon(raw: Iterable[str] | None, t: Tags) -> list[str]:
    return canonical_techs(list(raw or []), t)


def mention_rows(listing: dict) -> list[dict]:
    """Per-mention examples of one listing (label from the board lists)."""
    text = listing["description"]
    low = lower_keep_length(text)
    cues = cue_spans(low)
    req, nice = set(listing.get("required") or []), set(listing.get("nice") or [])
    rows = []
    for name, start, end in listing["mentions"]:
        ctx = mention_context(text, low, cues, start, end)
        label = "required" if name in req else ("nice" if name in nice else "other")
        rows.append({"job_id": listing["job_id"], "tech": name, "label": label, **ctx})
    return rows
