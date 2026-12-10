"""Consent-gated semantic workflows. Typed text and clipboard contents are never stored."""
from __future__ import annotations

import math
import logging
import csv, io
import json, os, re, sys, threading, time, uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
try:
    from adaptive_replay import resolve_target, wait_for_anchor, wait_for_target_stability, dismiss_known_popups, clear_input_and_verify, detect_human_intervention, dismiss_common_popups
except ModuleNotFoundError:
    from agent.adaptive_replay import resolve_target, wait_for_anchor, wait_for_target_stability, dismiss_known_popups, clear_input_and_verify, detect_human_intervention, dismiss_common_popups

_EMAIL=re.compile(r"(?i)[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}")
MAX_STEPS=10_000
log = logging.getLogger("remote-desk-agent.workflow")

def workflow_directory()->Path:
    override=os.getenv("RDP_WORKFLOW_DIR")
    if override: return Path(override).expanduser()
    base=Path(os.getenv("APPDATA",str(Path.home())))/"RemoteDeskPro"
    return base/"workflows"

def _active_context()->dict[str,Any]:
    context={"window_title":"","process_name":"","application":"","window_bounds":None}
    if os.name!="nt": return context
    try:
        import win32gui,win32process,psutil
        hwnd=win32gui.GetForegroundWindow(); title=win32gui.GetWindowText(hwnd) or ""
        _,pid=win32process.GetWindowThreadProcessId(hwnd); name=psutil.Process(pid).name()
        bounds=win32gui.GetWindowRect(hwnd)
        context.update({"window_title":_EMAIL.sub("[redacted-email]",title[:180]),"process_name":name[:100],"application":Path(name).stem[:80],"window_bounds":[int(v) for v in bounds]})
    except Exception: pass
    return context


def _semantic_anchor_at(x: int, y: int) -> dict[str, Any]:
    """Capture nearby UIA label/role and optional OCR; never read input field values."""
    result: dict[str, Any] = {}
    if os.name == "nt":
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
                            if name or role:
                                candidates.append((max(1,(rect.right-rect.left)*(rect.bottom-rect.top)),name,role,rect))
                    except Exception:
                        continue
            if candidates:
                _, name, role, rect = min(candidates,key=lambda item:item[0])
                if name and role.casefold() != "edit":
                    result["name"] = _EMAIL.sub("[redacted-email]",name[:100])
                if role:
                    result["role"] = role[:40]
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


def _focused_input_state() -> dict[str, Any]:
    """Record focus/editability booleans only; never capture typed values."""
    if os.name != "nt":
        return {"focused":False,"editable":False}
    try:
        from pywinauto import Desktop
        control=Desktop(backend="uia").get_focus()
        role=str(control.element_info.control_type or "")
        return {"focused":True,"editable":role.casefold() in {"edit","document","combobox"},"role":role[:40]}
    except Exception:
        return {"focused":False,"editable":False}


