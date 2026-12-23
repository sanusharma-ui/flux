"""Search for discovery only. Exact IDs alone are accepted for actions."""
from difflib import get_close_matches
from types import MappingProxyType
import unicodedata
from .catalog import ENTRIES as SETTINGS_TAXONOMY

TAXONOMY_BY_ID = MappingProxyType({e.id: e for e in SETTINGS_TAXONOMY})
if len(TAXONOMY_BY_ID) != len(SETTINGS_TAXONOMY):
    raise RuntimeError("Duplicate setting ID")


def get_setting_entry(setting_id):
    if type(setting_id) is str and len(setting_id) <= 80:
        return TAXONOMY_BY_ID.get(setting_id.strip().lower())
    return None


def list_categories():
    return list(dict.fromkeys(e.category for e in SETTINGS_TAXONOMY))


def _norm(s):
    # Preserve Indic combining marks. Python re \w drops many vowel signs.
    s = unicodedata.normalize("NFKC", s).casefold()
    return " ".join("".join(c if unicodedata.category(c)[0] in "LMN" else " "
                            for c in s).split())


def _index(e):
    fields = tuple(map(_norm, (e.id, e.title, *e.keywords)))
    return fields, set(" ".join(fields).split()), set(_norm(e.category + ' ' + e.summary).split())


_INDEX = tuple((e, *_index(e)) for e in SETTINGS_TAXONOMY)
_WORDS = tuple(sorted({w for _, _, words, _ in _INDEX for w in words
                       if w.isascii() and 5 <= len(w) <= 32}))
_FILLER = set("kar karo do kr krdo mujhe please open settings dikhao kholo badhao ghatao kardo ki ka ko hai the कर दो खोलो".split())


def search_settings(query, *, limit=6, category=""):
    if type(query) is not str or len(query) > 256 or type(category) is not str or len(category) > 80:
        raise ValueError("invalid_query")
    if type(limit) is not int or not 1 <= limit <= 25:
        raise ValueError("invalid_limit")
    q, cat = _norm(query), _norm(category)
    if (query.strip() and not q) or (category.strip() and not cat):
        return []
    tokens = set(q.split()) - _FILLER
    if len(tokens) > 32:
        raise ValueError("invalid_query")
    fuzzy = set()
    for word in sorted(tokens)[:8]:
        if word.isascii() and 5 <= len(word) <= 32 and word not in _WORDS:
            fuzzy.update(get_close_matches(word, _WORDS, n=1, cutoff=.80))
    scores = []
    for e, fields, words, context in _INDEX:
        if cat and cat not in _norm(e.category):
            continue
        if not q:
            scores.append((0, e.id, e))
            continue
        exact = (2000 if q == fields[0] else 1500 if q == fields[1] else 1000 if q in fields else 0)
        phrase = max((len(f.split()) for f in fields
                      if ' ' + f + ' ' in ' ' + q + ' '), default=0)
        score = exact + 30 * phrase + 12 * len(tokens & words) + 7 * len(fuzzy & words)
        score += 2 * len(tokens & context)
        if score:
            scores.append((-score, e.id, e))
    scores.sort()
    return [row[2] for row in scores[:limit]]
