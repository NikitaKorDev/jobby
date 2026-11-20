"""Normalize inconsistent listing data into comparable features.

The boards disagree on almost everything: tags come as compound strings
("Python / Bash / Go", "Python preferred)"), seniority casing varies, work mode
is often missing and some listings have no tags at all. Everything here is
pure and deterministic so it can be unit-tested and re-run over all listings
in seconds.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Iterable

from ..config import SENIORITY_LEVELS
from ..tags import Tags

LEVEL_RANK = {level: rank for rank, level in enumerate(SENIORITY_LEVELS)}

# Terms that legitimately contain a separator and must not be split.
_PROTECTED = {
    "ci/cd", "pl/sql", "tcp/ip", "t-sql", "ui/ux", "a/b testing", "i/o", "html/css",
    "c/c++", "objective-c", "node.js", "vue.js", "next.js", "react.js", "express.js",
    "nest.js", "asp.net", "ado.net", ".net", "scikit-learn", "power bi",
}
_SPLIT_RE = re.compile(r"\s*(?:,|;|\||/|\(|\)|\s\+\s|&|\band\b|\boraz\b|\bor\b|\blub\b)\s*")
_NOISE_WORDS_RE = re.compile(
    r"\b(preferred|preferably|mile widziane|nice to have|basic|basics|knowledge|"
    r"znajomość|experience|doświadczenie|advanced|good|very good|strong|"
    r"podstawowa|dobra|bardzo dobra|min\.?|minimum|e\.g\.|np\.|etc\.?)\b",
    re.IGNORECASE,
)
# Spoken languages and soft skills: never technologies, never "missing".
NON_TECH = {
    "english", "polish", "german", "french", "spanish", "italian", "dutch", "czech",
    "ukrainian", "russian", "swedish", "norwegian", "danish", "finnish", "portuguese",
    "angielski", "polski", "niemiecki", "francuski", "hiszpański", "włoski",
    "communication", "communication skills", "teamwork", "team player", "problem solving",
    "analytical thinking", "english b2", "english c1", "english b1", "english c2",
}
_LANGUAGE_RE = re.compile(
    r"^(english|polish|german|french|spanish|italian|dutch|czech|ukrainian|russian|"
    r"angielski|polski|niemiecki|francuski|hiszpański)\b"
)
# Too ambiguous to find in free text (common words in English or Polish).
AMBIGUOUS_IN_TEXT = {
    "go", "r", "c", "d", "rest", "ai", "it", "less", "make", "swift", "rust", "dart",
    "elm", "ada", "ml", "ux", "ui", "bi", "qa", "net", "spring", "express", "flask",
    "scala", "ruby", "pandas", "rest api", "api", "sas", "ssis", "data", "cloud",
    "security", "testing", "linux", "unix", "windows", "office", "excel", "word",
    "sql", "erp", "crm", "seo", "git", "jira", "agile", "scrum", "design", "analysis",
    "ios", "android", "web", "backend", "frontend", "devops", "mobile", "english",
}

_TOKEN_RE = re.compile(r"\.?[a-z0-9ąćęłńóśźż][a-z0-9ąćęłńóśźż+#.\-]*[a-z0-9ąćęłńóśźż+#]|[a-z0-9]")


def fold(text: str) -> str:
    """Lowercase and collapse whitespace (keeps Polish letters)."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(text or "")).lower()).strip()


def split_tag(raw: str) -> list[str]:
    """Split one board tag into atomic technology names."""
    text = fold(raw).strip(" .,:;-()[]")
    if not text:
        return []
    if text in _PROTECTED:
        return [text]
    shielded = text
    for index, term in enumerate(sorted(_PROTECTED, key=len, reverse=True)):
        shielded = shielded.replace(term, f"\x00{index}\x00")
    terms = sorted(_PROTECTED, key=len, reverse=True)
    parts: list[str] = []
    for part in _SPLIT_RE.split(shielded):
        part = re.sub(r"\x00(\d+)\x00", lambda m: terms[int(m.group(1))], part or "")
        part = _NOISE_WORDS_RE.sub(" ", part)
        part = re.sub(r"\s+", " ", part).strip(" .,:;-()[]")
        if part and len(part) <= 40:
            parts.append(part)
    return parts


