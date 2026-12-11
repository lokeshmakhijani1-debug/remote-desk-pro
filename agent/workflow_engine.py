"""Consent-gated semantic workflows. Typed text and clipboard contents are never stored."""
from __future__ import annotations

import math
import json, os, re, sys, threading, time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
try:
    from adaptive_replay import resolve_target, wait_for_anchor, dismiss_known_popups, clear_input_and_verify, _uia_path_for_control, _configure_tesseract
except ModuleNotFoundError:
    from agent.adaptive_replay import resolve_target, wait_for_anchor, dismiss_known_popups, clear_input_and_verify, _uia_path_for_control, _configure_tesseract

_EMAIL=re.compile(r"(?i)[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}")
MAX_STEPS=10_000

def _enable_dpi_awareness()->bool:
    if os.name!="nt": return False
    try:
        import ctypes
        return bool(ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)))
    except Exception:
        try:
            import ctypes
            return ctypes.windll.shcore.SetProcessDpiAwareness(2)==0
        except Exception:return False

def _monitor_metadata(x=None,y=None):
    result={"monitor_index":0,"monitor_bounds":None,"monitor_resolution":None}
    if os.name!="nt":return result
    try:
        import win32api
        for i,item in enumerate(win32api.EnumDisplayMonitors()):
            b=list(win32api.GetMonitorInfo(item[0])["Monitor"])
            if x is None or y is None or b[0]<=x<b[2] and b[1]<=y<b[3]: result.update({"monitor_index":i,"monitor_bounds":b,"monitor_resolution":[b[2]-b[0],b[3]-b[1]]});break
    except Exception:pass
    return result

def workflow_directory()->Path:
    override=os.getenv("RDP_WORKFLOW_DIR")
    if override: return Path(override).expanduser()
    base=Path(os.getenv("APPDATA",str(Path.home())))/"RemoteDeskPro"
    return base/"workflows"