class WorkflowRecorder:
    def __init__(self,root:Path|None=None)->None:
        self.root=Path(root) if root else workflow_directory(); self._lock=threading.RLock()
        self._enabled=False; self._steps:list[dict[str,Any]]=[]; self._last=0.0
        self._screen={"width":0,"height":0}; self.last_saved:Path|None=None; self._pressed_keys:set[str]=set()
    @property
    def enabled(self)->bool:
        with self._lock: return self._enabled
    def set_enabled(self,enabled:bool)->Path|None:
        with self._lock:
            if enabled and not self._enabled:
                self._steps=[]; self._pressed_keys.clear(); self._last=time.monotonic()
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
        if event not in {"mouse_down","mouse_move","mouse_up","key_down","key_up","mouse_scroll"}: return
        with self._lock:
            if not self._enabled or len(self._steps)>=MAX_STEPS: return
            now=time.monotonic()
            context=_active_context()
            if self._steps and self._steps[-1].get("context")!=context and len(self._steps)<MAX_STEPS:
                self._steps.append({"action":"checkpoint","delay_ms":0,"context":context})
            step={"action":event,"delay_ms":min(30000,max(0,round((now-self._last)*1000))),"context":context}
            self._last=now
            if event in {"mouse_down","mouse_move","mouse_up"}:
                x,y=message.get("x"),message.get("y")
                if not isinstance(x,(int,float)) or not isinstance(y,(int,float)) or not(0<=float(x)<=1 and 0<=float(y)<=1): return
                mode="screen"
                bounds=context.get("window_bounds")
                if isinstance(bounds,list) and len(bounds)==4 and self._screen["width"]>0 and self._screen["height"]>0:
                    left,top,right,bottom=bounds
                    px=float(x)*self._screen["width"]; py=float(y)*self._screen["height"]
                    if right>left and bottom>top and left<=px<=right and top<=py<=bottom:
                        x=(px-left)/(right-left); y=(py-top)/(bottom-top); mode="window"
                step.update({"x":round(float(x),6),"y":round(float(y),6),"coordinate_mode":mode,"button":{0:"left",1:"middle",2:"right"}.get(message.get("button"),"left")})
                if event=="mouse_move": step["duration_ms"]=max(0,min(5000,int(message.get("duration_ms",0) or 0)))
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
            else:
                dx,dy=message.get("deltaX",0),message.get("deltaY",0)
                if not isinstance(dx,(int,float)) or not isinstance(dy,(int,float)):return
                step.update({"delta_x":max(-2400,min(2400,float(dx))),"delta_y":max(-2400,min(2400,float(dy)))})
                if isinstance(message.get("x"),(int,float)) and isinstance(message.get("y"),(int,float)):
                    step.update({"x":max(0.0,min(1.0,float(message["x"]))),"y":max(0.0,min(1.0,float(message["y"])))})
            self._steps.append(step)
    def _save_locked(self)->Path|None:
        if not self._steps:return None
        self.root.mkdir(parents=True,exist_ok=True); stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target=self.root/f"workflow_{stamp}.json"
        payload={"schema_version":1,"created_at":datetime.now(timezone.utc).isoformat(),"coordinate_space":"normalized_0_to_1","recorded_screen":self._screen,"step_count":len(self._steps),"steps":self._steps,"name":"Untitled workflow","tags":[],"notes":"","is_public":False,"privacy":{"typed_text_recorded":False,"clipboard_recorded":False,"local_only":True}}
        temporary=target.with_suffix(".json.tmp"); temporary.write_text(json.dumps(payload,indent=2,ensure_ascii=False),encoding="utf-8")
        os.replace(temporary,target); self.last_saved=target; self._steps=[]; return target

def _replay_state_snapshot() -> dict[str, Any]:
    """Capture a privacy-safe screen fingerprint for post-action verification."""
    import hashlib
    parts=[]
    try:
        import pyautogui
        image=pyautogui.screenshot().convert("RGB")
        image.thumbnail((320,180))
        image=image.resize((32,32))
        parts.append(image.tobytes())
    except Exception:
        parts.append(b"")
    return {"fingerprint":hashlib.sha256(b"\\0".join(parts)).hexdigest(),
            "available":bool(parts and parts[0])}


def _default_click_verifier(step: dict[str,Any], before: dict[str,Any], after: dict[str,Any]) -> bool:
    expected=step.get("expected_state")
    if isinstance(expected,str) and expected.strip():
        try:
            from pywinauto import Desktop
            labels=[]
            for window in Desktop(backend="uia").windows():
                for control in window.descendants():
                    try:
                        if str(control.element_info.control_type or "").casefold() != "edit":
                            labels.append(str(control.window_text() or ""))
                    except Exception: continue
            if expected.casefold() in " ".join(labels).casefold(): return True
        except Exception: pass
    if before.get("available") or after.get("available"):
        return before.get("fingerprint") != after.get("fingerprint")
    return True


