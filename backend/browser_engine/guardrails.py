"""Defensive integration primitives. No JS evaluation or action dispatch."""
from __future__ import annotations
from dataclasses import dataclass
from threading import Lock
from urllib.parse import urlsplit
from time import monotonic
import json, re, secrets
import requests
from .models import BrowserSafetyError as Denied

def require(ok):
    if not ok:
        raise Denied('Binding or policy check failed')

def verify_policy(env, *, session, origin, port, mutation):
    # Strict subset of serialized HTTPS DNS origins, fail closed on unsupported forms.
    require(isinstance(session,str) and re.fullmatch(r'[A-Za-z0-9-]{1,128}',session))
    require(type(port) is int and 1<=port<=65535)
    require(isinstance(origin,str) and len(origin)<=300 and
            re.fullmatch(r'https://[a-z0-9.-]+(?::[1-9][0-9]{0,4})?',origin))
    u=urlsplit(origin)
    try:
        p=u.port
    except ValueError as exc:
        raise Denied('Invalid origin') from exc
    require(p!=443 and len(u.hostname)<=253 and all(
        re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',x)
        for x in u.hostname.split('.')))
    require(env.get('FLUX_CDP_SESSION')==session and env.get('FLUX_CDP_ORIGIN')==origin)
    require(env.get('FLUX_CDP_PORT',str(port))==str(port))
    if mutation:
        require(env.get('FLUX_CDP_ACTIONS')=='1' and env.get('FLUX_CDP_READONLY','0')=='0')

def frame_identity(frame):
    url=frame['url']
    fragment=frame.get('urlFragment','')
    require(all(isinstance(v,str) and v for v in (url,frame['id'],frame['loaderId'])))
    require('#' not in url and isinstance(fragment,str) and (not fragment or fragment.startswith('#')))
    return frame['id'],frame['loaderId'],url+fragment

def remaining(deadline):
    left=deadline-monotonic()
    if left<=0:
        raise TimeoutError('CDP budget exhausted')
    return left

def metadata(port,path,deadline,*,session_factory=requests.Session):
    """Use in an expendable worker only. Requests timeouts are not wall-clock limits."""
    require(type(port) is int and 1<=port<=65535 and path in ('list','version'))
    with session_factory() as session:
        session.trust_env=False
        with session.get(f'http://127.0.0.1:{port}/json/{path}',allow_redirects=False,
                         stream=True,headers={'Accept-Encoding':'identity'},
                         timeout=remaining(deadline)) as res:
            require(res.status_code==200 and res.headers.get('Content-Encoding','identity').lower()=='identity')
            data=bytearray()
            for part in res.iter_content(8192):
                remaining(deadline)
                require(len(data)+len(part)<=262144)
                data.extend(part)
    result=json.loads(data.decode('utf-8'))
    require(isinstance(result,list if path=='list' else dict))
    remaining(deadline)
    return result

@dataclass(frozen=True)
class Binding:
    # Created by the trusted adapter. Store opaque local ids, never page-provided text.
    session: str
    origin: str
    port: int
    hwnd: int
    process_start: int
    pid: int
    target: str
    frame: str
    loader: str
    href: str
    context: str
    generation: int
    scope: str
    node: str
    form: str
    approval: str

class OneShot:
    """Single shared session gate. Keep one per session for its entire lifetime.
    An unresolved attempt permanently closes this instance until trusted reconciliation.
    """
    def __init__(self):
        self._lock=Lock()
        self._issued={}
        self._pending=False
        self._generation=-1

    def invalidate(self,generation):
        with self._lock:
            require(type(generation) is int and generation>self._generation)
            self._issued.clear()
            self._generation=generation

    def issue(self,binding,op):
        with self._lock:
            require(not self._pending and op in ('activate','fill','select','focus'))
            require(binding.generation==self._generation and self._generation>=0)
            require(all(type(x) is int and x>0 for x in
                        (binding.pid,binding.hwnd,binding.process_start,binding.port)))
            require(all(isinstance(x,str) and x and len(x)<=4096 for x in
                        (binding.session,binding.origin,binding.target,binding.frame,binding.loader,
                         binding.href,binding.context,binding.scope,binding.node,binding.form,binding.approval)))
            require(binding.href.startswith(binding.origin+'/') and len(self._issued)<40)
            ref=secrets.token_hex(16)
            self._issued[ref]=(binding,op,monotonic()+5)
            return ref

    def reserve(self,ref,op,live,env,guard):
        # Call at final writer boundary. guard is a pure, non-reentrant local predicate.
        with self._lock:
            require(not self._pending and type(ref) is str)
            item=self._issued.get(ref)
            self._issued.clear()
            require(item and item[0]==live and item[1]==op)
            require(guard() is True)
            verify_policy(env,session=live.session,origin=live.origin,port=live.port,mutation=True)
            require(monotonic()<item[2])
            self._pending=True
            return live

    def reconcile(self,*,trusted_terminal_evidence):
        # Only the local controller may make this call. Untrusted page text is insufficient.
        with self._lock:
            require(self._pending and trusted_terminal_evidence is True)
            self._generation+=1
            self._pending=False
