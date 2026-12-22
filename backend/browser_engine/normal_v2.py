"""Optional normal-mode builder. Input is a bounded, already captured UIA/OCR batch.
No I/O, actions, title matching, or calls to UIA. Coordinates are physical LTRB.
"""
from __future__ import annotations
from collections import Counter
from dataclasses import dataclass
from itertools import islice
from math import isfinite
from .models import PageMap, PageControl

REGIONS = {"navigation":"nav", "complementary":"aside", "banner":"header",
           "contentinfo":"footer", "main":"main", "nav":"nav", "aside":"aside",
           "header":"header", "footer":"footer", "form":"form"}
ROLES = frozenset("Button Hyperlink CheckBox RadioButton Edit ComboBox ListItem TabItem MenuItem TreeItem Slider Spinner SplitButton".split())
PATTERNS = frozenset("Invoke Toggle ExpandCollapse SelectionItem Value RangeValue".split())

def rect(v):
    if not isinstance(v,(list,tuple)) or len(v)!=4 or not all(
        type(t) in (float,int) and abs(t)<1e8 and isfinite(t) for t in v):
        return None
    l,t,r,b=v
    return (l,t,r,b) if r>l and b>t else None

def clip(a,b):
    if not a or not b:
        return None
    return rect((max(a[0],b[0]),max(a[1],b[1]),min(a[2],b[2]),min(a[3],b[3])))

def area(a):
    return (a[2]-a[0])*(a[3]-a[1]) if a else 0

def clean(value):
    return " ".join(value[:512].split())[:100] if isinstance(value,str) else ""

def token(x):
    return x if isinstance(x,str) and 0<len(x)<=128 else ""

def norm(a,desktop):
    l,t,r,b=a
    x,y,x2,y2=desktop
    return (round(500*(l+r-2*x)/(x2-x)),round(500*(t+b-2*y)/(y2-y)),
            max(1,round(1000*(r-l)/(x2-x))),max(1,round(1000*(b-t)/(y2-y))))

def pick_document(rows,window,active):
    # The collector sets top_document only on the outer content pane per tab/pane.
    docs={}
    for e,a in rows:
        if e.get('source')!='uia' or e.get('top_document') is not True or e.get('control_type')!='Document':
            continue
        key=token(e.get('doc'))
        if not key or key in docs:
            return None,None
        docs[key]=clip(a,window)
    if active:
        return (active,docs[active]) if active in docs else (None,None)
    if len(docs)==1:
        return next(iter(docs.items()))
    return None,None

def region(e):
    if e.get('chrome') is True:
        return 'browser_chrome','ancestor'
    if token(e.get('modal')):
        return 'modal','scope'
    if token(e.get('popup')):
        return 'popup','scope'
    mark=REGIONS.get(token(e.get('landmark')).lower())
    if mark:
        return mark,'landmark'
    return 'main','document_default'

def semantic(e):
    if e['source']!='uia' or e.get('interactive') is False:
        return False
    patterns=e.get('patterns')
    return (token(e.get('control_type')) in ROLES or
            isinstance(patterns,(tuple,list)) and any(token(p) in PATTERNS for p in patterns[:16]))

def heading(e):
    level=e.get('heading_level')
    return e['source']=='uia' and (token(e.get('role')).lower()=='heading'
        or type(level) is int and 1<=level<=9)

@dataclass(frozen=True)
class Capture:
    browser_id: str
    hwnd: int
    epoch: int
    sequence: int
    desktop: tuple
    window: tuple
    active_doc: str = ''
    active_scope: str = ''  # innermost verified blocking popup or modal
    foreground: bool = False
    stable: bool = False
    coverage_ok: bool = False  # complete visible scope, no unresolved overlays or gaps
    busy: bool = False

