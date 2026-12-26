"""Conservative label checks for explicit, single-target click commands."""
import re
from typing import Optional, Tuple
import unicodedata


def click_label(text):
    text = " ".join(text.replace("\x00", "").split()).strip(" .!?।")
    if re.search(r"(?:^|\s)(?:and|then|aur|phir|और|फिर|मत|mat|don't|not)(?:\s|$)", text, re.I):
        return ""
    match = re.fullmatch(
        r"(?:please )?(?:double |right )?(?:click|tap|select)(?: on)? (?:the )?(.+?)(?: button| link)?",
        text, re.I)
    if not match:
        match = re.fullmatch(
            r"(.+?)(?: (?:wale|wala|वाले|वाला|वाली|button|link))? (?:pe|par|पे|पर|को|ko) "
            r"(?:click|tap|select|क्लिक|क्लिक्|क) (?:karo|kar do|करो|कर दो)", text, re.I)
    if not match:
        return ""
    label = match[1].strip(" '\"“”")
    if label.casefold() in {"this", "that", "it", "here", "there", "this one", "उस", "इस"}:
        return ""
    return label if 1 < len(label) <= 120 and not label.isdigit() else ""


def label_key(text):
    return "".join(unicodedata.normalize("NFC", text).casefold().split())


def matches_label(label, name):
    """Spoken spaces may split a name. Preserve punctuation and whole fields."""
    key = label_key(label)
    if key == label_key(name):
        return True
    fields = re.split(r"\s*[,|·]\s*|\s+[—-]\s+", name)
    index = 1 if fields[0].casefold() in {"unread", "read", "unselected", "अपठित", "पठित"} else 0
    return len(fields) > index and label_key(fields[index]) == key


def _link_matches(label, snap, spoken_context):
    """Allow an item shorthand only on a complete map, never for action buttons."""
    if not snap or snap.truncated or snap.dialog_visible:
        return [], []
    words = unicodedata.normalize("NFC", label).casefold().split()
    if not words or len("".join(words)) < 4:
        return [], []
    exact, similar = [], []
    unique_shorthand = False
    context = " ".join(spoken_context.casefold().split())
    phrase = re.compile(r"(?<!\w)" + re.escape(" ".join(words)) + r"(?!\w)")
    for el in snap.elements:
        if not el.enabled or not el.interactive or el.control_type != "Hyperlink" or el.dialog:
            continue
        title = " ".join(el.name.casefold().split())
        # Ignore appended URLs, which frequently contain unrelated keywords.
        text = re.split(r"https?://", title, maxsplit=1)[0].strip()
        match = phrase.search(text)
        if match:
            exact.append(el)
            # A lone leading verb could change the action ("Save" vs "Save as").
            # Require an interior title token, a phrase or prior spoken context.
            unique_shorthand = len(words) > 1 or (0 < match.start() and match.end() < len(text)) or text in context
        elif context and len(words) == 1 and words[0].isalpha():
            # A one-letter speech difference is a suggestion only. Require the
            # user to disambiguate before executing a different spoken name.
            for token in re.findall(r"\w+", text):
                if (len(token) == len(words[0]) and token[0] == words[0][0]
                        and sum(a != b for a, b in zip(token, words[0])) == 1
                        and re.search(r"(?<!\w)" + re.escape(token) + r"(?!\w)", context)):
                    similar.append(el)
                    break
    if len(exact) == 1 and not unique_shorthand:
        return [], []
    return exact, similar


def check_click(label, tool, args, snap, *, spoken_context=""):
    if not label or tool not in {"click_id", "click_element", "click", "double_click", "right_click",
                                  "scroll_until_visible"}:
        return None
    candidates = [el for el in snap.elements if el.enabled and matches_label(label, el.name)] if snap else []
    shorthand = False
    if not candidates:
        candidates, suggestions = _link_matches(label, snap, spoken_context)
        shorthand = bool(candidates)
        if not candidates and suggestions:
            return {"ok": False, "action": tool, "target_status": "needs_clarification",
                    "status": "needs_user", "retry_blocked": True,
                    "error": "Spoken name differs from a visible link. No input sent.",
                    "suggested_links": [el.describe() for el in suggestions[:3]],
                    "recovery": "Ask the user to confirm the full link name. Stop trying other click methods."}
    if len(candidates) > 1:
        interactive_candidates = [
            el for el in candidates
            if getattr(el, "interactive", True) and el.control_type not in {"Text", "Image"}
        ]
        if interactive_candidates:
            candidates = interactive_candidates
    if len(candidates) > 1:
        return {"ok": False, "action": tool, "target_status": "ambiguous",
                "error": "More than one visible control matches the requested name. No input sent.",
                "recovery": "Ask which matching item the user means before clicking."}
    if tool in {"click_element", "scroll_until_visible"}:
        query = str(args.get("query") or "")
        if shorthand and tool == "click_element":
            if (label_key(query) == label_key(candidates[0].name)
                    and str(args.get("control_type") or "").casefold() in {"", "hyperlink"}):
                return None
            return {"ok": False, "action": tool, "target_status": "use_badge",
                    "error": "Use the matching link's current ID. No input sent.",
                    "recovery": candidates[0].describe()}
        if matches_label(label, query):
            return None
    elif tool == "click_id":
        chosen = snap.get(args.get("id")) if snap else None
        if not chosen:
            return {"ok": False, "action": tool, "target_status": "missing",
                    "error": "Control not in the latest element map. Search the requested label again."}
        if chosen in candidates:
            return None
    elif candidates and not shorthand:
        try:
            x, y = float(args["x"]), float(args["y"])
        except (KeyError, ValueError, TypeError):
            pass
        else:
            under = [el for el in snap.elements if abs(el.x - x) < el.width / 2
                     and abs(el.y - y) < el.height / 2]
            if under == candidates:
                return None
    return {"ok": False, "action": tool, "target_status": "intent_mismatch",
            "error": "Requested label does not match the proposed control. No input sent.",
            "recovery": f"Find the requested label {label!r} in the intended window. Use an exact label or "
                        "matching numbered control. Ask if ambiguous. Do not guess coordinates."}