def _active_context()->dict[str,Any]:
    context={"window_title":"","process_name":"","application":"","window_bounds":None}
    if os.name!="nt": return context
    _enable_dpi_awareness()
    try:
        import win32gui,win32process,psutil
        hwnd=win32gui.GetForegroundWindow(); title=win32gui.GetWindowText(hwnd) or ""
        _,pid=win32process.GetWindowThreadProcessId(hwnd); name=psutil.Process(pid).name()
        bounds=win32gui.GetWindowRect(hwnd)
        app_name=Path(name).stem
        title_pattern=f".*{re.escape(app_name)}.*" if app_name.casefold() in title.casefold() else None
        context.update({"window_title":_EMAIL.sub("[redacted-email]",title[:180]),"title_regex":title_pattern,"process_name":name[:100],"executable":name[:100],"process_id":int(pid),"application":app_name[:80],"window_bounds":[int(v) for v in bounds],"window_state":"maximized" if win32gui.IsZoomed(hwnd) else "normal",**_monitor_metadata((bounds[0]+bounds[2])//2,(bounds[1]+bounds[3])//2)})
    except Exception: pass
    return context



def _browser_dom_anchor_at(x:int,y:int,window_bounds=None)->dict[str,Any]:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser=None
            for port in (9222,9223,9224,9225):
                try:browser=pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}",timeout=700);break
                except Exception:continue
            if not browser:return {}
            for page in [p for c in browser.contexts for p in c.pages]:
                try:
                    if not page.evaluate("()=>document.visibilityState==='visible' && document.hasFocus()"):continue
                    metrics=page.evaluate("()=>({sx:window.screenX,sy:window.screenY,dx:(window.outerWidth-window.innerWidth)/2,dy:window.outerHeight-window.innerHeight-(window.outerWidth-window.innerWidth)/2,dpr:window.devicePixelRatio||1})")
                    dpr=float(metrics.get("dpr",1))
                    point={"x":x/dpr-metrics["sx"]-metrics["dx"],"y":y/dpr-metrics["sy"]-metrics["dy"]}
                    item=page.evaluate("p=>{const e=document.elementFromPoint(p.x,p.y);if(!e)return null;const a=e.closest('button,a,input,textarea,select,[role]')||e;const id=a.id;const tag=a.tagName.toLowerCase();return {css:id?'#'+CSS.escape(id):tag,role:a.getAttribute('role')||'',aria:a.getAttribute('aria-label')||a.getAttribute('title')||'',text:(a.innerText||a.value||'').trim().slice(0,100),url:location.href}}",point)
                    if item and (item.get("css") or item.get("aria") or item.get("text")):return item
                except Exception:continue
    except Exception:pass
    return {}

def _browser_replay_action(anchor:dict[str,Any],action:str,timeout_ms:int=2500)->bool:
    dom=anchor.get("dom") if isinstance(anchor.get("dom"),dict) else anchor
    if not dom:return False
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser=None
            for port in (9222,9223,9224,9225):
                try:browser=pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}",timeout=700);break
                except Exception:continue
            if not browser:return False
            for page in [p for c in browser.contexts for p in c.pages]:
                try:
                    selector=dom.get("css")
                    loc=page.locator(selector).first if selector else page.get_by_role(dom.get("role"),name=dom.get("aria") or dom.get("text"),exact=True).first
                    loc.wait_for(state="visible",timeout=timeout_ms)
                    if action=="mouse_down":loc.click(timeout=timeout_ms)
                    elif action=="clear_input":loc.fill("",timeout=timeout_ms)
                    elif action=="mouse_move":loc.hover(timeout=timeout_ms)
                    return True
                except Exception:continue
    except Exception:pass
    return False

def _semantic_anchor_at(x: int, y: int) -> dict[str, Any]:
    """Capture nearby UIA label/role and optional OCR; never read input field values."""
    result: dict[str, Any] = {}
    if os.name == "nt":
        try:
            context=_active_context()
            if _browser_process_name(context.get("process_name")):
                dom=_browser_dom_anchor_at(x,y,context.get("window_bounds"))
                if dom:return {"dom":dom,"text":dom.get("text",""),"role":dom.get("role","")}
        except Exception:pass
        try:
            from pywinauto import Desktop
            candidates = []
            for window in Desktop(backend="uia").windows():
                for control in window.descendants():
                    try:
                        rect = control.rectangle()
                        if rect.left <= x <= rect.right and rect.top <= y <= rect.bottom:
                            name = str(control.window_text() or "").strip()
                            role = str(control.element_info.control_type or "").strip()
                            automation_id=str(getattr(control.element_info,"automation_id","") or "").strip()
                            if name or role or automation_id:
                                candidates.append((max(1,(rect.right-rect.left)*(rect.bottom-rect.top)),name,role,rect,automation_id,control))
                    except Exception:
                        continue
            if candidates:
                _, name, role, rect, automation_id, control = min(candidates,key=lambda item:item[0])
                if name and role.casefold() != "edit":
                    result["name"] = _EMAIL.sub("[redacted-email]",name[:100])
                if role:
                    result["role"] = role[:40]
                if automation_id:result["automation_id"]=automation_id[:128]
                path=_uia_path_for_control(control)
                if path:result["uia_path"]=path
                result["bounds"] = [int(rect.left),int(rect.top),int(rect.right),int(rect.bottom)]
        except Exception:
            pass
    # Restrict OCR to a click-adjacent crop and skip edit controls to avoid field values.
    if result.get("role","").casefold() != "edit":
        try:
            import pyautogui
            import pytesseract
            from pytesseract import Output
            left,top=max(0,x-260),max(0,y-100)
            image=pyautogui.screenshot(region=(left,top,520,200))
            data=pytesseract.image_to_data(image,output_type=Output.DICT)
            words=[]
            for i,token in enumerate(data.get("text",[])):
                token=str(token).strip()
                try: confidence=float(data["conf"][i])
                except (ValueError,TypeError): confidence=0
                if token and confidence>=55: words.append(token)
            text=_EMAIL.sub("[redacted-email]"," ".join(words))[:100]
            if text: result["text"]=text
        except Exception:
            pass
    return result


def _focused_control_anchor() -> dict[str, Any]:
    if os.name != "nt":
        return {}
    try:
        from pywinauto import Desktop
        control = Desktop(backend="uia").get_focus()
        info = control.element_info
        role = str(getattr(info, "control_type", "") or "")[:40]
        name = "" if role.casefold() == "edit" else str(control.window_text() or "").strip()[:100]
        anchor = {"role": role, "uia_path": _uia_path_for_control(control)}
        automation_id = str(getattr(info, "automation_id", "") or "").strip()
        if automation_id:
            anchor["automation_id"] = automation_id[:128]
        if name:
            anchor["name"] = _EMAIL.sub("[redacted-email]", name)
        rect = control.rectangle()
        anchor["bounds"] = [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)]
        return anchor
    except Exception:
        return {}


def _focused_input_state() -> dict[str, Any]:
    """Record focus/editability booleans only; never capture typed values."""
    if os.name != "nt":
        return {"focused":False,"editable":False,"password":False}
    try:
        from pywinauto import Desktop
        control=Desktop(backend="uia").get_focus()
        role=str(control.element_info.control_type or "")
        try:password=bool(control.element_info.is_password)
        except Exception:password=False
        return {"focused":True,"editable":role.casefold() in {"edit","document","combobox"},"password":password,"role":role[:40]}
    except Exception:
        return {"focused":False,"editable":False,"password":False}




def _browser_process_name(name:str)->bool:
    return Path(str(name or "")).name.casefold() in {"chrome.exe","msedge.exe","brave.exe","firefox.exe"}

