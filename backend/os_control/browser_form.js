// Evaluated in a CDP isolated world. No page-provided selector or script.
(request => {
  const blocked = state => ({ok: false, state})
  const current = () => window === top && document.hasFocus() && !document.hidden &&
    location.href === request.url && location.origin === request.origin
  if (!current()) return blocked("stale_document")

  const clean = text => (text || "").trim().replace(/\s+/g, " ")
  const visible = el => el.checkVisibility({opacityProperty:true, visibilityProperty:true}) &&
    !el.closest('[inert],[aria-hidden=true]') && el.getClientRects().length
  const fieldLabel = el => {
    const copy = el.labels?.[0]?.cloneNode(true)
    if (!copy) return ""
    copy.querySelectorAll("input,textarea,select,button").forEach(node => node.remove())
    return copy.textContent
  }
  const label = el => clean(el.getAttribute("aria-labelledby")?.split(/\s+/)
    .map(id => document.getElementById(id)?.textContent).join(" ") ||
    el.getAttribute("aria-label") || fieldLabel(el) ||
    (el.matches("button,a") ? el.innerText : "") || el.placeholder || el.title)
  const dialogs = [...document.querySelectorAll('dialog,[role=dialog],[role=alertdialog]')].filter(visible)
  if (dialogs.length > 1) return blocked("ambiguous_dialog")
  const root = dialogs[0] || document.body
  const scope = dialogs.length ? "dialog:" + label(root) : "page"
  const text = root.innerText
  if (text.length > 16000) return blocked("text_limit")
  const has = selector => [...root.querySelectorAll(selector)].some(visible)
  const challenge = /captcha|verify (your|the) (email|phone|identity)|verification (code|required)|one.time (code|password)|check your (inbox|email)|enter (the )?otp/i
  const existing = /continue as\b|choose an account|use another account|select an account/i
  const signIn = /^(sign in|log in|login)\b/i
  const protectedField = /password|passcode|secret|pin\b|otp|captcha|verification.code|one.time|credit.card|card.number|cc-|cvv|cvc|security.code|payment/i
  const headings = [...root.querySelectorAll("h1,h2,legend,[role=heading]")]
    .filter(visible).map(el => clean(el.innerText))
  const status = [...root.querySelectorAll('[role=status],[aria-live],h1,h2')]
    .filter(visible).map(el => clean(el.innerText))
  const success = status.find(s => /^(account (created|registered)|registration (successful|complete))\b/i.test(s))
  let state = "form"
  if (challenge.test(text) || has('input[autocomplete=one-time-code],iframe[title*="captcha" i]')) state = "needs_user"
  else if (existing.test(text)) state = "existing_account"
  else if (headings.some(s => signIn.test(s))) state = "sign_in"
  else if (has('[role=alert],[aria-invalid=true],:user-invalid')) state = "validation"
  else if (has('[aria-busy=true],progress') || status.some(s => /loading|processing|please wait/i.test(s))) state = "loading"
  else if (success) state = "success"
  else if (/sign up|register|create (an )?account/i.test(text)) state = "registration"
  else if (/sign in|log in|login/i.test(text)) state = "sign_in"

  const gaps = new Set()
  const controls = []
  const nodes = root.querySelectorAll("input,textarea,select,button,a[href],iframe,[role],[contenteditable]")
  if (nodes.length > 500) return blocked("control_limit")
  for (const el of nodes) {
    if (!visible(el)) continue
    if (el.matches("iframe")) { gaps.add("unsupported_frame"); continue }
    let role
    if (el.matches("button")) role = "button"
    else if (el.matches("a[href]")) role = "link"
    else if (el.matches("select") && !el.multiple) role = "combobox"
    else if (el.matches("textarea") || (el.matches("input") &&
      ["text","email","search","url","tel"].includes(el.type))) role = "textbox"
    else {
      if (el.matches("input,select,[contenteditable],[role=button],[role=combobox],[role=textbox],[role=checkbox]"))
        gaps.add(el.type === "password" ? "protected_field" : "unsupported_widget")
      continue
    }
    if (el.role && el.role !== role) { gaps.add("unsupported_widget"); continue }
    const name = label(el)
    if (!name || name.length > 100 || scope.length > 120) { gaps.add("unsupported_label"); continue }
    const restricted = protectedField.test([name,el.name,el.id,el.autocomplete].join(" ")) ||
      existing.test(name) || signIn.test(name)
    const enabled = !restricted && !el.matches(":disabled,:read-only:is(input,textarea)") &&
      !el.closest('[aria-disabled=true]')
    controls.push({el, role, name, scope, enabled, type:el.type || el.tagName})
  }
  if (request.op === "inspect") {
    const confirmed = state === "success" && !!request.identity &&
      clean(success).toLowerCase().endsWith(" for " + request.identity.toLowerCase())
    return {ok:true, state, confirmed, gaps:[...gaps],
      controls:controls.slice(0,40).map(({el,...info}) => info), truncated:controls.length > 40}
  }
  if (["needs_user","existing_account","loading","success","sign_in"].includes(state)) return blocked(state)
  const matches = controls.filter(c => c.name === request.name && c.role === request.role && c.scope === request.scope)
  if (matches.length !== 1) return blocked("ambiguous_or_missing")
  const {el,enabled,type,role} = matches[0]
  if (!enabled || type !== request.type) return blocked("disabled_or_protected")
  const ready = () => {
    if (!current() || !el.isConnected || !visible(el) || el.matches(":disabled") ||
        el.closest('[aria-disabled=true]') || label(el) !== request.name) return false
    const r = el.getBoundingClientRect()
    const hit = document.elementFromPoint(r.x + r.width/2, r.y + r.height/2)
    return hit && el.contains(hit)
  }
  if (!ready()) return blocked("occluded")
  if (request.op === "activate") {
    if (!["button","link"].includes(role)) return blocked("unsupported_widget")
    if (role === "link" && (el.origin !== location.origin || el.target)) return blocked("unsupported_navigation")
    if (!el.form && Object.keys(request.fields).length) return blocked("unsupported_form")
    if (el.form) {
      if (new URL(el.getAttribute("formaction") || el.form.action, location.href).origin !== location.origin ||
          el.formTarget || el.form.target) return blocked("unsupported_navigation")
      if (el.form.querySelector(":invalid,[aria-invalid=true]")) return blocked("validation")
      for (const [name,value] of Object.entries(request.fields)) {
        const fields = controls.filter(c => c.el.form === el.form && c.name === name)
        if (fields.length !== 1 || !fields[0].enabled || fields[0].el.value !== value)
          return blocked("unconfirmed_fields")
      }
      if (el.form.querySelector("input[type=password],input[autocomplete=one-time-code]"))
        return blocked("needs_user")
      if ([...el.form.elements].some(field => field.matches("input,textarea,select") &&
          field.type !== "hidden" && field.value && !Object.hasOwn(request.fields, label(field))))
        return blocked("unconfirmed_fields")
    }
    if (state === "validation") return blocked(state)
    el.click()
    return {ok:true, state:"pending"}
  }
  if (request.op === "fill" && role !== "textbox" ||
      request.op === "select" && role !== "combobox") return blocked("unsupported_widget")
  el.focus({preventScroll:true})
  if (document.activeElement !== el || !ready() || el.readOnly ||
      (el.type || el.tagName) !== type || !root.contains(el) ||
      protectedField.test([el.name,el.id,el.autocomplete].join(" "))) return blocked("focus_changed")
  if (request.op === "focus") return {ok:true, state:"focused"}
  if (request.op === "select" && [...el.options].filter(o =>
      o.value === request.value && !o.matches(":disabled")).length !== 1) return blocked("unsupported_option")
  el.value = request.value
  el.dispatchEvent(new Event("input", {bubbles:true}))
  if (ready()) el.dispatchEvent(new Event("change", {bubbles:true}))
  if (!ready() || el.value !== request.value) return blocked("unknown")
  return {ok:true, state:el.validity.valid ? "value_verified" : "validation"}
})