_CHECK_REQUEST_RE = re.compile(
    r"\b(?:check|verify|confirm\s+(?:if|whether|that)|inspect|status|kitna|kitni|kya\s+hai|batao|bata)\b"
    r"|^\s*(?:is\s+it|is\s+the|what\s+is|what's)\b",
    re.I,
)


def is_check_request(text: str) -> bool:
    """True when the user asks to check/verify a current state or value."""
    cleaned = " ".join(str(text or "").replace("\x00", "").split())
    return bool(cleaned and _CHECK_REQUEST_RE.search(cleaned))


_CONFIRMATION_NEGATION_RE = re.compile(
    r"\b(?:no|nope|nah|not|don't|dont|do\s+not|cancel|stop|abort|never|wait|mat|nahi|nahin|na)\b"
    r"|(?:^|[\s,;:.!?।])(?:नहीं|मत|ना)(?=$|[\s,;:.!?।])",
    re.I,
)

_CONFIRMATION_PREFIX_RE = re.compile(
    r"^(?:yes|yeah|yep|yup|sure|ok|okay|confirm(?:ed)?|proceed|go\s+ahead|do\s+it|approved?|"
    r"please\s+(?:close|submit|delete|reset|accept|agree|proceed|do\s+it)|"
    r"haan|ha|han|ji|theek\s+hai|thik\s+hai|kar\s+do|kardo|karo|haan\s+kar\s+do)"
    r"(?:$|[\s,;:.!?।])",
    re.I,
)

_CONFIRMATION_DEVANAGARI_RE = re.compile(
    r"^(?:हाँ|हां|जी|ठीक|ठीक\s+है|कर\s+दो|बंद\s+कर\s+दो|क्लोज\s+कर\s+दो|सबमिट\s+कर\s+दो|डिलीट\s+कर\s+दो|रीसेट\s+कर\s+दो)"
    r"(?:$|[\s,;:.!?।])"
)

_AMBIGUOUS_SINGLE_WORDS = frozenset({
    "start", "begin", "go", "ok", "okay", "yes", "yeah", "yep", "no", "nope",
    "haan", "ha", "han", "ji", "theek", "thik", "karo", "kar", "do", "chalo", "chalao",
    "click", "press", "tap", "select", "open", "close", "submit", "delete", "reset",
    "agree", "accept", "this", "that", "it", "here", "there", "ye", "wo", "woh", "is", "us",
    "hmm", "uh", "um", "hello", "hi", "hey", "next", "continue", "done",
})

_AMBIGUOUS_PHRASE_RE = re.compile(
    r"^(?:please\s+)?(?:do\s+it|go\s+ahead|start(?:\s+(?:it|now|karo|kar\s+do))?|"
    r"kar\s+do|ye\s+karo|wo\s+karo|click\s+(?:this|that|it)|open\s+(?:this|that|it))$",
    re.I,
)

_RISK_PATTERNS = (
    (
        "accept_terms",
        re.compile(
            r"\b(?:i\s*agree|agree\s*to|terms\s*(?:of\s*service|and\s*conditions|&\s*conditions)?|"
            r"privacy\s*policy|user\s*agreement|eula|accept\s*(?:terms|policy|agreement)|consent)\b",
            re.I,
        ),
        ("iagree", "termsofservice", "privacypolicy", "termsandconditions", "useragreement", "acceptterms"),
    ),
    (
        "delete",
        re.compile(r"\b(?:delete|remove|erase|trash|uninstall)\b", re.I),
        ("delete", "permanentlydelete", "movetotrash", "uninstall"),
    ),
    (
        "reset",
        re.compile(r"\b(?:reset|restore\s+defaults?|factory\s+reset|clear\s+all\s+data)\b", re.I),
        ("reset", "restoredefaults", "factoryreset"),
    ),
    (
        "submit",
        re.compile(r"\b(?:submit|submit\s+form|send|place\s+order|confirm\s+order|checkout|pay\s+now)\b", re.I),
        ("submit", "submitform", "placeorder", "confirmorder", "paynow"),
    ),
    (
        "close",
        re.compile(r"\b(?:close|close\s+tab|close\s+window|exit|quit)\b", re.I),
        ("close", "closetab", "closewindow"),
    ),
)


