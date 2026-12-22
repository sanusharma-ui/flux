"""Perception hints. None of these functions confers permission to act."""
from __future__ import annotations
from dataclasses import dataclass
from .normal_v2 import clip,rect

def propose_band(group,viewport,*,n,links,rows,columns,sticky=False,at_end=False):
    """A group is a clipped UIA container or a cluster, never one control.
    rows/columns count distinct baseline/left-edge clusters of its visible items.
    """
    v=rect(viewport)
    g=clip(rect(group),v)
    if not g or n<3 or not 0<=links<=n:
        return None
    x,y,r,b=v
    w,h=r-x,b-y
    l,t,rr,bb=g
    wide=(rr-l)/w>=.55 and (bb-t)/h<=.22 and rows<=2 and columns>=3
    if wide and (t-y)/h<=.07 and sticky:
        return 'header'
    if wide and (b-bb)/h<=.07 and at_end and not sticky:
        return 'footer'
    side=min(l-x,r-rr)/w<=.07 and (rr-l)/w<=.40 and (bb-t)/h>=.35
    if side and rows>=3 and columns<=2:
        if links/n>=.6:
            return 'nav'
        if sticky and links/n<=.25:
            return 'aside'
    return None

@dataclass(frozen=True)
class Sample:
    sequence: int
    time_ms: int
    context: tuple   # hwnd, process start, document, epoch, popup stack, scroll version
    signature: tuple # scope anchors + role/uid/name/row + geometry of relevant target
    busy: bool
    complete: bool

def settled(previous,current,now_ms):
    return bool(previous and current and previous.context and previous.signature
        and previous.sequence<current.sequence
        and previous.context==current.context and previous.signature==current.signature
        and 80<=current.time_ms-previous.time_ms<=350 and 0<=now_ms-current.time_ms<=150
        and current.busy is False and previous.busy is False
        and current.complete is True and previous.complete is True)

def surface(*,stable,identity_group,protected_input,editable_main,selected_navigation,
            repeated_shell,credential_metadata=''):
    """Use structural features from one active scope only. Never infer login success."""
    if not stable:
        return 'unknown'
    gate=identity_group and protected_input
    shell=editable_main and selected_navigation and repeated_shell
    if gate and shell:
        return 'mixed'
    if gate:
        return {'current-password':'login_like','new-password':'new_secret_like'}.get(
            credential_metadata,'credential_form_like')
    return 'workspace_like' if shell else 'unknown'
