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


def check_click(label, tool, args, snap):
    if not label or tool not in {"click_id", "click_element", "click", "double_click", "right_click",
                                  "scroll_until_visible"}:
        return None
    candidates = [el for el in snap.elements if el.enabled and matches_label(label, el.name)] if snap else []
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
        if matches_label(label, str(args.get("query") or "")):
            return None
    elif tool == "click_id":
        chosen = snap.get(args.get("id")) if snap else None
        if not chosen:
            return {"ok": False, "action": tool, "target_status": "missing",
                    "error": "Control not in the latest element map. Search the requested label again."}
        if chosen in candidates:
            return None
    elif candidates:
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