def _verify_browser_condition(verification:dict[str,Any],timeout:float)->bool:
    selector=verification.get("selector") or verification.get("css")
    role=verification.get("role")
    if not selector and not role and verification.get("condition")!="networkidle":return False
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser=None
            for port in (9222,9223,9224,9225):
                try:browser=pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}",timeout=700);break
                except Exception:continue
            if not browser:return False
            for page in [p for c in browser.contexts for p in c.pages]:
                try:
                    if verification.get("condition")=="networkidle":
                        page.wait_for_load_state("networkidle",timeout=int(max(.1,min(timeout,120))*1000))
                        return True
                    locator = (page.locator(str(selector)).first if selector else
                               page.get_by_role(str(role), name=verification.get("name") or verification.get("aria"), exact=True).first)
                    locator.wait_for(state=str(verification.get("state","visible")),timeout=int(max(.1,min(timeout,120))*1000))
                    return True
                except Exception:continue
    except Exception:pass
    return False


class WorkflowRecorder:
    def __init__(self,root:Path|None=None,*,allow_text_recording:bool=False)->None:
        self.root=Path(root) if root else workflow_directory(); self._lock=threading.RLock()
        self.allow_text_recording=bool(allow_text_recording)
        self._enabled=False; self._steps:list[dict[str,Any]]=[]; self._last=0.0; self._last_move=0.0; self._last_move_xy=None
        self._screen={"width":0,"height":0}; self.last_saved:Path|None=None; self._pressed_keys:set[str]=set()
        self._context_cache={};self._context_cache_time=0.0;self._last_pointer_px=None
    @property
    def enabled(self)->bool:
        with self._lock: return self._enabled
    def set_enabled(self,enabled:bool)->Path|None:
        with self._lock:
            if enabled and not self._enabled:
                _enable_dpi_awareness()
                self._steps=[]; self._pressed_keys.clear(); self._last=time.monotonic();self._context_cache={};self._context_cache_time=0.0;self._last_pointer_px=None
                try:
                    import pyautogui
                    size=pyautogui.size(); self._screen={"width":int(size.width),"height":int(size.height)}
                except Exception: self._screen={"width":0,"height":0}
                self._enabled=True; return None
            if not enabled and self._enabled:
                self._enabled=False; return self._save_locked()
            return None
    def record_control(self,message:dict[str,Any])->None:
        event=message.get("event")
        if event not in {"mouse_down","mouse_move","key_down","key_up","mouse_scroll","text_input","clipboard_paste"}: return
        with self._lock:
            if not self._enabled or len(self._steps)>=MAX_STEPS: return
            now=time.monotonic()
            if event=="mouse_move":
                if now-self._last_move < 0.035: return
                point=(float(message.get("x",-1)),float(message.get("y",-1)))
                if not all(0<=v<=1 for v in point) or point==self._last_move_xy:return
                self._last_move=now; self._last_move_xy=point
            if event in {"text_input","clipboard_paste"}:
                if not self.allow_text_recording:return
                focus_state=_focused_input_state()
                if not focus_state.get("focused") or not focus_state.get("editable") or focus_state.get("password"):return
                value=message.get("text")
                if not isinstance(value,str) or not value or len(value)>4096:return
                if any(secret in value.casefold() for secret in ("password=","passwd=","token=","api_key=","authorization:")):return
            if event=="mouse_move" and now-self._context_cache_time<0.2:
                context=self._context_cache
            else:
                context=_active_context();self._context_cache=context;self._context_cache_time=now
            if self._steps and self._steps[-1].get("context")!=context and len(self._steps)<MAX_STEPS:
                self._steps.append({"action":"checkpoint","delay_ms":0,"context":context,"target":{"tier_order":["uia","dom","ocr","template","coords"]},"verification":{"mode":"none"}})
            step={"action":event,"delay_ms":min(30000,max(0,round((now-self._last)*1000))),"context":context}
            self._last=now
            if event in {"mouse_down","mouse_move"}:
                x,y=message.get("x"),message.get("y")
                if not isinstance(x,(int,float)) or not isinstance(y,(int,float)) or not(0<=float(x)<=1 and 0<=float(y)<=1): return
                mode="screen"
                bounds=context.get("window_bounds")
                monitor_bounds=context.get("monitor_bounds")
                if isinstance(monitor_bounds,list) and len(monitor_bounds)==4:
                    ml,mt,mr,mb=monitor_bounds
                    px=ml+float(x)*(mr-ml);py=mt+float(y)*(mb-mt)
                else:
                    px=float(x)*self._screen["width"];py=float(y)*self._screen["height"]
                if isinstance(bounds,list) and len(bounds)==4 and self._screen["width"]>0 and self._screen["height"]>0:
                    if right>left and bottom>top and left<=px<=right and top<=py<=bottom:
                        x=(px-left)/(right-left); y=(py-top)/(bottom-top); mode="window"
                step.update({"x":round(float(x),6),"y":round(float(y),6),"coordinate_mode":mode})
                self._last_pointer_px=(round(float(message.get("x",0))*self._screen["width"]),round(float(message.get("y",0))*self._screen["height"]))
                if event=="mouse_down": step["button"]={0:"left",1:"middle",2:"right"}.get(message.get("button"),"left")
                if self._screen["width"] and self._screen["height"]:
                    anchor=_semantic_anchor_at(round(float(message.get("x",0))*self._screen["width"]),
                                               round(float(message.get("y",0))*self._screen["height"]))
                    if anchor:
                        step["anchor"]=anchor
            elif event in {"key_down","key_up"}:
                key=str(message.get("key",""))[:32]
                if not key:return
                normalized=key.casefold()
                if event=="key_down":
                    if normalized in {"ctrl","control","alt","shift","win"}:
                        self._pressed_keys.add("ctrl" if normalized=="control" else normalized)
                    elif normalized=="a" and "ctrl" in self._pressed_keys:
                        step["action"]="clear_input"
                else:
                    if normalized in {"ctrl","control","alt","shift","win"}:
                        self._pressed_keys.discard("ctrl" if normalized=="control" else normalized)
                # Printable keys are deliberately not persisted; Ctrl+A becomes a safe clear action.
                if len(key)>1 or normalized in {"ctrl","control","alt","shift","win"}:
                    step["key"]=key
                step["input_state"]=_focused_input_state()
            elif event in {"text_input","clipboard_paste"}:
                step.update({"action":"paste_text" if event=="clipboard_paste" else "type_text","text":value})
            else:
                dx,dy=message.get("deltaX",0),message.get("deltaY",0)
                if not isinstance(dx,(int,float)) or not isinstance(dy,(int,float)):return
                step.update({"delta_x":max(-2400,min(2400,float(dx))),"delta_y":max(-2400,min(2400,float(dy)))})
                if isinstance(message.get("x"),(int,float)) and isinstance(message.get("y"),(int,float)):
                    step.update({"x":max(0.0,min(1.0,float(message["x"]))),"y":max(0.0,min(1.0,float(message["y"])))})
            step["monitor"]={k:context.get(k) for k in ("monitor_index","monitor_bounds","monitor_resolution") if k in context}
            step["target"]={"tier_order":["uia","dom","ocr","template","coords"],"anchor":step.get("anchor",{}),"x":step.get("x"),"y":step.get("y"),"monitor":step["monitor"],"window_bounds":context.get("window_bounds"),"window_state":context.get("window_state")}
            verify_anchor = step.get("anchor", {})
            if step.get("action") in {"clear_input", "type_text", "paste_text", "key_down", "key_up"}:
                verify_anchor = _focused_control_anchor() or verify_anchor
                if verify_anchor:
                    step["anchor"] = verify_anchor
            action_needs_verification = step.get("action") in {"mouse_down", "clear_input", "type_text", "paste_text"}
            if step.get("action") in {"key_down", "key_up"}:
                action_needs_verification = str(step.get("key", "")).casefold() not in {"ctrl", "control", "alt", "shift", "win"}
            if action_needs_verification:
                if verify_anchor.get("dom") and (verify_anchor["dom"].get("css") or verify_anchor["dom"].get("role")):
                    dom = verify_anchor["dom"]
                    step["verification"] = {"mode":"dom", "selector":dom.get("css"), "role":dom.get("role"),
                                             "name":dom.get("aria") or dom.get("text"), "timeout_seconds":5}
                elif verify_anchor.get("uia_path") or verify_anchor.get("automation_id") or verify_anchor.get("name"):
                    step["verification"] = {"mode":"uia", "anchor":verify_anchor, "timeout_seconds":5}
                else:
                    px, py = self._last_pointer_px or (self._screen["width"]//2, self._screen["height"]//2)
                    region = [max(0,int(px)-80), max(0,int(py)-60), 160, 120]
                    step["verification"] = {"mode":"screen_changed", "region":region, "timeout_seconds":3}
            else:
                step["verification"]={"mode":"none","timeout_seconds":10}
            if isinstance(step.get("target"), dict) and step.get("anchor"):
                step["target"]["anchor"] = step["anchor"]
            self._steps.append(step)
    def _save_locked(self)->Path|None:
        if not self._steps:return None
        self.root.mkdir(parents=True,exist_ok=True); stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target=self.root/f"workflow_{stamp}.json"
        payload={"schema_version":2,"created_at":datetime.now(timezone.utc).isoformat(),"coordinate_space":"normalized_0_to_1","recorded_screen":self._screen,"step_count":len(self._steps),"steps":self._steps,"name":"Untitled workflow","tags":[],"notes":"","is_public":False,"privacy":{"typed_text_recorded":self.allow_text_recording,"clipboard_recorded":self.allow_text_recording,"local_only":True}}
        temporary=target.with_suffix(".json.tmp"); temporary.write_text(json.dumps(payload,indent=2,ensure_ascii=False),encoding="utf-8")
        os.replace(temporary,target); self.last_saved=target; self._steps=[]; return target

class WorkflowReplayEngine:
    def __init__(self,root:Path|None=None)->None:self.root=Path(root) if root else workflow_directory()
    def latest(self)->Path|None:
        files=sorted(self.root.glob("workflow_*.json"),key=lambda p:p.stat().st_mtime,reverse=True)
        return files[0] if files else None
    @staticmethod
    def _focus_process(name:str,*,process_id:int|None=None,executable:str|None=None,title_regex:str|None=None,window_state:str|None=None):
        if os.name!="nt" or not (name or executable or process_id or title_regex):return None
        try:
            import psutil,win32gui,win32process,win32con
            _enable_dpi_awareness();matches=[];pattern=re.compile(title_regex,re.I) if title_regex else None
            def visit(hwnd:int,_:Any)->bool:
                if not win32gui.IsWindowVisible(hwnd):return True
                _,pid=win32process.GetWindowThreadProcessId(hwnd)
                try:
                    proc=psutil.Process(pid);proc_name=proc.name();title=win32gui.GetWindowText(hwnd) or ""
                    identity=(process_id is not None and pid==int(process_id)) or (executable and proc_name.casefold()==str(executable).casefold()) or (name and proc_name.casefold()==name.casefold())
                    if identity and (not pattern or pattern.search(title)):matches.append(hwnd)
                except Exception:pass
                return True
            win32gui.EnumWindows(visit,None)
            if matches:
                command=win32con.SW_MAXIMIZE if window_state==maximized else win32con.SW_RESTORE
                win32gui.ShowWindow(matches[0],command);win32gui.SetForegroundWindow(matches[0]);return tuple(win32gui.GetWindowRect(matches[0]))
        except Exception:pass
        return None
    def replay(self,path:Path|None=None,*,dry_run:bool=False,
               popup_handler=None,readiness_waiter=None,uia_resolver=None,ocr_resolver=None,
               cancel_event=None,allow_text_replay:bool=False,humanize:bool=False,human_intervention_hook=None,checkpoint_path:Path|None=None)->dict[str,Any]:
        target=Path(path) if path else self.latest()
        if target is None or not target.is_file():
            raise FileNotFoundError("No saved workflow was found.")
        data=json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data,dict) or data.get("schema_version") not in {1,2} or data.get("coordinate_space")!="normalized_0_to_1":
            raise ValueError("Unsupported workflow schema.")
        steps=data.get("steps")
        if not isinstance(steps,list) or len(steps)>MAX_STEPS:
            raise ValueError("Workflow step count is invalid.")
        if dry_run:
            return {"steps":len(steps),"executed":0,"dry_run":True,"warnings":[],"adaptations":[],"cancelled":False}
        import pyautogui
        pyautogui.FAILSAFE=True
        width,height=pyautogui.size()
        executed=0
        warnings=[]
        adaptations=[]
        popup_events=0
        pressed_keys=set()
        cancelled=False
        key_aliases={"control":"ctrl","escape":"esc","return":"enter","spacebar":"space","page_up":"pageup","page_down":"pagedown","windows":"win"}
        try:
            for index,step in enumerate(steps):
                if cancel_event is not None and cancel_event.is_set():
                    cancelled=True
                    break
                if not isinstance(step,dict):
                    warnings.append(f"Invalid workflow step at index {index+1}")
                    continue
                step=dict(step)
                target_spec=step.get("target") if isinstance(step.get("target"),dict) else {}
                for field in ("x","y","anchor","coordinate_mode","monitor"):
                    if field not in step and field in target_spec:step[field]=target_spec[field]
                if target_spec.get("dom") and not step.get("anchor"):step["anchor"]={"dom":target_spec["dom"]}
                verification=step.get("verification") if isinstance(step.get("verification"),dict) else {}
                verification_mode=verification.get("mode","none")
                screen_before=None
                if step.get("wait_for"):
                    waiter=readiness_waiter or wait_for_anchor
                    if not waiter(step["wait_for"],float(step.get("wait_timeout_seconds",15))):
                        warnings.append(f"Readiness condition timed out at step {index+1}")
                        continue
                else:
                    delay=max(0,min(30000,int(step.get("delay_ms",0))))/1000
                    if cancel_event is not None:
                        if cancel_event.wait(delay):
                            cancelled=True
                            break
                    elif delay:
                        time.sleep(delay)
                if cancel_event is not None and cancel_event.is_set():
                    cancelled=True
                    break
                if dismiss_known_popups(popup_handler):
                    popup_events+=1
                if verification_mode=="screen_changed":
                    try:
                        import hashlib
                        region=verification.get("region")
                        screen_before=hashlib.sha256(pyautogui.screenshot(region=tuple(region) if region else None).tobytes()).hexdigest()
                    except Exception:screen_before=None
                context=step.get("context") if isinstance(step.get("context"),dict) else {}
                process=str(context.get("process_name",""))[:100]
                bounds=self._focus_process(process,process_id=context.get("process_id"),executable=context.get("executable"),title_regex=context.get("title_regex"),window_state=context.get("window_state")) if process or context.get("process_id") else None
                if process and bounds is None:
                    warning=f"Target application not found: {process}"
                    if warning not in warnings:
                        warnings.append(warning)
                action=step.get("action")
                if action=="checkpoint":
                    executed+=1
                    continue
                if action=="mouse_down":
                    resolved=resolve_target(step,(width,height),bounds,uia_resolver=uia_resolver,ocr_resolver=ocr_resolver,monitor_bounds=(step.get("monitor") or context).get("monitor_bounds"))
                    button=step.get("button","left")
                    if button not in {"left","middle","right"}:
                        warnings.append(f"Unsupported mouse button at step {index+1}")
                        continue
                    if humanize:
                        sx,sy=pyautogui.position()
                        for n in range(1,9):
                            t=n/8
                            pyautogui.moveTo(round(sx+(resolved["x"]-sx)*t),round(sy+(resolved["y"]-sy)*t))
                            time.sleep(.004)
                        time.sleep(.02)
                    pyautogui.click(resolved["x"],resolved["y"],button=button)
                    adaptations.append({"step":index+1,"strategy":resolved["strategy"],"attempts":resolved["attempts"]})
                elif action=="clear_input":
                    resolved=resolve_target(step,(width,height),bounds,uia_resolver=uia_resolver,ocr_resolver=ocr_resolver,monitor_bounds=(step.get("monitor") or context).get("monitor_bounds"))
                    pyautogui.click(resolved["x"],resolved["y"])
                    focused=clear_input_and_verify(None,lambda: pyautogui.hotkey("ctrl","a"))
                    if not focused:
                        warnings.append(f"Input focus could not be verified at step {index+1}")
                    adaptations.append({"step":index+1,"strategy":resolved["strategy"],"input_focus_verified":focused})
                elif action in {"type_text","paste_text"}:
                    if not allow_text_replay:
                        warnings.append(f"Text replay disabled by privacy policy at step {index+1}")
                        continue
                    value=step.get("text")
                    if not isinstance(value,str) or len(value)>4096:
                        warnings.append(f"Invalid text payload at step {index+1}")
                        continue
                    if action=="type_text":pyautogui.write(value,interval=0.01 if humanize else 0)
                    else:
                        try:
                            import pyperclip
                            previous=pyperclip.paste()
                            pyperclip.copy(value);pyautogui.hotkey("ctrl","v");time.sleep(.08)
                            pyperclip.copy(previous)
                        except Exception:
                            warnings.append(f"Clipboard paste unavailable at step {index+1}")
                            continue
                elif action in {"key_down","key_up"}:
                    raw_key=str(step.get("key",""))[:32].casefold()
                    key=key_aliases.get(raw_key,raw_key)
                    allowed=set(getattr(pyautogui,"KEYBOARD_KEYS",()))
                    if not key or (len(key)!=1 and key not in allowed):
                        warnings.append(f"Unsupported keyboard event at step {index+1}")
                        continue
                    if action=="key_down":
                        if key not in pressed_keys:
                            pyautogui.keyDown(key)
                            pressed_keys.add(key)
                    elif key in pressed_keys:
                        pyautogui.keyUp(key)
                        pressed_keys.discard(key)
                elif action=="mouse_move":
                    resolved=resolve_target(step,(width,height),bounds,uia_resolver=uia_resolver,ocr_resolver=ocr_resolver,monitor_bounds=(step.get("monitor") or context).get("monitor_bounds"))
                    if humanize:
                        sx,sy=pyautogui.position()
                        for n in range(1,9):
                            t=n/8
                            pyautogui.moveTo(round(sx+(resolved["x"]-sx)*t),round(sy+(resolved["y"]-sy)*t))
                            time.sleep(.004)
                    else:pyautogui.moveTo(resolved["x"],resolved["y"])
                    adaptations.append({"step":index+1,"strategy":resolved["strategy"],"attempts":resolved["attempts"]})
                elif action=="mouse_scroll":
                    if "x" in step and "y" in step:
                        resolved=resolve_target(step,(width,height),bounds,uia_resolver=uia_resolver,ocr_resolver=ocr_resolver,monitor_bounds=(step.get("monitor") or context).get("monitor_bounds"))
                        pyautogui.moveTo(resolved["x"],resolved["y"])
                        adaptations.append({"step":index+1,"strategy":resolved["strategy"],"attempts":resolved["attempts"]})
                    dx=float(step.get("delta_x",0))
                    dy=float(step.get("delta_y",0))
                    if not math.isfinite(dx) or not math.isfinite(dy) or abs(dx)>2400 or abs(dy)>2400:
                        warnings.append(f"Invalid scroll delta at step {index+1}")
                        continue
                    if dy:
                        if os.name=="nt" and int(dy)%120:
                            import ctypes
                            ctypes.windll.user32.mouse_event(0x0800,0,0,ctypes.c_ulong(int(dy)).value,0)
                        else:pyautogui.scroll(int(dy/120))
                    if dx and os.name=="nt":
                        import ctypes
                        ctypes.windll.user32.mouse_event(0x01000,0,0,ctypes.c_ulong(int(dx)).value,0)
                else:
                    warnings.append(f"Unsupported workflow action at step {index+1}: {str(action)[:40]}")
                    continue
                verification=step.get("verification") if isinstance(step.get("verification"),dict) else {}
                mode=verification.get("mode","none")
                verified=True
                if mode=="screen_changed":
                    try:
                        import hashlib
                        region=verification.get("region")
                        screen_after=hashlib.sha256(pyautogui.screenshot(region=tuple(region) if region else None).tobytes()).hexdigest()
                        verified=screen_before is not None and screen_after!=screen_before
                    except Exception:verified=False
                elif mode=="uia":
                    verified=wait_for_anchor(verification.get("anchor",{}),float(verification.get("timeout_seconds",10)),uia_resolver=uia_resolver,ocr_resolver=ocr_resolver)
                elif mode=="dom":
                    verified=_verify_browser_condition(verification,float(verification.get("timeout_seconds",10)))
                if not verified:
                    for _retry in range(2):
                        if mode=="dom":verified=_verify_browser_condition(verification,float(verification.get("retry_timeout_seconds",3)))
                        elif mode=="uia":verified=wait_for_anchor(verification.get("anchor",{}),float(verification.get("retry_timeout_seconds",3)),uia_resolver=uia_resolver,ocr_resolver=ocr_resolver)
                        elif mode=="screen_changed":
                            time.sleep(.15)
                            try:
                                import hashlib
                                region=verification.get("region")
                                current=hashlib.sha256(pyautogui.screenshot(region=tuple(region) if region else None).tobytes()).hexdigest()
                                verified=screen_before is not None and current!=screen_before
                            except Exception:verified=False
                        if verified:break
                    if not verified:
                        warnings.append(f"Verification failed after 2 retries at step {index+1}; replay paused")
                        checkpoint={"workflow":str(target),"step_index":index,"executed":executed,"timestamp":datetime.now(timezone.utc).isoformat()}
                        cp=Path(checkpoint_path) if checkpoint_path else self.root/"workflow_checkpoint.json"
                        try:
                            cp.parent.mkdir(parents=True,exist_ok=True)
                            cp.write_text(json.dumps(checkpoint,indent=2),encoding="utf-8")
                        except Exception as exc:warnings.append(f"Checkpoint save failed: {exc}")
                        if human_intervention_hook:
                            try:human_intervention_hook(checkpoint,warnings[-1])
                            except Exception as exc:warnings.append(f"Human intervention hook failed: {exc}")
                        break
                executed+=1
        finally:
            for key in tuple(pressed_keys):
                try:
                    pyautogui.keyUp(key)
                except Exception:
                    warnings.append(f"Unable to release replay key: {key}")
                pressed_keys.discard(key)
        return {"steps":len(steps),"executed":executed,"dry_run":False,"warnings":warnings,
                "adaptations":adaptations,"popup_events_handled":popup_events,"cancelled":cancelled}