def is_non_tech(name: str) -> bool:
    key = fold(name)
    return key in NON_TECH or bool(_LANGUAGE_RE.match(key))


def canonical_techs(raw_tags: Iterable[str] | None, tags: Tags) -> list[str]:
    """Board tags → de-duplicated canonical technology names, order kept."""
    out: dict[str, None] = {}
    for raw in raw_tags or ():
        whole = tags.canonical(raw)
        candidates = [whole] if whole and whole in tags.aliases.values() else split_tag(raw)
        for name in candidates:
            if not name or is_non_tech(name):
                continue
            canon = tags.canonical(name)
            if canon:
                out[canon] = None
    return list(out)


@dataclass(frozen=True)
class Vocabulary:
    """Technology names worth looking for in titles and descriptions."""

    terms: dict[str, str]  # phrase as it appears in text -> canonical name
    max_words: int

    def find(self, text: str, *, allow_ambiguous: bool = False) -> list[str]:
        tokens = _TOKEN_RE.findall(fold(text))
        found: dict[str, None] = {}
        for size in range(self.max_words, 0, -1):
            for start in range(len(tokens) - size + 1):
                phrase = " ".join(tokens[start : start + size])
                canon = self.terms.get(phrase)
                if canon is None:
                    continue
                if not allow_ambiguous and (phrase in AMBIGUOUS_IN_TEXT or canon in AMBIGUOUS_IN_TEXT):
                    continue
                found[canon] = None
        return list(found)


def build_vocabulary(
    tag_lists: Iterable[Iterable[str]], tags: Tags, *, min_listings: int, extra: Iterable[str] = ()
) -> Vocabulary:
    """Vocabulary = canonical tags seen in >= min_listings listings + aliases + extra."""
    counts: Counter[str] = Counter()
    for raw_tags in tag_lists:
        counts.update(set(canonical_techs(raw_tags, tags)))
    terms: dict[str, str] = {}
    for name, count in counts.items():
        if count >= min_listings and not is_non_tech(name):
            terms[name] = name
    for alias, canon in tags.aliases.items():
        if canon not in tags.ignore and not is_non_tech(canon):
            terms.setdefault(alias, canon)
            terms.setdefault(canon, canon)
    for name in extra:
        canon = tags.canonical(name)
        if canon:
            terms.setdefault(fold(name), canon)
            terms.setdefault(canon, canon)
    terms = {k: v for k, v in terms.items() if k and v and k not in tags.ignore and v not in tags.ignore}
    max_words = max((len(k.split()) for k in terms), default=1)
    return Vocabulary(terms=terms, max_words=min(max_words, 4))


# -- seniority ----------------------------------------------------------------
_LEVEL_WORDS = [
    ("intern", r"intern(ship)?|trainee|sta[zż](ysta|ystka|u)?|praktyk(ant|antka|i)?|apprentice|graduate|absolwent"),
    ("junior", r"junior|jr\.?|m[łl]odszy|m[łl]odsza|entry[- ]level"),
    ("mid", r"mid(-level)?|regular|medior|intermediate"),
    ("senior", r"senior|sr\.?|starszy|starsza|experienced"),
    ("lead", r"lead|leader|principal|staff|head of|architect|architekt|tech lead|team lead|lider"),
    ("expert", r"expert|ekspert"),
    ("manager", r"manager|kierownik|director|dyrektor|cto|vp"),
]
_LEVEL_RES = [(level, re.compile(rf"(?<![a-ząćęłńóśźż])(?:{pattern})(?![a-ząćęłńóśźż])")) for level, pattern in _LEVEL_WORDS]


def levels_in(text: str | None) -> list[str]:
    """Seniority levels named in a free-text field or title, in canonical order."""
    folded = fold(text or "")
    if not folded:
        return []
    found = {level for level, regex in _LEVEL_RES if regex.search(folded)}
    return [level for level in SENIORITY_LEVELS if level in found]


