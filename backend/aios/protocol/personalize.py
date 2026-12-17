"""Per-person presentation: answer language, tone and format from the person's Entra profile and their Living Memory
preferences, plus on-the-fly translation through the semantic router's fast tier.

Order for the language: this turn's target_language, then what they told Cosmo ("reply in German"), then their Entra
profile's preferredLanguage. English needs no translation. Restricted content is translated only by our own model
(the router enforces it); with no suitable model the answer stays as it is and the response says so.
Citations, code, links and numbers are kept exactly; a translation that loses a citation is thrown away.
"""

from __future__ import annotations

import re
from typing import Any

_NAMES = {"english": "en", "german": "de", "french": "fr", "spanish": "es", "italian": "it", "portuguese": "pt", "dutch": "nl",
          "polish": "pl", "swedish": "sv", "danish": "da", "norwegian": "no", "finnish": "fi", "japanese": "ja", "korean": "ko",
          "chinese": "zh", "hindi": "hi", "tamil": "ta", "arabic": "ar", "turkish": "tr", "ukrainian": "uk", "czech": "cs"}
_CODES = {v: k.title() for k, v in _NAMES.items()}
_KEEP = re.compile(r"```.*?```|`[^`]*`|\[[^\]]{1,120}\]|https?://\S+", re.S)


def code_for(lang: str) -> str:
    lang = (lang or "").strip()
    return _NAMES.get(lang.lower(), lang if re.fullmatch(r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*", lang) else "")


def name_for(code: str) -> str:
    return _CODES.get((code or "").split("-")[0].lower(), code)


def profile(principal: Any, target_language: str = "") -> dict[str, Any]:
    """{language, language_from, tone, format, answer_length} for this person (all optional)."""
    from backend.aios.memory import living_memory

    prefs = living_memory.preferences(principal) if principal is not None else {}
    lang, src = "", ""
    if target_language:
        lang, src = code_for(target_language), "this message"
    elif prefs.get("pref:language"):
        lang, src = code_for(prefs["pref:language"]), "what you told me"
    elif getattr(principal, "preferred_language", ""):
        lang, src = code_for(principal.preferred_language), "your Microsoft profile"
    return {"language": lang, "language_from": src, "tone": prefs.get("style:tone", ""), "format": prefs.get("pref:format", ""),
            "answer_length": prefs.get("pref:answer_length", "")}


def _complete(prov: Any, system: str, user: str) -> str:
    from backend.aios import llm_loop

    drivers = {"bedrock": getattr(llm_loop, "_Bedrock", None), "openai": getattr(llm_loop, "_OpenAI", None)}
    d = drivers.get(getattr(prov, "kind", ""))
    if d is None or not prov.ready:
        raise RuntimeError("no translation model")
    drv = d(prov)
    drv.start(system, [], user, [])
    text, _uses, _stop = drv.step()
    return text


def translate(text: str, target: str, *, data_classes: list[str] | None = None) -> tuple[str, dict[str, Any]]:
    """(translated text, info). On any problem returns the original text with status 'unavailable'."""
    from backend.aios.router import semantic_router

    code = code_for(target)
    if not text.strip() or not code or code.split("-")[0] == "en":
        return text, {"language": code or "", "status": "not_needed"}
    decision = semantic_router.route(text, task="translate", data_classes=data_classes or [], latency_budget_ms=800)
    info = {"language": code, "status": "unavailable", "tier": decision.tier, "provider": decision.provider}
    try:
        prov = semantic_router.provider(decision)
        system = (f"Translate the user's text into {name_for(code)}. Keep markdown structure. Keep every token in square "
                  "brackets, anything in backticks, every link and every number exactly as written. Output only the translation.")
        out = _complete(prov, system, text).strip()
    except Exception:
        return text, info
    keep = set(m.group(0) for m in _KEEP.finditer(text))
    if not out or any(k not in out for k in keep):
        return text, info                                    # lost a citation or code: keep the original
    return out, {**info, "status": "translated"}


def apply(res: dict[str, Any], principal: Any, target_language: str = "") -> dict[str, Any]:
    """Translate the answer when this person's language isn't English. Sources and titles are never changed."""
    prof = profile(principal, target_language)
    if not prof["language"] or prof["language"].split("-")[0] == "en" or not str(res.get("answer") or "").strip():
        return res
    if res.get("os_action"):          # never rewrite the wording of a staged change's review text
        return res
    text, info = translate(res["answer"], prof["language"], data_classes=[c for c in [res.get("data_class")] if c])
    res["answer"] = text
    res["translation"] = {**info, "from": prof["language_from"]}
    return res