def annotate_workflow(path: Path, name: str, tags: list[str] | None = None, notes: str = "") -> Path:
    """Name and annotate a locally saved workflow without publishing or uploading it."""
    root = workflow_directory().resolve()
    target = Path(path).expanduser().resolve()
    if target.parent != root or target.suffix.lower() != ".json" or not target.is_file():
        raise ValueError("Workflow must be an existing file in the local workflow directory.")
    clean_name = " ".join(str(name).split())[:80]
    if not clean_name:
        raise ValueError("Workflow name is required.")
    clean_tags = []
    for tag in tags or []:
        value = " ".join(str(tag).split())[:32]
        if value and value.casefold() not in {item.casefold() for item in clean_tags}:
            clean_tags.append(value)
        if len(clean_tags) == 12:
            break
    clean_notes = str(notes or "").strip()[:1200]
    data = json.loads(target.read_text(encoding="utf-8"))
    if data.get("schema_version") not in {1,2} or not isinstance(data.get("steps"), list):
        raise ValueError("Unsupported workflow document.")
    data.update({"name": clean_name, "tags": clean_tags, "notes": clean_notes,
                 "is_public": False, "updated_at": datetime.now(timezone.utc).isoformat()})
    safe_stem = re.sub(r"[^0-9A-Za-z_-]+", "-", clean_name).strip("-_").lower()[:48] or "workflow"
    destination = root / f"{safe_stem}_{target.stem.rsplit('_', 1)[-1]}.json"
    temporary = destination.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, destination)
    if target != destination:
        target.unlink(missing_ok=True)
    return destination


