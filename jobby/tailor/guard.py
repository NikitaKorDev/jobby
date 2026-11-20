"""Deterministic guard for tailoring edits.

A rewrite may rephrase, emphasize and mirror the job's wording, but it must not
introduce a technology, skill, employer, certification, number or date that the
source resume does not contain. The model is told so, but the guard enforces
it without trusting the model:

* Every term of the new text is checked against the source resume text
  (case-insensitive, whole-term match). Checked terms are:
    - capitalized words (``Kubernetes``, ``AWS``, ``Agile``),
    - terms with digits or symbols (``C#``, ``.NET``, ``K8s``, ``Node.js``),
    - terms from the known tag vocabulary (config/tag_aliases.yaml keys and
      values, plus the listing's own technologies), including multi-word ones.
  A term also passes when an alias of the same canonical tag is in the resume
  (``JS`` when the resume says ``JavaScript``).
  Ordinary sentence-initial words (``Designed``, ``Built``) are exempt unless
  they are tag vocabulary.
* The multiset of numbers in the paragraph must not change (dates, years,
  percentages, counts).
* The length must stay within a light-edit range.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable

from ..tags import Tags

_TOKEN_RE = re.compile(r"\.?[^\W_][\w.+#'’-]*")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_TRAILING = ".,;:!?'’-"

# Abbreviations that look like symbol terms but are plain English.
_PLAIN_ABBREVIATIONS = {"e.g", "i.e", "etc", "vs", "a.k.a", "incl"}

# Vocabulary entries that are also ordinary English words: their lower-case use
# is treated as English ("the rest of the team"); capitalized use is checked.
_AMBIGUOUS_LOWERCASE = {
    "rest", "node", "express", "go", "spring", "react", "swift", "rust", "ruby",
    "scala", "dart", "flask", "ai", "api", "ml", "agile", "scrum", "git",
}

# Irregular / short verbs and words commonly opening a resume bullet.
_SENTENCE_STARTERS = {
    "built", "led", "wrote", "ran", "drove", "made", "grew", "took", "set", "cut",
    "won", "own", "kept", "met", "sped", "the", "a", "an", "and", "with", "for",
    "in", "on", "as", "by", "to", "of", "my", "our", "this", "these", "that",
    "responsible", "experience", "experienced", "strong", "hands-on", "focus",
    "key", "main", "also", "both", "all", "each", "over", "more", "worked",
    "work", "helped", "used", "using", "via", "from", "through", "across",
    "end-to-end", "cross-functional", "proficient", "familiar", "skilled",
    "knowledge", "solid", "good", "basic", "advanced", "fluent", "native",
}

_MORPHOLOGY_RE = re.compile(r"^[a-z]{3,}(?:ed|ly|ize|ise|izes|ises|ized|ised)$|^[a-z]{4,}ing$|^[a-z]{4,}(?:ment|tion|sion|ity|ness)s?$")


def _occurs(term: str, haystack_lower: str) -> bool:
    term = term.lower().strip()
    if not term:
        return True
    pattern = r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])"
    return re.search(pattern, haystack_lower) is not None


def _numbers(text: str) -> Counter:
    return Counter(match.group(0).replace(",", ".") for match in _NUMBER_RE.finditer(text))


def _tokens(text: str) -> list[tuple[str, bool]]:
    """(token, sentence_initial) pairs."""
    out: list[tuple[str, bool]] = []
    for match in _TOKEN_RE.finditer(text):
        token = match.group(0).rstrip(_TRAILING)
        if token.endswith(("'s", "’s")):
            token = token[:-2]
        if not token:
            continue
        before = text[: match.start()].rstrip()
        initial = not before or before[-1] in ".!?:;•–—-(\"“*>|"
        out.append((token, initial))
    return out


def _is_symbolic(token: str) -> bool:
    if token.lower() in _PLAIN_ABBREVIATIONS:
        return False
    if re.fullmatch(r"[\d.,%+]+", token):
        return False  # plain numbers are handled by the number check
    has_digit = any(ch.isdigit() for ch in token)
    has_alpha = any(ch.isalpha() for ch in token)
    if has_digit and has_alpha:
        return True
    if "+" in token or "#" in token:
        return True
    if token.startswith("."):
        return True
    return bool(re.search(r"[A-Za-z]\.[A-Za-z]", token))


@dataclass
class Guard:
    resume_text: str
    tags: Tags | None = None
    extra_terms: Iterable[str] = ()
    max_growth_chars: int = 150
    _resume_lower: str = field(init=False, repr=False)
    _vocab: set[str] = field(init=False, repr=False)
    _phrases: set[str] = field(init=False, repr=False)
    _resume_canon: set[str] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._resume_lower = self.resume_text.lower()
        vocab: set[str] = set()
        if self.tags is not None:
            vocab.update(self.tags.aliases.keys())
            vocab.update(self.tags.aliases.values())
            vocab.update(self.tags.ignore)
        for term in self.extra_terms:
            for part in re.split(r"[,/;|]|\s+-\s+", str(term)):
                part = part.strip().lower()
                if part and len(part) <= 40:
                    vocab.add(part)
        self._vocab = {term for term in vocab if " " not in term}
        self._phrases = {term for term in vocab if " " in term}
        self._resume_canon = {
            self._canonical(term) for term in vocab if _occurs(term, self._resume_lower)
        }

    def _canonical(self, term: str) -> str:
        key = term.lower().strip()
        if self.tags is not None:
            return self.tags.aliases.get(key, key)
        return key

    def _known(self, term: str) -> bool:
        return _occurs(term, self._resume_lower) or self._canonical(term) in self._resume_canon

    def new_terms(self, text: str) -> list[str]:
        """Terms in ``text`` that the source resume does not contain."""
        unknown: list[str] = []

        def flag(term: str) -> None:
            if term not in unknown:
                unknown.append(term)

        lower = text.lower()
        for phrase in self._phrases:
            if _occurs(phrase, lower) and not self._known(phrase):
                flag(phrase)

        for token, initial in _tokens(text):
            low = token.lower()
            is_upper_start = token.lstrip(".")[:1].isupper()
            if low in self._vocab and (is_upper_start or low not in _AMBIGUOUS_LOWERCASE):
                if not self._known(token):
                    flag(token)
                continue
            if _is_symbolic(token):
                if not self._known(token):
                    flag(token)
                continue
            if is_upper_start:
                plain_title = token[:1].isupper() and (token[1:].islower() or len(token) == 1) and token.replace("-", "").isalpha()
                if initial and plain_title and (low in _SENTENCE_STARTERS or _MORPHOLOGY_RE.match(low)):
                    continue
                if not self._known(token):
                    flag(token)
        return unknown

    def check_rewrite(self, old: str, new: str) -> str | None:
        """Reason to drop the rewrite, or None to keep it."""
        new = " ".join(new.split())
        old = " ".join(old.split())
        if not new:
            return "empty text"
        if new == old:
            return "no change"
        if len(new) > max(2 * len(old), len(old) + self.max_growth_chars):
            return f"too long for a light edit ({len(old)} -> {len(new)} chars)"
        if len(new) < 0.4 * len(old):
            return f"drops too much content ({len(old)} -> {len(new)} chars)"
        old_numbers, new_numbers = _numbers(old), _numbers(new)
        if old_numbers != new_numbers:
            added = sorted((new_numbers - old_numbers).elements())
            removed = sorted((old_numbers - new_numbers).elements())
            parts = []
            if added:
                parts.append("adds " + ", ".join(added))
            if removed:
                parts.append("removes " + ", ".join(removed))
            return "changes numbers/dates (" + "; ".join(parts) + ")"
        unknown = self.new_terms(new)
        if unknown:
            return "introduces terms not in the source resume: " + ", ".join(unknown)
        return None
