"""Small trained model: required / nice-to-have technologies from description text.

Used for listings whose board gives no technology lists (bulldog, olx, part of
nofluff). It replaces the LLM's technology extraction there, so the rule
"too many required technologies missing" can say no without a model call,
just as it does with a board list.

How it works:
  1. a vocabulary finds every technology mention in the description;
  2. each (listing, technology) candidate gets features: how often and how
     early it is mentioned, whether it is in the title, the section headers
     around it ("Wymagania", "Mile widziane", ...), "X is a plus" phrasing,
     the words around it, and the technology itself;
  3. a logistic regression trained on justjoin / nofluff board lists scores
     each candidate as required / nice / other.

The model is a plain JSON file (weights, thresholds, vocabulary), scored in
pure Python: no ML dependency at runtime and no pickle. It is trained and
exported by experiments/tiny_extractor (export_model.py). On held-out
companies it matched qwen3.5:2b at reproducing board lists (required F1 0.466
vs 0.460) in ~15 ms instead of ~20 s per listing.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from ..search.normalize import _TOKEN_RE, build_vocabulary
from ..tags import Tags

FORMAT = "jobby-tech-model/1"
LABELS = ("required", "nice", "other")

# Words that are technologies on a tag list but ordinary words in prose.
SKIP_IN_TEXT = {
    "go", "r", "c", "d", "it", "less", "make", "rest", "ai", "ml", "ux", "ui", "bi",
    "qa", "net", "data", "cloud", "security", "testing", "design", "analysis", "web",
    "backend", "frontend", "devops", "mobile", "english", "office", "word", "api",
    "rest api", "elm", "ada", "polski", "polish", "angielski", "it support", "support",
    "management", "team", "project", "code", "tools", "software", "system", "systems",
    "network", "database", "databases", "automation", "integration", "communication",
}


def lower_keep_length(text: str) -> str:
    """Lower-case without changing string length, so offsets map back."""
    return "".join(ch.lower() if len(ch.lower()) == 1 else ch for ch in text)


@dataclass(frozen=True)
class Finder:
    """Technology mentions in free text, with character offsets."""

    terms: dict[str, str]  # token-joined phrase -> canonical name
    max_words: int

    @classmethod
    def build(cls, tag_lists: Iterable[Iterable[str]], tags: Tags, extra: Iterable[str] = ()) -> "Finder":
        vocab = build_vocabulary(tag_lists, tags, min_listings=5, extra=list(extra))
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
# Cue words that also occur inside ordinary sentences: not section headers.
_NOT_HEADERS = {
    "masz", "znasz", "znajomość", "posiadasz", "doświadczenie w", "experience with",
    "experience in", "knowledge of", "proficiency", "you will", "you'll", "będziesz",
    "dodatkowo", "required", "essential", "advantage", "bonus", "preferred", "a plus",
    "optional", "environment", "środowisko", "zadania",
}
_SENTENCE_END = re.compile(r"[.;!?\n]|\s-\s|•")
_WORD = re.compile(r"[a-ząćęłńóśźż][a-ząćęłńóśźż+#.\-]{1,}")


def cue_spans(low: str) -> list[tuple[int, str, str]]:
    """(position, kind, phrase) for every cue in a lower-cased description."""
    return [(m.start(), m.lastgroup.split("_")[0], m.group(0)) for m in _CUE_RE.finditer(low)]


def mention_context(text: str, low: str, cues: list[tuple[int, str, str]], start: int, end: int) -> dict:
    """Everything the model may look at for one mention."""
    before = [(pos, kind, word) for pos, kind, word in cues if pos < start]
    nearest = before[-1] if before else None
    section = next(((kind, word) for pos, kind, word in reversed(before) if word not in _NOT_HEADERS), None)
    left_stop = max(
        (m.end() for m in _SENTENCE_END.finditer(low, max(0, start - 300), start)), default=max(0, start - 300)
    )
    right_m = _SENTENCE_END.search(low, end, end + 300)
    right_stop = right_m.start() if right_m else min(len(low), end + 300)
    return {
        "left": text[max(0, start - 300) : start],
        "mention": text[start:end],
        "right": text[end : end + 100],
        "sentence": low[left_stop:right_stop],
        "section_kind": section[0] if section else "none",
        "section_word": section[1] if section else "",
        "nearest_kind": nearest[1] if nearest else "none",
        "inline_nice": any(kind == "nice" for pos, kind, _ in cues if left_stop <= pos < right_stop),
        "rel_pos": round(start / max(1, len(text)), 3),
    }


def candidates(listing: dict) -> list[dict]:
    """One row per technology the description mentions, in order of first mention.

    ``listing`` needs description, mentions and optionally title / job_id /
    required / nice (the last two only give training labels).
    """
    text = listing["description"]
    low = lower_keep_length(text)
    cues = cue_spans(low)
    title = (listing.get("title") or "").lower()
    by: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for name, start, end in listing["mentions"]:
        by[name].append((start, end))
    req, nice = set(listing.get("required") or []), set(listing.get("nice") or [])
    order = sorted(by, key=lambda name: by[name][0][0])
    out = []
    for rank, name in enumerate(order):
        spans = by[name]
        ctxs = [mention_context(text, low, cues, s, e) for s, e in spans]
        surfaces = {text[s:e].lower() for s, e in spans}
        out.append({
            "job_id": listing.get("job_id"),
            "tech": name,
            "label": "required" if name in req else ("nice" if name in nice else "other"),
            "title": listing.get("title") or "",
            "n": len(spans),
            "first_pos": spans[0][0] / max(1, len(text)),
            "rank_frac": rank / max(1, len(order)),
            "n_techs": len(order),
            "in_title": name in title or any(s in title for s in surfaces),
            "kinds": Counter(c["section_kind"] for c in ctxs),
            "first_kind": ctxs[0]["section_kind"],
            "section_words": sorted({c["section_word"] for c in ctxs if c["section_word"]}),
            "inline_nice": any(c["inline_nice"] for c in ctxs),
            "sentences": [c["sentence"] for c in ctxs[:4]],
            "contexts": [(c["left"][-160:], c["mention"], c["right"][:60]) for c in ctxs[:3]],
        })
    return out


def lr_features(c: dict) -> dict[str, float]:
    """Features of one candidate (no board identity: the target boards differ)."""
    f: dict[str, float] = {
        "log_n": math.log1p(c["n"]),
        "first_pos": c["first_pos"],
        "rank_frac": c["rank_frac"],
        "log_n_techs": math.log1p(c["n_techs"]),
        "in_title": float(c["in_title"]),
        "inline_nice": float(c["inline_nice"]),
        f"first_kind={c['first_kind']}": 1.0,
        f"tech={c['tech']}": 1.0,
    }
    total = sum(c["kinds"].values()) or 1
    for kind, count in c["kinds"].items():
        f[f"kind={kind}"] = count / total
    for word in c["section_words"]:
        f[f"sec={word}"] = 1.0
    words: set[str] = set()
    for sentence in c["sentences"]:
        words.update(_WORD.findall(sentence))
    for word in words:
        f[f"w={word}"] = 1.0
    return f


# -- the model ------------------------------------------------------------------
@dataclass(frozen=True)
class TechPrediction:
    required: list[str]
    nice: list[str]
    p_required: dict[str, float]


class TechModelError(RuntimeError):
    """The model file is missing or not a jobby tech model."""


@dataclass(frozen=True)
class TechModel:
    name: str
    finder: Finder
    weights: dict[str, list[float]]  # feature -> [required, nice, other]
    intercept: list[float]
    t_req: float
    t_nice: float

    @classmethod
    def load(cls, path: Path) -> "TechModel":
        if not path.is_file():
            raise TechModelError(f"tech model not found: {path}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("format") != FORMAT or list(raw.get("labels") or []) != list(LABELS):
            raise TechModelError(f"{path}: not a {FORMAT} file")
        return cls(
            name=str(raw.get("name") or path.stem),
            finder=Finder(terms=raw["finder"]["terms"], max_words=int(raw["finder"]["max_words"])),
            weights=raw["weights"],
            intercept=[float(v) for v in raw["intercept"]],
            t_req=float(raw["t_req"]),
            t_nice=float(raw["t_nice"]),
        )

    def proba(self, features: dict[str, float]) -> list[float]:
        scores = list(self.intercept)
        for name, value in features.items():
            w = self.weights.get(name)
            if w is not None:
                for k in range(3):
                    scores[k] += w[k] * value
        top = max(scores)
        exps = [math.exp(s - top) for s in scores]
        total = sum(exps)
        return [e / total for e in exps]

    def predict(self, title: str, description: str) -> TechPrediction:
        cands = candidates({"title": title, "description": description, "mentions": self.finder.mentions(description)})
        required: list[str] = []
        nice: list[str] = []
        p_required: dict[str, float] = {}
        for c in cands:
            p = self.proba(lr_features(c))
            p_required[c["tech"]] = round(p[0], 3)
            if p[0] >= self.t_req:
                required.append(c["tech"])
            elif p[1] >= self.t_nice:
                nice.append(c["tech"])
        return TechPrediction(required=required, nice=nice, p_required=p_required)
