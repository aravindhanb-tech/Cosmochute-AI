"""Clean up how people actually type before anything routes on it, learned from data (no hand-written word list).

The vocabulary and how often each word is used are learned from what Cosmo is trained on: the tool router's request
examples (backend.aios.cosmo_native.data, before any typo noise), the semantic router's examples (ml.intent), the
tool descriptions, and the questions people asked here that were answered (stored turns). Then, per word:

  misspelled   not in the vocabulary, 4+ letters: the closest known word by edit distance (RapidFuzz), weighted by
               how common it is, when one candidate clearly wins ("approvls" -> "approvals", "breif" -> "brief")
  shorthand    not in the vocabulary, 3+ letters, all letters of a longer known word in order, same first and last
               consonant pattern ("tmrw" -> "tomorrow", "mtg" -> "meeting", "pls" -> "please")

Never touched: text dictated for a write (after titled / body / saying / message ...), capitalised words, ids, file names,
quoted text, links, numbers,
one- and two-letter words. Unsure -> the word stays as typed."""

from __future__ import annotations

import re
import threading
from collections import Counter

_KEEP = re.compile(r"\b(?:titled|called|named|(?:with\s+)?(?:the\s+)?body|saying|description|comment|reply(?:ing)?\s+with|"
                   r"message(?:\s+(?:that|saying))?|note\s+that|text)\b\s*[:\-]?\s+.+$|"     # words you dictate for a write are kept as typed
                   r"\"[^\"]*\"|'[^']{3,}'|“[^”]*”|https?://\S+|\b[A-Z]{2,}-\d+\b|[!#]\d+\b|\b[\w\-]+\.(?:pdf|docx?|xlsx?|pptx?|md|txt|csv)\b",
                   re.I)
_WORD = re.compile(r"(?<![\w/.'-])([a-z]{3,})(?![\w'-])")
_TOKEN = re.compile(r"[a-z]+(?:'[a-z]+)?")
_LOCK = threading.Lock()
_VOCAB: dict[str, Counter] = {}


def _corpus() -> list[str]:
    texts: list[str] = []
    try:
        import random

        from backend.aios.cosmo_native import data

        rnd = random.Random(7)
        for temps in data.T.values():
            for t in temps:
                texts += [data._fill(t, rnd) for _ in range(3)]          # slots filled, no typo noise
        for temps, _labels in data.COMBOS:
            texts += [data._fill(t, rnd) for t in temps]
        for temps, _labels in data.FOLLOW.values():
            texts += list(temps)
    except Exception:
        pass
    try:
        from backend.aios.ml import intent

        texts += [t for ex in intent.ROUTES.values() for t in ex]
    except Exception:
        pass
    try:
        from backend.aios import gate

        texts += [t.description for t in gate.REGISTRY.values()]
    except Exception:
        pass
    try:
        from backend.aios import session_state

        texts += [str(r.get("intent") or "") for r in session_state.turns(3000) if int(r.get("exit_code", 1)) == 0]
    except Exception:
        pass
    return texts


def vocabulary() -> Counter:
    with _LOCK:
        if "v" not in _VOCAB:
            c: Counter = Counter()
            for t in _corpus():
                for w in _TOKEN.findall(t.lower()):
                    c[w] += 1
                    if "'" in w:
                        c[w.replace("'", "")] += 1                       # "todays" is "today's" typed without the apostrophe
            _VOCAB["v"] = c
        return _VOCAB["v"]


def reset() -> None:
    with _LOCK:
        _VOCAB.clear()


def _apostrophe(w: str, vocab: Counter) -> str | None:
    for i in range(1, len(w)):
        cand = w[:i] + "'" + w[i:]
        if vocab.get(cand):
            return cand
    return None


def _prefer(w: str, vocab: Counter) -> str:
    """"whats" -> "what's" only when the apostrophe form is how the data usually writes it."""
    ap = _apostrophe(w, vocab) if "'" not in w else None
    return ap if ap and vocab[ap] >= vocab[w] else w


_SUFFIXES = ("ing", "ed", "es", "s", "d", "er", "ly", "ion", "ions")


def _known_form(w: str, vocab: Counter) -> bool:
    if any(vocab.get(w + suf) or vocab.get(w + "e" + suf) for suf in _SUFFIXES):
        return True                                       # "system" when the data only says "systems"
    for suf in _SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            stem = w[: -len(suf)]
            if vocab.get(stem) or vocab.get(stem + "e") or (len(stem) > 3 and stem[-1] == stem[-2] and vocab.get(stem[:-1])):
                return True
    return False


def _subsequence(short: str, long: str) -> bool:
    it = iter(long)
    return all(ch in it for ch in short)


def _skeleton(w: str) -> str:
    return re.sub(r"[aeiou]", "", w)


def correct(word: str) -> str:
    """One lower-case word -> the word it most likely is, or itself."""
    vocab = vocabulary()
    w = word.lower()
    if len(w) < 3:
        return word
    if vocab.get(w):
        pw = _prefer(w, vocab)
        return pw if pw != w else word
    if _known_form(w, vocab):
        return word                                               # "shared", "reviewed": a form of a known word, not a typo
    from rapidfuzz.distance import OSA as Levenshtein                 # a swapped pair of letters is one edit

    if len(w) >= 4:                                               # a misspelling: closest common word
        scored = []
        for v, n in vocab.items():
            if not n or abs(len(v) - len(w)) > 2 or v[0] != w[0] and v[:2] != w[:2][::-1]:
                continue
            d = Levenshtein.distance(w, v)
            if d <= (1 if len(w) < 8 else 2):           # two edits only on long words ("survey" is not "sure")
                scored.append((d, 0 if _subsequence(w, v) else 1, -n, v))     # dropped letters beat changed ones
        if scored:
            scored.sort()
            best = scored[0]
            if len(scored) == 1 or scored[1][:2] > best[:2] or -best[2] >= 3 * -scored[1][2]:
                return _prefer(best[3], vocab)
    # shorthand: every letter of a longer known word, in order, starting the same
    cands = [(n, v) for v, n in vocab.items() if n and len(v) >= len(w) + 1 and v[0] == w[0] and v.isalpha()
             and _subsequence(w, v) and (_subsequence(w, _skeleton(v) + v[-1]) or v.startswith(w))
             and len(_skeleton(w)) >= 0.7 * len(_skeleton(v))]          # shorthand keeps most of the word's consonants
    if cands:
        cands.sort(reverse=True)
        if len(cands) == 1 or cands[0][0] >= 2 * cands[1][0]:
            return _prefer(cands[0][1], vocab)
    return word


def _fix(seg: str) -> str:
    return _WORD.sub(lambda m: correct(m.group(1)), seg)


def clean(text: str) -> str:
    """The question with misspellings and shorthand resolved against the learned vocabulary; protected spans as typed."""
    if not text:
        return text
    out, last = [], 0
    for m in _KEEP.finditer(text):
        out.append(_fix(text[last:m.start()]))
        out.append(m.group(0))
        last = m.end()
    out.append(_fix(text[last:]))
    return re.sub(r"[ \t]{2,}", " ", "".join(out))