def _safe_extracted_buffer(value: Any) -> Any:
    blocked=re.compile(r"(?i)(password|passwd|secret|token|otp|credential|api[_-]?key)")
    def clean(item,depth=0):
        if depth>8:return None
        if isinstance(item,dict):return {str(k)[:80]:clean(v,depth+1) for k,v in list(item.items())[:500] if not blocked.search(str(k))}
        if isinstance(item,list):return [clean(v,depth+1) for v in item[:1000]]
        if isinstance(item,str):return item[:10000]
        if isinstance(item,(int,float,bool)) or item is None:return item
        return None
    result=clean(value)
    try:
        if len(json.dumps(result,ensure_ascii=False).encode("utf-8"))>256000:return None
    except Exception:return None
    return result

class WorkflowReplayEngine:
    def __init__(self,root:Path|None=None)->None:self.root=Path(root) if root else workflow_directory()
    def latest(self)->Path|None:
        files=sorted(self.root.glob("workflow_*.json"),key=lambda p:p.stat().st_mtime,reverse=True)
        return files[0] if files else None
    @staticmethod
    def _focus_process(name:str, window_title:str=""):
        if os.name!="nt": return None
        try:
            import difflib,psutil,win32gui,win32process,win32con
            matches=[]
            def visit(hwnd:int,_:Any)->bool:
                if not win32gui.IsWindowVisible(hwnd):return True
                _,pid=win32process.GetWindowThreadProcessId(hwnd)
                title=str(win32gui.GetWindowText(hwnd) or "")
                try: process=psutil.Process(pid).name()
                except Exception: process=""
                process_match=bool(name and process.casefold()==name.casefold())
                title_score=difflib.SequenceMatcher(None," ".join(window_title.casefold().split()),
                    " ".join(title.casefold().split())).ratio() if window_title and title else 0
                if process_match or (window_title and title_score>=0.72):
                    matches.append((title_score,hwnd))
                return True
            win32gui.EnumWindows(visit,None)
            if matches:
                hwnd=max(matches,key=lambda item:item[0])[1]
                win32gui.ShowWindow(hwnd,win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(hwnd)
                return tuple(win32gui.GetWindowRect(hwnd))
        except Exception:pass
        return None

    @staticmethod
    def _substitute(value:Any, variables:dict[str,Any], field_name:str="")->Any:
        blocked=re.compile(r"(?i)(password|passwd|secret|token|otp|credential|api[_-]?key)")
        if isinstance(value,dict):
            return {k:WorkflowReplayEngine._substitute(v,variables,str(k)) for k,v in value.items()}
        if isinstance(value,list):
            return [WorkflowReplayEngine._substitute(v,variables,field_name) for v in value]
        if not isinstance(value,str) or blocked.search(field_name):
            return value
        pattern=re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
        def replace(match):
            key=match.group(1)
            if blocked.search(key) or key not in variables:
                return match.group(0)
            item=variables[key]
            if item is None or isinstance(item,(dict,list)):
                return ""
            return str(item)[:10000]
        return pattern.sub(replace,value)

    def _save_checkpoint(self, path:Path, *, workflow_id:Any, run_id:str,
                         batch_index:int, step_index:int, variables:dict[str,Any],
                         row_cursor:int|None=None, extracted_buffer:Any=None)->None:
        path.parent.mkdir(parents=True,exist_ok=True)
        blocked=re.compile(r"(?i)(password|passwd|secret|token|otp|credential|api[_-]?key)")
        safe={str(k)[:80]:v for k,v in variables.items()
              if not blocked.search(str(k)) and isinstance(v,(str,int,float,bool,type(None)))}
        safe={k:(str(v)[:1000] if isinstance(v,str) else v) for k,v in safe.items()}
        payload={"workflow_id":workflow_id,"run_id":run_id,"batch_index":batch_index,
                 "row_cursor":max(0,int(batch_index if row_cursor is None else row_cursor)),
                 "last_completed_step_index":step_index,"variables":safe,
                 "extracted_buffer":_safe_extracted_buffer(extracted_buffer),
                 "updated_at":datetime.now(timezone.utc).isoformat()}
        temporary=path.with_suffix(path.suffix+".tmp")
        temporary.write_text(json.dumps(payload,ensure_ascii=False),encoding="utf-8")
        os.replace(temporary,path)

    def replay(self,path:Path|None=None,*,dry_run:bool=False,
               popup_handler=None,readiness_waiter=None,uia_resolver=None,ocr_resolver=None,
               cancel_event=None, variables:dict[str,Any]|None=None,
               batch_records:list[dict[str,Any]]|None=None, csv_text:str|None=None, workflow_id:Any=None,
               run_id:str|None=None, checkpoint_path:Path|None=None, resume:bool=False,
               resume_event=None, status_callback=None, human_detector=None,
               click_verifier=None, row_cursor:int|None=None, extracted_buffer:Any=None, action_verifier=None)->dict[str,Any]:
        target=Path(path) if path else self.latest()
        if target is None or not target.is_file():
            raise FileNotFoundError("No saved workflow was found.")
        data=json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data,dict) or data.get("schema_version")!=1 or data.get("coordinate_space")!="normalized_0_to_1":
            raise ValueError("Unsupported workflow schema.")
        steps=data.get("steps")
        if not isinstance(steps,list) or len(steps)>MAX_STEPS:
            raise ValueError("Workflow step count is invalid.")
        if dry_run:
            return {"steps":len(steps),"executed":0,"dry_run":True,"warnings":[],"adaptations":[],"cancelled":False}
        import pyautogui
        pyautogui.FAILSAFE=True
        width,height=pyautogui.size()
        warnings=[]; adaptations=[]; popup_events=0; executed=0; cancelled=False
        coordinate_modes = sorted({str(step.get("coordinate_mode", "unspecified"))
                                   for step in steps if isinstance(step, dict)})
        log.info("workflow replay started workflow_id=%s steps=%s screen=%sx%s coordinate_modes=%s",
                 workflow_id, len(steps), width, height, ",".join(coordinate_modes))
        pressed_keys=set()
        execution_history=[]
        key_aliases={"control":"ctrl","escape":"esc","return":"enter","spacebar":"space","page_up":"pageup","page_down":"pagedown","windows":"win"}
        if csv_text is not None:
            if batch_records:
                raise ValueError("Supply batch_records or csv_text, not both.")
            if not isinstance(csv_text,str) or len(csv_text.encode("utf-8"))>2_000_000:
                raise ValueError("CSV batch input exceeds the 2 MB limit.")
            reader=csv.DictReader(io.StringIO(csv_text))
            headers=reader.fieldnames or []
            if not headers or len(headers)>100 or any(not str(h).strip() for h in headers) or len(set(headers))!=len(headers):
                raise ValueError("CSV must contain unique, non-empty column headers.")
            records=[]
            for row in reader:
                if len(records)>=1000 or None in row:
                    raise ValueError("CSV batch must contain at most 1000 well-formed rows.")
                records.append({str(k):str(v or "")[:10000] for k,v in row.items() if k is not None})
        else:
            records=batch_records if isinstance(batch_records,list) and batch_records else [variables or {}]
        if len(records)>1000 or any(not isinstance(row,dict) for row in records):
            raise ValueError("Batch input must contain at most 1000 object records.")
        requested_run_id=run_id
        workflow_id=workflow_id if workflow_id is not None else data.get("workflow_id",target.stem)
        safe_workflow_id=re.sub(r"[^A-Za-z0-9_-]", "", str(workflow_id))[:80] or "workflow"
        cp=Path(checkpoint_path) if checkpoint_path else self.root/"checkpoints"/(safe_workflow_id+".json" if not requested_run_id else safe_workflow_id+"_"+re.sub(r"[^A-Za-z0-9_-]", "", str(requested_run_id))[:80]+".json")
        saved=json.loads(cp.read_text(encoding="utf-8")) if resume and cp.is_file() else {}
        run_id=str(saved.get("run_id")) if requested_run_id is None and resume and saved.get("run_id") else re.sub(r"[^A-Za-z0-9_-]", "", str(requested_run_id or uuid.uuid4().hex))[:80] or uuid.uuid4().hex
        resume_batch=0; resume_step=-1; last_completed_step_index=-1; checkpoint_variables={}
        restored_buffer=extracted_buffer
        if resume and saved.get("workflow_id")==workflow_id and (requested_run_id is None or saved.get("run_id")==run_id):
            resume_batch=max(0,int(saved.get("row_cursor",saved.get("batch_index",0))))
            resume_step=int(saved.get("last_completed_step_index",-1)); last_completed_step_index=resume_step
            if isinstance(saved.get("variables"),dict): checkpoint_variables=saved["variables"]
            if restored_buffer is None: restored_buffer=saved.get("extracted_buffer")
        current_row_cursor=resume_batch if row_cursor is None else max(resume_batch if resume else 0,int(row_cursor))
        try:
            for batch_index,row in enumerate(records):
                if batch_index<current_row_cursor: continue
                runtime_vars=dict(checkpoint_variables)
                runtime_vars.update(variables or {})
                runtime_vars.update(row)
                first_step=resume_step+1 if batch_index==resume_batch else 0
                for index in range(first_step,len(steps)):
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled=True
                        break
                    raw_step=steps[index]
                    if not isinstance(raw_step,dict):
                        warnings.append(f"Invalid workflow step at index {index+1}")
                        continue
                    step=self._substitute(raw_step,runtime_vars)
                    action=step.get("action")
                    log.info("workflow step started workflow_id=%s run_id=%s batch=%s step=%s/%s action=%s",
                             workflow_id, run_id, batch_index + 1, index + 1, len(steps), action)
                    context=step.get("context") if isinstance(step.get("context"),dict) else {}
                    process=str(context.get("process_name",""))[:100]
                    title=str(context.get("window_title",""))[:180]
                    bounds=self._focus_process(process,title) if (process or title) else None
                    if process and bounds is None:
                        warning=f"Target application not found: {process}"
                        if warning not in warnings:warnings.append(warning)
                    if step.get("wait_for"):
                        waiter=readiness_waiter or wait_for_anchor
                        try:
                            ready=waiter(step["wait_for"],float(step.get("wait_timeout_seconds",15)),
                                         scroll_until_found=bool(step.get("scroll_until_found",False)),
                                         max_scroll_attempts=int(step.get("max_scroll_attempts",5)))
                        except TypeError:
                            ready=waiter(step["wait_for"],float(step.get("wait_timeout_seconds",15)))
                        if not ready:
                            warnings.append(f"Readiness condition timed out at step {index+1}")
                            continue
                    else:
                        delay=max(0,min(30000,int(step.get("delay_ms",0))))/1000
                        if cancel_event is not None:
                            if cancel_event.wait(delay):cancelled=True;break
                        elif delay:time.sleep(delay)
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled=True;break
                    detector=human_detector or detect_human_intervention
                    challenge=detector()
                    if challenge:
                        detail=f"Human verification required ({str(challenge)[:80]}). Complete it, then resume."
                        if status_callback:status_callback("human_intervention_required",detail)
                        if resume_event is None:
                            warnings.append(detail)
                            cancelled=True
                            break
                        resume_event.clear()
                        while not resume_event.wait(0.25):
                            if cancel_event is not None and cancel_event.is_set():
                                cancelled=True;break
                        if cancel_event is not None and cancel_event.is_set():
                            cancelled=True
                        if cancelled:break
                        if status_callback:status_callback("human_intervention_resumed","Human verification completed; replay resumed.")
                    if popup_handler is None:
                        handler=lambda b=bounds:dismiss_common_popups(b)
                    else:
                        handler=lambda b=bounds:popup_handler(b)
                    if dismiss_known_popups(handler):popup_events+=1
                    if action=="checkpoint":
                        executed+=1
                        last_completed_step_index=index
                        self._save_checkpoint(cp,workflow_id=workflow_id,run_id=run_id,batch_index=batch_index,step_index=index,variables=runtime_vars,row_cursor=batch_index,extracted_buffer=restored_buffer)
                        continue
                    semantic_before=_replay_state_snapshot() if action!="mouse_down" else None
                    if action=="mouse_down":
                        button=step.get("button","left")
                        if button not in {"left","middle","right"}:
                            warnings.append(f"Unsupported mouse button at step {index+1}");continue
                        anchor=step.get("anchor") if isinstance(step.get("anchor"),dict) else {}
                        if anchor and not wait_for_target_stability(step,(width,height),bounds,
                                float(step.get("wait_timeout_seconds",15)),uia_resolver=uia_resolver,ocr_resolver=ocr_resolver):
                            warnings.append(f"Target did not become stable at step {index+1}");continue
                        tiers=[]
                        if anchor.get("name") or anchor.get("role"):tiers.append("uia")
                        if anchor.get("text"):tiers.append("ocr")
                        if anchor.get("template_png"):tiers.append("template")
                        if not tiers:tiers=["relative"]
                        selected_tiers=[]
                        if anchor.get("name") or anchor.get("role"): selected_tiers.append("uia")
                        if anchor.get("text"): selected_tiers.append("ocr")
                        if anchor.get("template_png"): selected_tiers.append("template")
                        if anchor or step.get("intent"): selected_tiers.append("vision")
                        selected_tiers.append("relative")
                        success=False; last_error=None; attempts_used=[]
                        for attempt,strategy in enumerate(selected_tiers):
                            if cancel_event is not None and cancel_event.is_set():cancelled=True;break
                            if attempt:
                                time.sleep(min(0.25*(2**(attempt-1)),1.0))
                            resolved=resolve_target(step,(width,height),bounds,uia_resolver=uia_resolver,ocr_resolver=ocr_resolver,strategy=strategy)
                            if (resolved.get("strategy") == "unresolved"
                                    or not isinstance(resolved.get("x"), int)
                                    or not isinstance(resolved.get("y"), int)):
                                continue
                            reported_attempts=resolved.get("attempts",[])
                            if isinstance(reported_attempts,list):
                                attempts_used.extend(reported_attempts)
                            elif reported_attempts:
                                attempts_used.append(str(reported_attempts))
                            try:
                                before_state=_replay_state_snapshot()
                                pyautogui.click(resolved["x"],resolved["y"],button=button)
                                time.sleep(max(0.08,min(1.0,float(step.get("verify_delay_seconds",0.2)))))
                                after_state=_replay_state_snapshot()
                                verified=(click_verifier(step,resolved) if click_verifier is not None
                                          else _default_click_verifier(step,before_state,after_state))
                                if not verified:
                                    raise RuntimeError("Post-action screen/UIA state verification failed")
                                success=True
                                adaptations.append({"step":index+1,"strategy":resolved["strategy"],"attempts":attempts_used,"retry":attempt})
                                execution_history.append({"step":index+1,"action":action,"strategy":resolved["strategy"],"outcome":"verified"})
                                execution_history=execution_history[-12:]
                                break
                            except Exception as exc:
                                last_error=exc
                                log.exception("workflow click attempt failed workflow_id=%s step=%s attempt=%s",
                                              workflow_id, index + 1, attempt + 1)
                        if not success:
                            log.warning("workflow step failed workflow_id=%s step=%s action=mouse_down reason=%s",
                                        workflow_id, index + 1, str(last_error or "target unresolved")[:160])
                            warnings.append(f"Click failed at step {index+1}: {str(last_error or 'target unresolved')[:120]}")
                            continue
                    elif action=="paste_text":
                        text_value=step.get("text")
                        if not isinstance(text_value,str) or len(text_value)>10000:
                            warnings.append(f"Invalid runtime paste text at step {index+1}");continue
                        try:
                            import pyperclip
                            previous=pyperclip.paste()
                            try:
                                pyperclip.copy(text_value)
                                pyautogui.hotkey("ctrl","v")
                                time.sleep(0.15)
                            finally:
                                pyperclip.copy(previous)
                        except Exception as exc:
                            log.exception("workflow clipboard paste failed workflow_id=%s step=%s",
                                          workflow_id, index + 1)
                            warnings.append(f"Clipboard paste failed at step {index+1}: {str(exc)[:100]}");continue
                    elif action=="clear_input":
                        resolved=resolve_target(step,(width,height),bounds,uia_resolver=uia_resolver,ocr_resolver=ocr_resolver)
                        pyautogui.click(resolved["x"],resolved["y"])
                        focused=clear_input_and_verify(None,lambda:pyautogui.hotkey("ctrl","a"))
                        if not focused:warnings.append(f"Input focus could not be verified at step {index+1}")
                        adaptations.append({"step":index+1,"strategy":resolved["strategy"],"input_focus_verified":focused})
                    elif action in {"key_down","key_up"}:
                        raw_key=str(step.get("key",""))[:32].casefold()
                        key=key_aliases.get(raw_key,raw_key)
                        allowed=set(getattr(pyautogui,"KEYBOARD_KEYS",()))
                        if not key or (len(key)!=1 and key not in allowed):
                            warnings.append(f"Unsupported keyboard event at step {index+1}");continue
                        if action=="key_down":
                            if key not in pressed_keys:pyautogui.keyDown(key);pressed_keys.add(key)
                        elif key in pressed_keys:pyautogui.keyUp(key);pressed_keys.discard(key)
                    elif action in {"drag","mouse_drag"}:
                        vals=(step.get("start_x",step.get("x",0)),step.get("start_y",step.get("y",0)),step.get("end_x"),step.get("end_y"))
                        if not all(isinstance(v,(int,float)) and math.isfinite(float(v)) for v in vals):
                            warnings.append(f"Invalid drag coordinates at step {index+1}");continue
                        sx,sy=round(max(0,min(1,float(vals[0])))*(width-1)),round(max(0,min(1,float(vals[1])))*(height-1))
                        ex,ey=round(max(0,min(1,float(vals[2])))*(width-1)),round(max(0,min(1,float(vals[3])))*(height-1))
                        pyautogui.moveTo(sx,sy)
                        pyautogui.dragTo(ex,ey,duration=max(0.0,min(5.0,float(step.get("duration_ms",300))/1000)),button=step.get("button","left"))
                    elif action in {"hotkey","key_combo"}:
                        combo=step.get("keys",step.get("key")); combo=[combo] if isinstance(combo,str) else combo
                        if not isinstance(combo,list) or not combo or len(combo)>8:
                            warnings.append(f"Invalid key combination at step {index+1}");continue
                        keys=[key_aliases.get(str(k).casefold(),str(k).casefold()) for k in combo]
                        if any(not k or (len(k)!=1 and k not in set(getattr(pyautogui,"KEYBOARD_KEYS",()))) for k in keys):
                            warnings.append(f"Unsupported key combination at step {index+1}");continue
                        pyautogui.hotkey(*keys)
                    elif action=="mouse_scroll":
                        if "x" in step and "y" in step:
                            resolved=resolve_target(step,(width,height),bounds,uia_resolver=uia_resolver,ocr_resolver=ocr_resolver)
                            pyautogui.moveTo(resolved["x"],resolved["y"])
                            adaptations.append({"step":index+1,"strategy":resolved["strategy"],"attempts":resolved["attempts"]})
                        dx=float(step.get("delta_x",0));dy=float(step.get("delta_y",0))
                        if not math.isfinite(dx) or not math.isfinite(dy) or abs(dx)>2400 or abs(dy)>2400:
                            warnings.append(f"Invalid scroll delta at step {index+1}");continue
                        if dy:pyautogui.scroll(int(dy/120))
                        if dx and os.name=="nt":
                            import ctypes
                            ctypes.windll.user32.mouse_event(0x01000,0,0,ctypes.c_ulong(int(dx)).value,0)
                    else:
                        warnings.append(f"Unsupported workflow action at step {index+1}: {str(action)[:40]}");continue
                    if semantic_before is not None:
                        time.sleep(max(0.05,min(1.0,float(step.get("verify_delay_seconds",0.15)))))
                        after_state=_replay_state_snapshot()
                        try: verified=bool((action_verifier or _default_click_verifier)(step,semantic_before,after_state))
                        except Exception: verified=False
                        if not verified: warnings.append(f"Post-action verification failed at step {index+1} ({action})")
                        execution_history.append({"step":index+1,"action":str(action)[:32],"outcome":"verified" if verified else "verification_failed"})
                    executed+=1
                    if action=="mouse_down": execution_history.append({"step":index+1,"action":str(action)[:32],"outcome":"verified"})
                    execution_history=execution_history[-12:]
                    log.info("workflow step completed workflow_id=%s run_id=%s batch=%s step=%s/%s action=%s",
                             workflow_id, run_id, batch_index + 1, index + 1, len(steps), action)
                    last_completed_step_index=index
                    self._save_checkpoint(cp,workflow_id=workflow_id,run_id=run_id,batch_index=batch_index,step_index=index,variables=runtime_vars,row_cursor=batch_index,extracted_buffer=restored_buffer)
                if cancelled:break
                current_row_cursor=batch_index+1
                resume_step=-1
                self._save_checkpoint(cp,workflow_id=workflow_id,run_id=run_id,batch_index=batch_index,step_index=-1,variables=runtime_vars,row_cursor=current_row_cursor,extracted_buffer=restored_buffer)
        except Exception:
            log.exception("workflow replay crashed workflow_id=%s run_id=%s", workflow_id, run_id)
            raise
        finally:
            for key in tuple(pressed_keys):
                try:pyautogui.keyUp(key)
                except Exception:
                    log.exception("workflow key release failed workflow_id=%s key=%s", workflow_id, key)
                    warnings.append(f"Unable to release replay key: {key}")
                pressed_keys.discard(key)
        log.info("workflow replay finished workflow_id=%s run_id=%s executed=%s/%s warnings=%s cancelled=%s",
                 workflow_id, run_id, executed, len(steps), len(warnings), cancelled)
        return {"steps":len(steps),"executed":executed,"dry_run":False,"warnings":warnings,
                "adaptations":adaptations,"popup_events_handled":popup_events,"cancelled":cancelled,
                "workflow_id":workflow_id,"run_id":run_id,"checkpoint_path":str(cp),
                "last_completed_step_index":last_completed_step_index,
                "row_cursor":current_row_cursor,"extracted_buffer":restored_buffer}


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
    if data.get("schema_version") != 1 or not isinstance(data.get("steps"), list):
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
            anchor = event.get("anchor")
            if isinstance(anchor, dict) and any(anchor.get(key) for key in ("name", "role", "text", "template_png")):
                safe_anchor = {key: anchor[key] for key in ("name", "role", "text", "template_png") if isinstance(anchor.get(key), str)}
                if safe_anchor:
                    step["anchor"] = safe_anchor
                    wait_for = {key: safe_anchor[key] for key in ("name", "role", "text") if safe_anchor.get(key)}
                    if wait_for and (wait_for.get("name") or wait_for.get("text")):
                        step["wait_for"] = wait_for
                        step["wait_timeout_seconds"] = 15
                        step["scroll_until_found"] = True
                        step["max_scroll_attempts"] = 5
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
