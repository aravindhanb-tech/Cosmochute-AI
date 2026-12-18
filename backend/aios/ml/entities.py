"""Entities in Teams threads, meetings and documents, and who they are across GitLab, Microsoft 365 and WayPoint.

extract(text)
  GLiNER when installed and COSMO_GLINER_MODEL names a local model folder (zero-shot labels: person, project,
  requirement, ...); else spaCy when installed with COSMO_SPACY_MODEL loaded; else built-in patterns. Ids
  (REQ-101, !42, #77, pipeline 1234, file names, emails) always come from exact patterns: a model never invents one.

resolve(name, candidates)
  RapidFuzz similarity over the forms a person's identity takes (display name, "Last, First", initials,
  email local part, GitLab username), combined Fellegi-Sunter style: one clear best match, two close ones are
  "ambiguous" and nobody is guessed.

link(sources)
  The same person seen in several apps, clustered (union-find over strong pairwise matches), the way Splink
  links records, without a training step."""

from __future__ import annotations

import os
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from typing import Any

_LOCK = threading.Lock()
_MODELS: dict[str, Any] = {}

ID_PATTERNS = {
    "requirement": re.compile(r"\b(?:REQ|SRS|SYS|ICD|CR|CRN|TBD|TBR)-\d{2,6}\b|\b[A-Z]{2,6}-[A-Z]{2,6}-\d{3,}\b"),
    "merge_request": re.compile(r"(?<![\w!])!(\d{1,7})\b|\b(?:MR|merge\s+request)\s*!?(\d{1,7})\b", re.I),
    "pipeline": re.compile(r"\bpipeline\s*#?\s*(\d{3,})\b", re.I),
    "issue": re.compile(r"(?<![\w#&])#(\d{1,7})\b"),
    "email": re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"),
    "file": re.compile(r"(?:\b[A-Z0-9][\w()-]*\s){0,5}[\w()-]+\.(?i:pdf|docx?|xlsx|pptx|csv)\b"),
}
_NAME = re.compile(r"(?<![\w@])([A-Z][a-z]+(?:[-'][A-Z][a-z]+)?(?:\s+(?:de|van|von|da|del|la)?\s*[A-Z][a-z]+(?:[-'][A-Z][a-z]+)?){1,2})\b")
_NOT_NAMES = set("""Monday Tuesday Wednesday Thursday Friday Saturday Sunday January February March April May June July August
September October November December Teams Outlook Calendar SharePoint OneDrive GitLab GitHub WayPoint Microsoft Cosmo
The This That These Those Please Thanks Hi Hello Dear Design Review Merge Request Pipeline Issue Thermal Spec Project""".split())
_VERBS = set("""See Ping Ask Tell Call Email Mail Message Check Meet Cc Loop Add Invite Thank Thanks Please Hey Hi Hello Dear
Sync With Ask Let Get Have Can Could Would Will Should Did Does Is Are Was Ok Okay Sure Yes No Also And But So""".split())
_AT = re.compile(r"<at[^>]*>([^<]{2,80})</at>|(?<![\w.])@([A-Z][\w.-]+(?:\s[A-Z][\w-]+)?)", re.I)


@dataclass(frozen=True)
class Entity:
    kind: str
    text: str
    start: int = -1
    score: float = 1.0
    source: str = "pattern"


def _gliner() -> Any:
    folder = os.environ.get("COSMO_GLINER_MODEL", "").strip()
    if not folder:
        return None
    with _LOCK:
        if "gliner" not in _MODELS:
            try:
                from gliner import GLiNER  # type: ignore[import-not-found]

                _MODELS["gliner"] = GLiNER.from_pretrained(folder, local_files_only=True)
            except Exception:
                _MODELS["gliner"] = None
        return _MODELS["gliner"]


def _spacy() -> Any:
    name = os.environ.get("COSMO_SPACY_MODEL", "").strip()
    if not name:
        return None
    with _LOCK:
        if "spacy" not in _MODELS:
            try:
                import spacy  # type: ignore[import-not-found]

                _MODELS["spacy"] = spacy.load(name)
            except Exception:
                _MODELS["spacy"] = None
        return _MODELS["spacy"]


def backend() -> str:
    return "GLiNER" if _gliner() is not None else "spaCy" if _spacy() is not None else "built-in patterns"


def _people(text: str) -> list[Entity]:
    g = _gliner()
    if g is not None:
        try:
            return [Entity("person", e["text"], e.get("start", -1), round(float(e.get("score", 0)), 3), "GLiNER")
                    for e in g.predict_entities(text, ["person"], threshold=0.5)]
        except Exception:
            pass
    nlp = _spacy()
    if nlp is not None:
        try:
            return [Entity("person", e.text, e.start_char, 0.8, "spaCy") for e in nlp(text).ents if e.label_ == "PERSON"]
        except Exception:
            pass
    out = []
    for m in _NAME.finditer(text):
        words, start = m.group(1).split(), m.start(1)
        while words and words[0] in _VERBS:                  # "Ping Jordan One" -> "Jordan One"
            start += len(words[0]) + 1
            words = words[1:]
        if len(words) < 2 or words[0] in _NOT_NAMES or all(w in _NOT_NAMES for w in words):
            continue
        out.append(Entity("person", " ".join(words), start, 0.6, "pattern"))
    return out