def list_workflows(root: Path | None = None) -> list[Path]:
    """Return local workflow history, newest first; community workflows are not included."""
    directory = Path(root) if root else workflow_directory()
    if not directory.exists():
        return []
    return sorted((p for p in directory.glob("*.json") if p.is_file()),
                  key=lambda p: p.stat().st_mtime, reverse=True)


def convert_session_recording_to_workflow(filename: str, recordings_folder: Path | None = None,
                                          workflow_root: Path | None = None,
                                          name: str | None = None) -> Path:
    """Convert an MP4 plus its consented replay-safe control-event sidecar into workflow JSON.

    MP4 pixels alone cannot establish reliable mouse/keyboard semantics; a matching sidecar is required.
    """
    import hashlib
    import re
    try:
        from session_recorder import RECORDING_DIR, _recording_target, list_recordings
    except ModuleNotFoundError:
        from agent.session_recorder import RECORDING_DIR, _recording_target, list_recordings
    root = Path(recordings_folder or RECORDING_DIR).expanduser().resolve()
    if not re.fullmatch(r"session_[A-Za-z0-9_.-]+\.mp4", str(filename or "")):
        raise ValueError("Invalid recording filename")
    _, video = _recording_target(filename, root)
    if not video.is_file() or video.is_symlink():
        raise FileNotFoundError("Completed MP4 recording was not found")
    if filename not in {row["filename"] for row in list_recordings(root)}:
        raise ValueError("Recording has not been finalized")
    sidecar = video.with_suffix(".events.jsonl")
    if sidecar.is_symlink() or not sidecar.is_file():
        raise ValueError("Video-only recording has no control-event sidecar and cannot be converted reliably")
    if sidecar.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Recording event sidecar exceeds the conversion limit")
    steps = []
    previous_ms = 0
    last_pointer = None
    allowed = {"mouse_down", "key_down", "key_up", "mouse_scroll", "clear_input"}
    for line in sidecar.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        if len(steps) >= MAX_STEPS:
            raise ValueError("Recording contains too many workflow events")
        event = json.loads(line)
        if not isinstance(event, dict) or event.get("event") not in allowed:
            continue
        elapsed = event.get("elapsed_ms")
        if type(elapsed) is not int or elapsed < previous_ms:
            raise ValueError("Recording event timeline is invalid")
        action = event["event"]
        step = {"action": action, "delay_ms": min(30000, elapsed - previous_ms)}
        previous_ms = elapsed
        if action == "mouse_down":
            x, y = event.get("x"), event.get("y")
            if not isinstance(x, (int, float)) or not isinstance(y, (int, float)) or not (0 <= x <= 1 and 0 <= y <= 1):
                raise ValueError("Recording contains invalid pointer coordinates")
            last_pointer = (round(float(x), 6), round(float(y), 6))
            step.update({"x": last_pointer[0], "y": last_pointer[1],
                         "coordinate_mode": "screen", "button": event.get("button", "left")})
        elif action in {"key_down", "key_up"}:
            key = event.get("key")
            if key not in {"ctrl", "alt", "shift", "win", "enter", "tab", "esc", "backspace",
                           "delete", "up", "down", "left", "right", "home", "end",
                           "pageup", "pagedown", "space"}:
                raise ValueError("Recording contains a non-replayable key")
            step["key"] = key
        elif action == "mouse_scroll":
            dx, dy = event.get("delta_x", 0), event.get("delta_y", 0)
            if not isinstance(dx, (int, float)) or not isinstance(dy, (int, float)):
                raise ValueError("Recording contains invalid scroll values")
            step.update({"delta_x": max(-2400, min(2400, float(dx))),
                         "delta_y": max(-2400, min(2400, float(dy)))})
            if "x" in event and "y" in event:
                last_pointer = (float(event["x"]), float(event["y"]))
                step.update({"x": last_pointer[0], "y": last_pointer[1]})
            elif last_pointer:
                step.update({"x": last_pointer[0], "y": last_pointer[1]})
        elif action == "clear_input":
            if "x" in event and "y" in event:
                last_pointer = (float(event["x"]), float(event["y"]))
            if not last_pointer:
                raise ValueError("clear_input event is missing focus coordinates")
            step.update({"x": last_pointer[0], "y": last_pointer[1], "coordinate_mode": "screen"})
        steps.append(step)
    if not steps:
        raise ValueError("No replayable control events were captured for this recording")
    digest = hashlib.sha256()
    with video.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    root_out = Path(workflow_root) if workflow_root else workflow_directory()
    root_out.mkdir(parents=True, exist_ok=True)
    safe_name = " ".join(str(name or f"Recording {video.stem}").split())[:80] or "Recorded workflow"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = root_out / f"workflow_{stamp}.json"
    payload = {
        "schema_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
        "name": safe_name, "tags": ["recording-conversion"], "notes": "",
        "coordinate_space": "normalized_0_to_1", "recorded_screen": {"width": 0, "height": 0},
        "step_count": len(steps), "steps": steps, "is_public": False,
        "privacy": {"typed_text_recorded": False, "clipboard_recorded": False, "local_only": True},
        "source_recording": {"filename": filename, "sha256": digest.hexdigest()}
    }
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, target)
    return target
