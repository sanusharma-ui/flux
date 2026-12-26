"""Conservative label checks for explicit, single-target click commands."""
import re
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