_YEARS_RE = re.compile(
    r"(?:(?:min(?:imum)?\.?|at least|co najmniej|minimum)\s*)?"
    r"(\d{1,2})\s*(?:\+|-\s*\d{1,2}|–\s*\d{1,2})?\s*\+?\s*"
    r"(?:years?|yrs?|lat[a]?|roku|rok)\b"
    r"(?:\s+(?:of\s+)?(?:\w+\s+){0,4}?(?:experience|doświadczeni|commercial|professional|komercyjn|pracy))",
    re.IGNORECASE,
)


def min_years(description: str | None) -> int | None:
    """Smallest 'N years of experience' stated in a description (None if none)."""
    values = []
    for match in _YEARS_RE.finditer(description or ""):
        value = int(match.group(1))
        if 0 < value <= 20:
            values.append(value)
    return min(values) if values else None


# -- work mode ------------------------------------------------------------------
# Phrases that state the job is fully remote (strict: used to overrule a board field).
_FULL_REMOTE_RE = re.compile(
    r"(100\s*%\s*(remote|zdaln)|fully[- ]remote|full[- ]remote|remote[- ]first|remote[- ]only|"
    r"w pe[łl]ni zdaln|ca[łl]kowicie zdaln|wy[łl][aą]cznie zdaln|tylko zdaln|"
    r"praca w 100\s*% zdalna)"
)
# Looser remote wording, only used when the board gives no work mode at all.
_REMOTE_RE = re.compile(r"(praca zdalna|zdalnie|remote work|work remotely|\bremote\b)")
_HYBRID_RE = re.compile(r"(hybryd|hybrid|\d\s*(dni|days?)\s*(w|in|z|from)\s*(biur|the office|office))")
_OFFICE_RE = re.compile(r"(stacjonarn|on[- ]?site|w biurze|in[- ]office|office[- ]based|from our office)")


def work_mode_from_text(text: str | None) -> str | None:
    """Best-effort work mode from free text: remote / hybrid / office / None."""
    folded = fold(text or "")
    if not folded:
        return None
    remote = bool(_FULL_REMOTE_RE.search(folded) or _REMOTE_RE.search(folded))
    hybrid = bool(_HYBRID_RE.search(folded))
    office = bool(_OFFICE_RE.search(folded))
    if remote and not hybrid and not office:
        return "remote"
    if hybrid and not remote:
        return "hybrid"
    if office and not remote and not hybrid:
        return "office"
    return None


def mentions_full_remote(text: str | None) -> bool:
    return bool(_FULL_REMOTE_RE.search(fold(text or "")))


# -- identity -----------------------------------------------------------------------
_COMPANY_NOISE_RE = re.compile(
    r"\b(sp\.?\s*z\s*o\.?\s*o\.?|sp\.?\s*k\.?|s\.?\s*a\.?|spółka|z ograniczoną odpowiedzialnością|"
    r"gmbh|ltd\.?|llc|inc\.?|s\.?r\.?o\.?|poland|polska|group)\b"
)
_TITLE_NOISE_RE = re.compile(r"\((?:k|m|f|d|n|x|w)(?:\s*/\s*(?:k|m|f|d|n|x|w))+\)|\b(?:k|m)/(?:k|m)(?:/\w)?\b")


def identity_key(company: str | None, title: str | None) -> str | None:
    """Key for spotting the same job posted on several boards."""
    comp = _COMPANY_NOISE_RE.sub(" ", fold(company or ""))
    comp = re.sub(r"[^a-z0-9ąćęłńóśźż]+", " ", comp).strip()
    ttl = _TITLE_NOISE_RE.sub(" ", fold(title or ""))
    ttl = re.sub(r"[^a-z0-9ąćęłńóśźż+#]+", " ", ttl).strip()
    if not comp or not ttl:
        return None
    return f"{comp}|{ttl}"


_WORD_RE = re.compile(r"[a-ząćęłńóśźż0-9+#]{4,}")


def word_set(text: str | None, limit: int = 4000) -> frozenset[str]:
    """Distinct longer words of a description (for near-duplicate checks)."""
    return frozenset(_WORD_RE.findall(fold((text or "")[:limit])))


def similar(a: frozenset[str], b: frozenset[str], threshold: float = 0.5) -> bool:
    if not a or not b:
        return False
    return len(a & b) / len(a | b) >= threshold