def build_normal(c:Capture, observations) -> PageMap:
    desktop=rect(c.desktop)
    window=clip(rect(c.window),desktop)
    if not window or not token(c.browser_id) or type(c.hwnd) is not int or c.hwnd<=0:
        raise ValueError('Invalid capture context')
    batch=list(islice(observations,2001))
    gaps=set()
    if len(batch)>2000:
        gaps.add('truncated')
    rows=[]
    for e in batch[:2000]:
        if not isinstance(e,dict):
            gaps.add('malformed')
            continue
        if e.get('hwnd')!=c.hwnd or e.get('sequence')!=c.sequence:
            gaps.add('mixed_capture')
            continue
        if e.get('source') not in ('uia','ocr'):
            gaps.add('source')
            continue
        flags=('offscreen','enabled','sensitive','is_password','collapsed_ancestor',
               'chrome','hit_verified','top_document','interactive','editable')
        if any(key in e and type(e[key]) is not bool for key in flags):
            gaps.add('bad_state')
            continue
        if any(e.get(key) and not token(e[key]) for key in ('modal','popup','doc','uid','group')):
            gaps.add('bad_identity')
            continue
        if e.get('offscreen') is True or e.get('collapsed_ancestor') is True:
            continue
        a=rect(e.get('rect'))
        if not a:
            gaps.add('bad_rect')
            continue
        a=clip(a,window)
        if a:
            rows.append((e,a))
    doc,viewport=pick_document(rows,window,c.active_doc)
    if not viewport:
        gaps.add('document_unresolved')
    if not c.coverage_ok:
        gaps.add('coverage_unknown')
    scopes=set()
    entries=[]
    for e,a in rows:
        if e.get('top_document') is True:
            continue
        if e.get('chrome') is not True:
            if not doc or token(e.get('doc'))!=doc:
                continue
            # The collector must verify popup ownership. Separate HWNDs need own capture.
            if not token(e.get('popup')) and not token(e.get('modal')):
                a=clip(a,viewport)
            if not a:
                continue
        scope=token(e.get('popup')) or token(e.get('modal'))
        if scope:
            scopes.add(scope)
        entries.append((e,a,scope))
    if scopes != ({c.active_scope} if c.active_scope else set()):
        gaps.add('scope_unresolved')
    ui=[(e,a,s) for e,a,s in entries if e['source']=='uia']
    # Keep OCR as static evidence. Never export pixels over editable or protected fields.
    def sensitive(e):
        return (e.get('is_password') is not False or e.get('sensitive') is not False or
                e.get('control_type') in ('Edit','ComboBox') or e.get('editable') is True)
    masks=[a for e,a,s in ui if sensitive(e)]
    fused={}
    static=[]
    comparisons=0
    for e,a,s in entries:
        if e['source']!='ocr':
            continue
        comparisons+=len(ui)+len(masks)
        if comparisons>100000:
            gaps.add('ocr_budget')
            break
        if sensitive(e) or any(clip(a,m) for m in masks):
            continue
        name=clean(e.get('name'))
        if not name:
            continue
        hits=[i for i,(u,b,t) in enumerate(ui) if t==s and (semantic(u) or heading(u)
              or u.get('control_type')=='Text') and area(clip(a,b))>=.85*area(a)]
        if len(hits)==1:
            fused.setdefault(hits[0],[]).append(name)
        elif not hits:
            static.append((e,a,s))
        else:
            gaps.add('ocr_ambiguous')
    counts=Counter(token(e.get('uid')) for e,a,s in ui)
    controls=[]
    details=[]
    headings=[]
    collapsed_count=0
    ready=(bool(viewport) and c.foreground is True and c.stable is True
           and c.busy is False and not gaps)
    for i,(e,a,s) in enumerate(ui+static):
        reg,why=region(e)
        private=sensitive(e)
        name='' if private else clean(e.get('name'))
        provenance=e['source']
        if not private and not name and len(fused.get(i,[]))==1:
            name=fused[i][0]
            provenance='ocr'
        ct=token(e.get('control_type')) or 'Unknown'
        if e['source']=='ocr':
            ct='Text'
        uid=token(e.get('uid'))
        interactive=semantic(e)
        valid_scope=s==c.active_scope and reg!='browser_chrome'
        eligible=bool(ready and valid_scope and interactive and not private and uid
            and counts[uid]==1 and e.get('enabled') is True and e.get('offscreen') is False
            and e.get('hit_verified') is True and name and provenance=='uia'
            and len(e.get('name',''))<=100 and e.get('control_type') not in ('Document','Pane'))
        ex=e.get('expanded')
        ex=ex if type(ex) is bool and e['source']=='uia' else None
        if valid_scope:
            if ex is False:
                collapsed_count+=1
            if heading(e) and name and name not in headings and len(headings)<4:
                headings.append(name)
        controls.append(PageControl(name,ct,*norm(a,desktop),region=reg,source=e['source'],
            interactive=interactive,is_password=e.get('is_password') is True,expanded=ex))
        details.append(dict(uid=uid,scope=s,group=token(e.get('group')),rect=a,region_basis=why,
            name_source=provenance,candidate=eligible,enabled=e.get('enabled') is True,
            private=private,selected=e.get('selected') if type(e.get('selected')) is bool else None,
            checked=e.get('checked') if type(e.get('checked')) is bool else None))
    meta=dict(version=2,space='virtual_desktop_1000',desktop=desktop,viewport=viewport,
              sequence=c.sequence,observations=tuple(details),gaps=tuple(sorted(gaps)),
              ready=ready,auth='unknown',scroll_known=False,active_scope=c.active_scope)
    summary=(f'visible={len(controls)} regions={",".join(sorted({r.region for r in controls}))} '
             f'collapsed_controls={collapsed_count} headings={len(headings)} '
             f'busy={c.busy} ready={ready} gaps={",".join(sorted(gaps)) or "none"}')
    return PageMap(url='',title='',document_id=(c.hwnd,doc,c.epoch),focused=c.foreground is True,
                   headings=tuple(headings),controls=tuple(controls),browser_id=c.browser_id,
                   summary=summary,meta=meta)

def resolve(pm,name,control_type,*,region=None,group=None):
    """Return a candidate index for a fresh UIA recheck. Never an action permit."""
    if not pm.meta.get('ready') or not clean(name) or name!=clean(name):
        return None
    matches=[]
    for i,(r,e) in enumerate(zip(pm.controls,pm.meta['observations'])):
        if e['scope']!=pm.meta['active_scope'] or r.region=='browser_chrome':
            continue
        if region and (r.region!=region or e['region_basis']=='document_default'):
            continue
        if group and e['group']!=group:
            continue
        if r.control_type==control_type and r.name==name:
            matches.append(i)
    if len(matches)==1 and pm.meta['observations'][matches[0]]['candidate']:
        return matches[0]
    return None