def is_confirmation_reply(text: str) -> bool:
    cleaned = " ".join(str(text or "").replace("\x00", "").split())
    if not cleaned:
        return False
    if _CONFIRMATION_NEGATION_RE.search(cleaned):
        return False
    return bool(
        _CONFIRMATION_PREFIX_RE.match(cleaned)
        or _CONFIRMATION_DEVANAGARI_RE.match(cleaned)
    )


def ambiguous_input_question(
    text: str,
    *,
    snap=None,
    spoken_context: str = "",
    has_pending_confirmation: bool = False,
) -> Optional[str]:
    """Return a clarifying question when user input is too ambiguous to authorize a desktop mutation."""
    cleaned = " ".join(str(text or "").replace("\x00", "").split()).strip(" .!?।")
    if not cleaned:
        return None
    if has_pending_confirmation and is_confirmation_reply(cleaned):
        return None
    if click_label(cleaned):
        return None
    words = cleaned.split()
    if spoken_context.strip().endswith("?") and snap is not None:
        if any(el.enabled and matches_label(cleaned, el.name) for el in getattr(snap, "elements", ())):
            return None
    if len(words) == 1 and cleaned.casefold() in _AMBIGUOUS_SINGLE_WORDS:
        return f"What would you like me to do with {cleaned!r}? Please clarify before I act."
    if _AMBIGUOUS_PHRASE_RE.fullmatch(cleaned):
        return f"Your request {cleaned!r} is unclear — which specific control or action did you mean?"
    return None


def _target_label_for_risk(tool: str, args: dict, snap=None) -> str:
    if tool in {"click_id", "type_into_id"} and snap is not None:
        el = snap.get(args.get("id"))
        if el is not None:
            return str(el.name or "")
    elif tool in {"click_element", "scroll_until_visible"}:
        if tool == "scroll_until_visible" and not args.get("click"):
            return ""
        return str(args.get("query") or "")
    elif tool in {"click", "double_click", "right_click"} and snap is not None:
        try:
            nx, ny = float(args["x"]), float(args["y"])
        except (KeyError, TypeError, ValueError):
            return ""
        under = [
            el for el in getattr(snap, "elements", ())
            if el.enabled and abs(el.x - nx) <= el.width / 2.0 and abs(el.y - ny) <= el.height / 2.0
        ]
        if len(under) == 1:
            return str(under[0].name or "")
    elif tool == "browser_control":
        op = str(args.get("operation") or "").strip().lower()
        if op in {"click", "submit", "activate", "fill"}:
            return str(args.get("label") or args.get("target") or op)
    return ""


def classify_risky_action(tool: str, args: dict, snap=None) -> Optional[Tuple[str, str]]:
    """Classify close, submit, delete, reset, and accept_terms actions from tool calls."""
    name = str(tool or "").strip().lower()
    if name == "hotkey":
        raw_keys = args.get("keys")
        if isinstance(raw_keys, list):
            combo = frozenset(str(k).strip().casefold() for k in raw_keys if str(k).strip())
            if combo in {frozenset({"alt", "f4"}), frozenset({"ctrl", "w"}), frozenset({"ctrl", "shift", "w"})}:
                return "close", "+".join(str(k) for k in raw_keys)
            if combo in {frozenset({"shift", "delete"}), frozenset({"shift", "del"})}:
                return "delete", "+".join(str(k) for k in raw_keys)
        return None
    label = _target_label_for_risk(name, args, snap=snap).strip()
    if not label:
        return None
    collapsed = label_key(label)
    for category, pattern, keys in _RISK_PATTERNS:
        if pattern.search(label) or any(k in collapsed for k in keys):
            return category, label
    return None


def risky_action_confirmation_needed(
    tool: str,
    args: dict,
    *,
    snap=None,
    user_text: str = "",
    confirmed: Optional[Tuple[str, str]] = None,
    confirm_sensitive: bool = True,
) -> Optional[dict]:
    """Require explicit user confirmation in code for close, submit, delete, reset, and accepting terms."""
    if not confirm_sensitive:
        return None
    risk = classify_risky_action(tool, args, snap=snap)
    if risk is None:
        return None
    category, label = risk
    key = (category, label_key(label))
    if confirmed is not None and (confirmed == key or confirmed[0] == category):
        return None
    explicit = click_label(user_text)
    if explicit and matches_label(explicit, label):
        return None
    action_phrase = {
        "close": f"close {label!r}",
        "submit": f"submit ({label!r})",
        "delete": f"delete ({label!r})",
        "reset": f"reset ({label!r})",
        "accept_terms": f"accept terms ({label!r})",
    }[category]
    return {
        "category": category,
        "label": label,
        "key": key,
        "question": f"Confirm before I {action_phrase}? Please reply yes or no.",
    }