def extract(text: str, html: str = "") -> list[Entity]:
    """Entities in a message, meeting or passage. `html`: the Teams body, for its <at> mention tags."""
    text = text or ""
    found: list[Entity] = []
    for m in _AT.finditer(html or text):
        found.append(Entity("mention", (m.group(1) or m.group(2)).strip(), m.start(), 1.0, "teams mention"))
    for kind, rx in ID_PATTERNS.items():
        for m in rx.finditer(text):
            val = next((g for g in m.groups() if g), None) if m.groups() else None
            v = (val or m.group(0)).strip()
            if kind == "file":                                     # "See Thermal Spec.pdf" -> "Thermal Spec.pdf"
                w = v.split(" ")
                while len(w) > 1 and w[0] in _VERBS:
                    w = w[1:]
                v = " ".join(w)
            found.append(Entity(kind, v, m.start() + (len((val or m.group(0)).strip()) - len(v))))
    mentioned = {e.text.lower() for e in found if e.kind == "mention"}
    files = [(e.start, e.start + len(e.text)) for e in found if e.kind == "file"]
    found += [e for e in _people(text) if e.text.lower() not in mentioned
              and not any(a <= e.start < b for a, b in files)]
    seen, out = set(), []
    for e in found:
        key = (e.kind, e.text.lower())
        if key not in seen:
            seen.add(key)
            out.append(e)
    return out


# ---------------------------------------------------------------- identity resolution

def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s)).strip()


def _forms(c: dict[str, Any]) -> list[str]:
    name = str(c.get("name") or c.get("display_name") or "")
    forms = [_norm(name)]
    if "," in name:                                        # "Example, Avery"
        last, first = name.split(",", 1)
        forms.append(_norm(f"{first} {last}"))
    for key in ("email", "upn", "mail"):
        local = str(c.get(key) or "").split("@")[0]
        if local:
            forms.append(_norm(re.sub(r"[._-]+", " ", local)))
    for key in ("username", "login", "handle"):
        if c.get(key):
            forms.append(_norm(re.sub(r"[._-]+", " ", str(c[key]))))
    return [f for f in dict.fromkeys(forms) if f]


def similarity(a: str, c: dict[str, Any]) -> float:
    from rapidfuzz import fuzz

    q = _norm(a)
    if not q:
        return 0.0
    best = 0.0
    for f in _forms(c):
        s = max(fuzz.token_sort_ratio(q, f), fuzz.token_set_ratio(q, f) - 6)
        qa, fa = q.split(), f.split()
        if len(qa) >= 2 and len(fa) >= 2 and qa[-1] == fa[-1] and qa[0][:1] == fa[0][:1]:
            s = max(s, 90.0)                               # "A. Example" ~ "Avery Example"
        if len(qa) == 1 and qa[0] in fa:
            s = max(s, 82.0)                               # a first name alone: never enough for a match by itself
        best = max(best, float(s))
    return round(best, 1)


@dataclass
class Resolution:
    status: str                                            # match | ambiguous | none
    best: dict[str, Any] | None = None
    score: float = 0.0
    alternatives: list[dict[str, Any]] = field(default_factory=list)


def resolve(name: str, candidates: list[dict[str, Any]], *, match_at: float = 88.0, margin: float = 6.0) -> Resolution:
    scored = sorted(((similarity(name, c), i) for i, c in enumerate(candidates or [])), reverse=True)
    if not scored or scored[0][0] < 70:
        return Resolution("none")
    top, i = scored[0]
    close = [candidates[j] for s, j in scored[1:] if s >= top - margin and s >= 70]
    if top >= match_at and not close:
        return Resolution("match", candidates[i], top)
    return Resolution("ambiguous", None, top, [candidates[i]] + close)


def link(sources: dict[str, list[dict[str, Any]]], *, at: float = 90.0) -> list[dict[str, Any]]:
    """One record per person across apps: {"name", "apps": {app: record}}. Only strong matches are joined."""
    recs = [(app, r) for app, rs in sources.items() for r in rs or []]
    parent = list(range(len(recs)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a in range(len(recs)):
        for b in range(a + 1, len(recs)):
            if recs[a][0] == recs[b][0]:
                continue
            ea, eb = str(recs[a][1].get("email") or "").lower(), str(recs[b][1].get("email") or "").lower()
            same = (ea and ea == eb) or similarity(str(recs[a][1].get("name") or ""), recs[b][1]) >= at
            if same:
                parent[find(a)] = find(b)
    groups: dict[int, dict[str, Any]] = {}
    for k, (app, r) in enumerate(recs):
        g = groups.setdefault(find(k), {"name": "", "apps": {}})
        g["apps"].setdefault(app, r)
        if not g["name"] or (" " in str(r.get("name") or "") and " " not in g["name"]):
            g["name"] = str(r.get("name") or g["name"])
    return list(groups.values())
