"""Consent-gated semantic workflows. Typed text and clipboard contents are never stored."""
from __future__ import annotations

import math
import csv, io
import json, logging, os, re, sys, threading, time, uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
try:
    from adaptive_replay import resolve_target, wait_for_anchor, wait_for_target_stability, dismiss_known_popups, clear_input_and_verify, detect_human_intervention, dismiss_common_popups, load_pytesseract, wait_until
    import verification
    import workflow_schema
except ModuleNotFoundError:
    from agent.adaptive_replay import resolve_target, wait_for_anchor, wait_for_target_stability, dismiss_known_popups, clear_input_and_verify, detect_human_intervention, dismiss_common_popups, load_pytesseract, wait_until
    from agent import verification, workflow_schema

logger=logging.getLogger("remote-desk-agent.workflow")
_SECRET=re.compile(r"(?i)(password|passwd|secret|token|otp|credential|api[_-]?key)")
_PLACEHOLDER=re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")

_EMAIL=re.compile(r"(?i)[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}")
MAX_STEPS=10_000

def workflow_directory()->Path:
    override=os.getenv("RDP_WORKFLOW_DIR")
    if override: return Path(override).expanduser()
    base=Path(os.getenv("APPDATA",str(Path.home())))/"RemoteDeskPro"
    return base/"workflows"

def _active_context(exclude_pids=None)->dict[str,Any]:
    context={'window_title':'','process_name':'','application':'','window_bounds':None}
    if os.name!='nt': return context
    try:
        import win32gui,win32process,psutil
        excluded={int(pid) for pid in (exclude_pids or ())}; excluded.add(os.getpid())
        hwnd=win32gui.GetForegroundWindow(); _,pid=win32process.GetWindowThreadProcessId(hwnd)
        if pid in excluded:
            candidates=[]
            def collect(candidate,_):
                if not win32gui.IsWindowVisible(candidate): return True
                title=win32gui.GetWindowText(candidate) or ''
                if not title.strip(): return True
                _,candidate_pid=win32process.GetWindowThreadProcessId(candidate)
                if candidate_pid in excluded: return True
                try:
                    process=psutil.Process(candidate_pid)
                    if process.is_running(): candidates.append((candidate,title,process.name()))
                except (psutil.Error,OSError): pass
                return True
            win32gui.EnumWindows(collect,None)
            if not candidates: return context
            hwnd,title,name=candidates[0]
        else:
            title=win32gui.GetWindowText(hwnd) or ''; name=psutil.Process(pid).name()
        bounds=win32gui.GetWindowRect(hwnd)
        context.update({'window_title':_EMAIL.sub('[redacted-email]',title[:180]),'process_name':name[:100],'application':Path(name).stem[:80],'window_bounds':[int(v) for v in bounds]})
    except Exception:
        logger.debug('Could not identify active application context',exc_info=True)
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
            pytesseract = load_pytesseract()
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


def _focused_is_password() -> bool:
    """Fail closed: if the focused field cannot be inspected, treat it as a password."""
    try:
        from pywinauto.uia_defines import IUIA
        return bool(IUIA().iuia.GetFocusedElement().CurrentIsPassword)
    except Exception:
        return True


class WorkflowRecorder:
    def __init__(self,root:Path|None=None)->None:
        self.root=Path(root) if root else workflow_directory(); self._lock=threading.RLock()
        self._enabled=False; self._text_opt_in=False; self._steps:list[dict[str,Any]]=[]; self._last=0.0
        self._screen={"width":0,"height":0,"origin_x":0,"origin_y":0}; self.last_saved:Path|None=None; self._pressed_keys:set[str]=set()
    @property
    def enabled(self)->bool:
        with self._lock: return self._enabled
    def set_enabled(self,enabled:bool,text_opt_in:bool=False)->Path|None:
        with self._lock:
            if enabled and not self._enabled:
                self._text_opt_in=text_opt_in is True
                self._steps=[]; self._pressed_keys.clear(); self._last=time.monotonic()
                try:
                    from agent.virtual_desktop import get_virtual_bounds
                    left,top,width,height=get_virtual_bounds()
                    self._screen={"width":int(width),"height":int(height),"origin_x":int(left),"origin_y":int(top)}
                except Exception: self._screen={"width":0,"height":0,"origin_x":0,"origin_y":0}
                self._enabled=True; return None
            if not enabled and self._enabled:
                self._enabled=False; return self._save_locked()
            return None
    def record_control(self,message:dict[str,Any])->None:
        if os.getenv("RDP_ASSISTANT_AUTOMATION_ACTIVE","").lower() in {"1","true","yes"}:
            return
        event=message.get("event")
        if event not in {"mouse_down","key_down","key_up","mouse_scroll","text"}: return
        with self._lock:
            if not self._enabled or len(self._steps)>=MAX_STEPS: return
            if event=="text":
                special=str(message.get("key") or "").lower()
                if not self._text_opt_in: return
                if special in {"enter","tab","escape","backspace"}:
                    name="esc" if special=="escape" else special
                    for kind in ("key_down","key_up"):
                        self._steps.append({"action":kind,"key":name,"delay_ms":0,"context":_active_context()})
                else:
                    self._record_text(str(message.get("value") or message.get("text") or ""))
                return
            if event in {"key_down","key_up"}:
                typed=str(message.get("key",""))
                if event=="key_up" and len(typed)==1:
                    return
                if len(typed)==1:
                    letter=typed.casefold()
                    modifiers=self._pressed_keys & {"ctrl","alt","shift","win"}
                    if not modifiers and self._text_opt_in:
                        if event=="key_down": self._record_text(typed)
                        return
                    if not modifiers:
                        return
                    if event=="key_down" and modifiers and letter in workflow_schema.SHORTCUT_LETTERS and not (modifiers=={"ctrl"} and letter=="a"):
                        keys=[name for name in ("ctrl","alt","shift","win") if name in modifiers]+[letter]
                        try:
                            workflow_schema.shortcut_keys(keys)
                        except ValueError:
                            pass
                        else:
                            self._steps.append({"action":"shortcut","keys":keys,"delay_ms":0,"context":_active_context()})
                            return
            now=time.monotonic()
            context=_active_context()
            if str(context.get("process_name","")).casefold() in {"textinputhost.exe","dwm.exe"}:
                return
            if self._steps and self._steps[-1].get("context")!=context and len(self._steps)<MAX_STEPS:
                self._steps.append({"action":"checkpoint","delay_ms":0,"context":context})
            step={"action":event,"delay_ms":min(30000,max(0,round((now-self._last)*1000))),"context":context}
            self._last=now
            if event=="mouse_down":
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
                if self._screen["width"] and self._screen["height"]:
                    anchor=_semantic_anchor_at(self._screen["origin_x"]+round(float(message.get("x",0))*self._screen["width"]),
                                               self._screen["origin_y"]+round(float(message.get("y",0))*self._screen["height"]))
                    if anchor:
                        step["anchor"]=anchor
            elif event in {"key_down","key_up"}:
                key=str(message.get("key",""))[:32]
                if not key:return
                normalized=key.casefold()
                if event=="key_down":
                    if normalized in {"ctrl","control","alt","shift","win"}:
                        mod_name="ctrl" if normalized=="control" else normalized
                        if mod_name in self._pressed_keys:
                            return
                        self._pressed_keys.add(mod_name)
                    elif normalized=="a" and "ctrl" in self._pressed_keys:
                        step["action"]="clear_input"
                else:
                    if normalized in {"ctrl","control","alt","shift","win"}:
                        self._pressed_keys.discard("ctrl" if normalized=="control" else normalized)
                # Printable keys are deliberately not persisted; Ctrl+A becomes a safe clear action.
                if (len(key)>1 or normalized in {"ctrl","control","alt","shift","win"}
                        or (event=="key_down" and self._pressed_keys & {"ctrl","alt","win"}
                            and len(key)==1 and key.casefold() in workflow_schema.SHORTCUT_LETTERS
                            and not (key.casefold()=="a" and "ctrl" in self._pressed_keys))):
                    step["key"]=key
                step["input_state"]=_focused_input_state()
            else:
                dx,dy=message.get("deltaX",0),message.get("deltaY",0)
                if not isinstance(dx,(int,float)) or not isinstance(dy,(int,float)):return
                step.update({"delta_x":max(-2400,min(2400,float(dx))),"delta_y":max(-2400,min(2400,float(dy)))})
                if isinstance(message.get("x"),(int,float)) and isinstance(message.get("y"),(int,float)):
                    step.update({"x":max(0.0,min(1.0,float(message["x"]))),"y":max(0.0,min(1.0,float(message["y"])))})
            self._steps.append(step)
    def _record_text(self,value:str)->None:
        """Append opted-in typed text. Password fields are never recorded."""
        if not value or _focused_is_password(): return
        context=_active_context(); now=time.monotonic()
        last=self._steps[-1] if self._steps else None
        if last and last.get("action")=="paste_text" and last.get("context")==context and len(last["text"])+len(value)<=10000:
            last["text"]+=value
        else:
            self._steps.append({"action":"paste_text","text":value[:10000],"text_opt_in":True,
                                "delay_ms":min(30000,max(0,round((now-self._last)*1000))),"context":context})
        self._last=now

    def _save_locked(self)->Path|None:
        if not self._steps:return None
        self.root.mkdir(parents=True,exist_ok=True); stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target=self.root/f"workflow_{stamp}.json"
        payload={"schema_version":1,"created_at":datetime.now(timezone.utc).isoformat(),"coordinate_space":"normalized_0_to_1","recorded_screen":self._screen,"step_count":len(self._steps),"steps":self._steps,"name":"Untitled workflow","tags":[],"notes":"","is_public":False,"privacy":{"typed_text_recorded":any(step.get("text_opt_in") is True for step in self._steps),"clipboard_recorded":False,"local_only":True}}
        temporary=target.with_suffix(".json.tmp"); temporary.write_text(json.dumps(payload,indent=2,ensure_ascii=False),encoding="utf-8")
        os.replace(temporary,target); self.last_saved=target; self._steps=[]; return target

class WorkflowReplayEngine:
    def __init__(self,root:Path|None=None)->None:self.root=Path(root) if root else workflow_directory()
    def latest(self)->Path|None:
        files=sorted((p for p in self.root.glob("*.json") if p.is_file() and not p.name.startswith("workflow_remote_")),
                     key=lambda p:p.stat().st_mtime,reverse=True)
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
                         batch_index:int, step_index:int, variables:dict[str,Any], extracted_buffer:dict[str,Any]|None=None)->None:
        path.parent.mkdir(parents=True,exist_ok=True)
        blocked=re.compile(r"(?i)(password|passwd|secret|token|otp|credential|api[_-]?key)")
        safe={str(k)[:80]:v for k,v in variables.items()
              if not blocked.search(str(k)) and isinstance(v,(str,int,float,bool,type(None)))}
        safe={k:(str(v)[:1000] if isinstance(v,str) else v) for k,v in safe.items()}
        def safe_value(value):
            if isinstance(value,dict):
                return {str(k)[:80]:safe_value(v) for k,v in value.items() if not blocked.search(str(k))}
            if isinstance(value,list):
                return [safe_value(v) for v in value[:1000]]
            if isinstance(value,str):
                return value[:1000]
            if isinstance(value,(int,float,bool,type(None))):
                return value
            return None
        safe_extracted=safe_value(extracted_buffer or {})
        payload={"workflow_id":workflow_id,"run_id":run_id,"batch_index":batch_index,
                 "row_cursor":batch_index+1,"last_completed_step_index":step_index,"variables":safe,
                 "extracted_buffer":safe_extracted,"updated_at":datetime.now(timezone.utc).isoformat()}
        temporary=path.with_suffix(path.suffix+".tmp")
        temporary.write_text(json.dumps(payload,ensure_ascii=False),encoding="utf-8")
        os.replace(temporary,path)

    def replay(self,path:Path|None=None,*,dry_run:bool=False,
               popup_handler=None,readiness_waiter=None,uia_resolver=None,ocr_resolver=None,
               cancel_event=None, variables:dict[str,Any]|None=None,
               batch_records:list[dict[str,Any]]|None=None, csv_text:str|None=None, workflow_id:Any=None, extracted_buffer:dict[str,Any]|None=None,
               run_id:str|None=None, checkpoint_path:Path|None=None, resume:bool=False,
               resume_event=None, status_callback=None, human_detector=None,
               click_verifier=None, vision_resolver=None, verifier=None, extractor=None, action_verifier=None,
               require_semantic_targets:bool=False, allow_text_replay:bool=False,
               human_hook=None)->dict[str,Any]:
        target=Path(path) if path else self.latest()
        if target is None or not target.is_file():
            raise FileNotFoundError('No saved workflow was found.')
        data=json.loads(target.read_text(encoding='utf-8'))
        # Convert repo-2 schema-v1 action vocabulary while preserving native RDP v1.
        source_steps=data.get('steps') if isinstance(data,dict) else None
        if (data.get('schema_version')==1 and data.get('coordinate_space')=='normalized_0_to_1' and isinstance(source_steps,list) and source_steps and any(isinstance(item,dict) and item.get('action') in {'open_app','focus_window','wait','mouse_move','click','scroll','type_text','shortcut','key_press','ocr_check'} for item in source_steps)):
            try:
                from agent.repo2_workflow_adapter import convert_repo2_document
            except ImportError:
                from repo2_workflow_adapter import convert_repo2_document
            data=convert_repo2_document(data)
        version=workflow_schema.schema_version(data)
        if data.get('coordinate_space','normalized_0_to_1' if version==2 else None)!='normalized_0_to_1':
            raise ValueError('Unsupported workflow schema.')
        steps=data.get('steps')
        if not isinstance(steps,list) or len(steps)>MAX_STEPS:
            raise ValueError('Workflow step count is invalid.')
        if dry_run:
            return {'steps':len(steps),'executed':0,'dry_run':True,'warnings':[],'adaptations':[],'cancelled':False}
        import pyautogui
        pyautogui.FAILSAFE=False
        _stop_listener_done=threading.Event()
        if cancel_event is None:
            cancel_event=threading.Event()
        if os.name=="nt":
            def _emergency_hotkey_watch():
                try:
                    import ctypes
                    user32=ctypes.windll.user32
                    VK_CONTROL,VK_SHIFT,VK_Q=0x11,0x10,0x51
                    while not _stop_listener_done.is_set() and not cancel_event.is_set():
                        if (user32.GetAsyncKeyState(VK_CONTROL)&0x8000) and (user32.GetAsyncKeyState(VK_SHIFT)&0x8000) and (user32.GetAsyncKeyState(VK_Q)&0x8000):
                            logger.warning("Emergency stop hotkey (Ctrl+Shift+Q) pressed; cancelling replay.")
                            cancel_event.set()
                            break
                        _stop_listener_done.wait(0.05)
                except Exception:
                    logger.debug("Emergency stop hotkey listener unavailable",exc_info=True)
            threading.Thread(target=_emergency_hotkey_watch,daemon=True,name="RDPEmergencyStop").start()
        recorded_screen=data.get("recorded_screen") if isinstance(data.get("recorded_screen"),dict) else {}
        if "origin_x" in recorded_screen and "origin_y" in recorded_screen:
            try:
                from agent.virtual_desktop import get_virtual_bounds
                origin_x,origin_y,width,height=get_virtual_bounds()
            except Exception:
                size=pyautogui.size(); origin_x=origin_y=0; width,height=map(int,size)
        else:
            # Older workflows were recorded against the primary display only.
            size=pyautogui.size(); origin_x=origin_y=0; width,height=map(int,size)
        if csv_text is not None:
            if batch_records:
                raise ValueError('Supply batch_records or csv_text, not both.')
            if not isinstance(csv_text,str) or len(csv_text.encode('utf-8'))>2_000_000:
                raise ValueError('CSV batch input exceeds the 2 MB limit.')
            reader=csv.DictReader(io.StringIO(csv_text))
            headers=reader.fieldnames or []
            if not headers or len(headers)>100 or any(not str(h).strip() for h in headers) or len(set(headers))!=len(headers):
                raise ValueError('CSV must contain unique, non-empty column headers.')
            records=[]
            for row in reader:
                if len(records)>=1000 or None in row:
                    raise ValueError('CSV batch must contain at most 1000 well-formed rows.')
                records.append({str(k):str(v or '')[:10000] for k,v in row.items() if k is not None})
        else:
            records=batch_records if isinstance(batch_records,list) and batch_records else [variables or {}]
        if len(records)>1000 or any(not isinstance(row,dict) for row in records):
            raise ValueError('Batch input must contain at most 1000 object records.')
        workflow_id=workflow_id if workflow_id is not None else data.get('workflow_id',target.stem)
        default_run_id=str(workflow_id) if workflow_id is not None else uuid.uuid4().hex
        run_id=re.sub(r'[^A-Za-z0-9_-]', '', str(run_id or default_run_id))[:80] or uuid.uuid4().hex
        safe_workflow_id=re.sub(r'[^A-Za-z0-9_-]', '', str(workflow_id))[:80] or 'workflow'
        cp=Path(checkpoint_path) if checkpoint_path else self.root/'checkpoints'/(safe_workflow_id+'_'+run_id+'.json')
        resume_batch=0; resume_step=-1; last_completed=-1; checkpoint_variables={}; checkpoint_extracted=dict(extracted_buffer or {}); row_cursor=0
        if resume and cp.is_file():
            saved=json.loads(cp.read_text(encoding='utf-8'))
            if saved.get('workflow_id')==workflow_id and saved.get('run_id')==run_id:
                saved_batch=max(0,int(saved.get('batch_index',0)))
                resume_batch=max(0,int(saved.get('row_cursor',saved_batch))) if len(records)>1 else saved_batch
                resume_step=int(saved.get('last_completed_step_index',-1)) if resume_batch==saved_batch else -1
                row_cursor=resume_batch
                last_completed=resume_step
                if isinstance(saved.get('variables'),dict):
                    checkpoint_variables=saved['variables']
                if isinstance(saved.get('extracted_buffer'),dict):
                    checkpoint_extracted=saved['extracted_buffer']
        st=SimpleNamespace(gui=pyautogui,size=(width,height),origin=(origin_x,origin_y),version=version,cancel=cancel_event,
            resume_event=resume_event,status=status_callback,popup=popup_handler,waiter=readiness_waiter,
            uia=uia_resolver,ocr=ocr_resolver,vision=vision_resolver,click_verifier=click_verifier,
            detector=human_detector,extractor=extractor,require_semantic_targets=bool(require_semantic_targets),warnings=[],adaptations=[],pressed=set(),
            popup_events=0,variables={},extracted=dict(checkpoint_extracted),private=set())
        executed=0; cancelled=False; failed_step=None; failure_reason=None
        replay_log=self.root/'replay_logs'/(safe_workflow_id+'_'+run_id+'.jsonl')

        def log_step(index, step, result, reason=None):
            record={"workflow_id":workflow_id,"run_id":run_id,"step_index":index,
                    "action":str(step.get("action",""))[:40],
                    "timestamp":datetime.now(timezone.utc).isoformat(),
                    "result":result,"checkpoint_path":str(cp),
                    "last_completed_step_index":last_completed,
                    "failure_reason":str(reason)[:240] if reason else None}
            try:
                replay_log.parent.mkdir(parents=True,exist_ok=True)
                with replay_log.open("a",encoding="utf-8") as stream:
                    stream.write(json.dumps(record,ensure_ascii=False,sort_keys=True)+"\n")
                    stream.flush()
            except OSError:
                logger.exception("Unable to append workflow replay log path=%s",replay_log)

        def fail(index,reason):
            nonlocal failure_reason
            message=f'Step {index+1}: {reason}'[:240]
            failure_reason=message
            logger.error("Workflow replay failure_reason=%s workflow=%s", message, target.name)
            st.warnings.append(message)
            if status_callback:status_callback('step_failed',message)
            try:
                from agent.notifications import speak_alert
            except ImportError:
                try: from notifications import speak_alert
                except ImportError: speak_alert=None
            if speak_alert:
                speak_alert("Workflow needs attention. "+message)

        _com_inited = False
        if os.name == "nt":
            try:
                import pythoncom
                pythoncom.CoInitialize()
                _com_inited = True
            except Exception:
                pass
        try:
            for batch_index,row in enumerate(records):
                if batch_index<resume_batch: continue
                st.variables=dict(checkpoint_variables) if batch_index==resume_batch else {}
                st.variables.update(variables or {})
                st.variables.update(row)
                st.private=set()
                first_step=resume_step+1 if batch_index==resume_batch else 0
                for index in range(first_step,len(steps)):
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled=True; break
                    raw_step=steps[index]
                    if not isinstance(raw_step,dict):
                        failed_step=index; fail(index,'Invalid workflow step'); break
                    step=self._substitute(raw_step,st.variables)
                    missing=self._unresolved(step)
                    if missing:
                        failed_step=index; fail(index,'Unresolved variable(s): '+', '.join(sorted(missing))); break
                    try:
                        if version==2:
                            step=workflow_schema.runtime_step(step)
                            if step.get("action")=="paste_text" and not allow_text_replay:
                                outcome="Text replay requires explicit allow_text_replay=True consent"
                            else:
                                outcome=self._run_step(step,index,st)
                        else:
                            outcome=self._run_step(step,index,st)
                        if outcome is None and action_verifier is not None and step.get('action')!='mouse_down':
                            if not action_verifier(step,None,None):
                                outcome='Post-action verification failed'
                        if outcome is None and isinstance(step.get('verify'),dict):
                            if not verification.wait_verify(step['verify'],verifier,cancel_event):
                                outcome='Verification failed'
                    except ValueError as exc:
                        outcome=str(exc)
                    if outcome is not None and cancel_event is not None and cancel_event.is_set(): outcome='cancelled'
                    if outcome=='cancelled':
                        cancelled=True; break
                    if outcome is not None:
                        failed_step=index
                        log_step(index,step,"failed",outcome)
                        fail(index,outcome)
                        if "verification" in str(outcome).casefold() and human_hook is not None:
                            try:
                                human_hook(step,index,str(outcome))
                            except Exception:
                                logger.exception("Workflow human escalation hook failed workflow=%s step=%s",workflow_id,index+1)
                        break
                    executed+=1
                    last_completed=index
                    persist={k:v for k,v in st.variables.items() if k not in st.private}
                    row_cursor=max(row_cursor,batch_index+1)
                    self._save_checkpoint(cp,workflow_id=workflow_id,run_id=run_id,batch_index=batch_index,step_index=index,variables=persist,extracted_buffer={k:v for k,v in st.extracted.items() if k not in st.private})
                    log_step(index,step,"success")
                if cancelled or failed_step is not None: break
                row_cursor=max(row_cursor,batch_index+1)
                resume_step=-1
        finally:
            _stop_listener_done.set()
            self._release_keys(st)
            if _com_inited:
                try:
                    import pythoncom
                    pythoncom.CoUninitialize()
                except Exception:
                    pass
        return {'steps':len(steps),'executed':executed,'dry_run':False,'warnings':st.warnings,
                'adaptations':st.adaptations,'popup_events_handled':st.popup_events,'cancelled':cancelled,
                'status':'cancelled' if cancelled else 'failed' if failed_step is not None else 'completed',
                'failed_step_index':failed_step,'failure_reason':failure_reason or ("cancelled_by_user" if cancelled else None),'extracted_buffer':{k:v for k,v in st.extracted.items() if k not in st.private},
                'workflow_id':workflow_id,'run_id':run_id,'checkpoint_path':str(cp),'replay_log_path':str(replay_log),'row_cursor':row_cursor,
                'last_completed_step_index':last_completed}

    @staticmethod
    def _unresolved(value:Any, field_name:str='')->set[str]:
        '''Placeholders still present. Secret-named ones stay literal by design.'''
        if field_name in ('template','template_png','context') or _SECRET.search(field_name):
            return set()
        if isinstance(value,dict):
            return set().union(set(),*(WorkflowReplayEngine._unresolved(v,str(k)) for k,v in value.items()))
        if isinstance(value,list):
            return set().union(set(),*(WorkflowReplayEngine._unresolved(v,field_name) for v in value))
        if not isinstance(value,str):
            return set()
        return {name for name in _PLACEHOLDER.findall(value) if not _SECRET.search(name)}

    @staticmethod
    def _release_keys(st)->None:
        for key in tuple(st.pressed):
            try:st.gui.keyUp(key)
            except Exception:st.warnings.append(f'Unable to release replay key: {key}')
            st.pressed.discard(key)
        for mod in ('ctrl','ctrlleft','ctrlright','alt','altleft','altright','shift','shiftleft','shiftright','win','winleft','winright'):
            try:st.gui.keyUp(mod)
            except Exception:pass

    def _pause(self,st,challenge:str)->str|None:
        detail=f'Human verification required ({challenge[:80]}). Complete it, then resume.'
        try:
            from agent.notifications import speak_alert
        except ImportError:
            try: from notifications import speak_alert
            except ImportError: speak_alert=None
        if speak_alert: speak_alert("Human intervention required. "+challenge)
        if st.resume_event is None:
            if st.status:st.status('human_intervention_required',detail)
            st.warnings.append(detail)
            return 'cancelled'
        st.resume_event.clear()
        if st.status:st.status('human_intervention_required',detail)
        while not st.resume_event.wait(0.25):
            if st.cancel is not None and st.cancel.is_set():return 'cancelled'
        if st.cancel is not None and st.cancel.is_set():return 'cancelled'
        if st.status:st.status('human_intervention_resumed','Human verification completed; replay resumed.')
        return None

    def _sleep(self,st,seconds:float)->bool:
        '''Return True if cancelled while waiting.'''
        if st.cancel is not None:return st.cancel.wait(seconds)
        if seconds:time.sleep(seconds)
        return False

    def _resolve(self,step,bounds,st,strategy=None):
        result=resolve_target(step,st.size,bounds,uia_resolver=st.uia,ocr_resolver=st.ocr,
                              vision_resolver=st.vision,strategy=strategy)
        if getattr(st,'require_semantic_targets',False) and result.get('strategy') in {'relative','normalized'}:
            return {'x':0,'y':0,'strategy':'unresolved','attempts':result.get('attempts',[])}
        return result

    def _click(self,step,index,bounds,st,button='left')->str|None:
        anchor=step.get('anchor') if isinstance(step.get('anchor'),dict) else {}
        timeout=float(step.get('wait_timeout_seconds',15))
        tiers=[tier for tier,keys in (('uia',('name','role')),('ocr',('text',)),
               ('template',('template_png',)),('vision',('vision_prompt',))) if any(anchor.get(k) for k in keys)]
        if any(tier!='vision' for tier in tiers) and not wait_for_target_stability(step,st.size,bounds,
                timeout,uia_resolver=st.uia,ocr_resolver=st.ocr):
            st.adaptations.append({'step':index+1,'strategy':'anchor_wait_timeout'})
        if (anchor or step.get('intent')) and 'vision' not in tiers:tiers.append('vision')
        if 'x' in step and 'y' in step and not getattr(st,'require_semantic_targets',False):tiers.append('relative')
        if getattr(st,'require_semantic_targets',False) and not tiers:
            return 'Semantic target is required; coordinate-only action blocked'
        last_error=None; attempts=[]
        for attempt,strategy in enumerate(tiers):
            if st.cancel is not None and st.cancel.is_set():return 'cancelled'
            if attempt:time.sleep(min(0.25*(2**(attempt-1)),1.0))
            resolved=self._resolve(step,bounds,st,strategy)
            if (resolved.get('strategy')=='unresolved'
                    or (getattr(st,'require_semantic_targets',False) and resolved.get('strategy') in {'relative','normalized'})
                    or not isinstance(resolved.get('x'),int)
                    or not isinstance(resolved.get('y'),int)):
                continue
            reported=resolved.get('attempts',[])
            attempts.extend(reported if isinstance(reported,list) else [str(reported)])
            try:
                px,py=resolved['x'],resolved['y']
                if resolved.get('strategy')=='relative': px+=st.origin[0]; py+=st.origin[1]
                st.gui.click(px,py,button=button)
                if st.click_verifier is not None and not st.click_verifier(step,resolved):
                    raise RuntimeError('Click response was not verified')
                st.adaptations.append({'step':index+1,'strategy':resolved['strategy'],'attempts':attempts,'retry':attempt})
                return None
            except Exception as exc:
                last_error=exc
        return 'Click failed: '+str(last_error or 'target unresolved')[:120]

    def _drag(self,step,bounds,st)->str|None:
        if getattr(st,'require_semantic_targets',False):
            return 'Drag action blocked in assistant mode; semantic drag targets are not supported'
        values=(step.get('start_x',step.get('x')),step.get('start_y',step.get('y')),step.get('end_x'),step.get('end_y'))
        if not all(isinstance(v,(int,float)) and math.isfinite(v) and 0<=v<=1 for v in values):
            return 'Invalid drag coordinates'
        button=step.get('button','left')
        if button not in {'left','middle','right'}:return 'Unsupported mouse button'
        left,top,right,bottom=(0,0,st.size[0]-1,st.size[1]-1)
        if bounds and step.get('coordinate_mode')=='window':left,top,right,bottom=bounds
        sx,sy,ex,ey=(round(a+v*(b-a)) for v,a,b in zip(values,(left,top,left,top),(right,bottom,right,bottom)))
        seconds=max(0.0,min(5.0,float(step.get('duration_ms',300))/1000))
        offset=(0,0) if bounds and step.get('coordinate_mode')=='window' else st.origin
        st.gui.moveTo(sx+offset[0],sy+offset[1])
        st.gui.dragTo(ex+offset[0],ey+offset[1],duration=seconds,button=button)
        return None

    def _run_step(self,step,index,st)->str|None:
        '''Run one step. Return None on success, 'cancelled', or a failure reason.'''
        gui=st.gui
        action=step.get('action')
        anchor=step.get('anchor') if isinstance(step.get('anchor'),dict) else {}
        context=step.get('context') if isinstance(step.get('context'),dict) else {}
        process=str(context.get('process_name',''))[:100]
        title=str(context.get('window_title',''))[:180]
        if step.get('wait_for'):
            waiter=st.waiter or wait_for_anchor
            seconds=float(step.get('wait_timeout_seconds',15))
            try:
                ready=waiter(step['wait_for'],seconds,scroll_until_found=bool(step.get('scroll_until_found',False)),
                             max_scroll_attempts=int(step.get('max_scroll_attempts',5)))
            except TypeError:
                ready=waiter(step['wait_for'],seconds)
            if not ready:
                st.warnings.append(f"Step {step.get('step_index', 0) + 1}: readiness condition timed out; continuing")
        elif self._sleep(st,max(0,min(30000,int(step.get('delay_ms',0))))/1000):
            return 'cancelled'
        if st.cancel is not None and st.cancel.is_set():return 'cancelled'
        challenge=(st.detector or detect_human_intervention)()
        if challenge:
            outcome=self._pause(st,str(challenge))
            if outcome:return outcome
        bounds=None
        if (process or title) and action!='checkpoint':
            found=[None]
            def focused():
                found[0]=self._focus_process(process,title)
                return found[0] is not None or bool(st.cancel is not None and st.cancel.is_set())
            wait_until(focused,float(step.get('wait_timeout_seconds',15)))
            bounds=found[0]
            if st.cancel is not None and st.cancel.is_set():return 'cancelled'
            if process and bounds is None:return f'Target application not found: {process}'
        handler=(lambda:dismiss_common_popups(bounds)) if st.popup is None else (lambda:st.popup(bounds))
        if dismiss_known_popups(handler):st.popup_events+=1
        if action=='checkpoint':return None
        if action=='wait':
            if anchor:
                seconds=float(step.get('timeout_ms',15000))/1000
                return None if wait_for_anchor(anchor,seconds) else 'Wait target did not appear'
            seconds=max(0,min(120000,int(step.get('timeout_ms',0))))/1000
            return 'cancelled' if self._sleep(st,seconds) else None
        if action=='pause_captcha':return self._pause(st,'requested by workflow')
        if action=='extract':
            name=str(step.get('extract_to',''))
            if _SECRET.search(name):return 'Refusing to extract into a secret-named variable'
            value=(st.extractor or verification.extract_value)(step,bounds)
            if value is None:return 'Nothing could be extracted'
            st.variables[name]=st.extracted[name]=str(value)[:10000]
            if step.get('text_opt_in') is True:st.private.discard(name)
            else:st.private.add(name)
            return None
        if st.cancel is not None and st.cancel.is_set():return 'cancelled'
        if action=='mouse_down':
            button=step.get('button','left')
            if button not in {'left','middle','right'}:return 'Unsupported mouse button'
            return self._click(step,index,bounds,st,button)
        if action in {'drag','mouse_drag'}:
            return self._drag(step,bounds,st)
        if action in {'hotkey','key_combo'}:
            gui.hotkey(*workflow_schema.shortcut_keys(step.get('keys',step.get('key'))));return None
        if action=='mouse_move':
            resolved=self._resolve(step,bounds,st)
            if resolved.get('strategy')=='unresolved':return 'Target unresolved'
            px,py=resolved['x'],resolved['y']
            if resolved.get('strategy')=='relative': px+=st.origin[0]; py+=st.origin[1]
            gui.moveTo(px,py);return None
        if action in {'paste_text','text'}:
            value=step.get('text')
            if not isinstance(value,str) or len(value)>10000:return 'Invalid runtime paste text'
            if st.version==2 and (anchor or ('x' in step and 'y' in step)):
                outcome=self._click(step,index,bounds,st)
                if outcome:return outcome
            try:
                import pyperclip
                previous=pyperclip.paste()
                try:
                    pyperclip.copy(value)
                    gui.hotkey('ctrl','v')
                    time.sleep(0.15)
                finally:
                    pyperclip.copy(previous)
            except Exception as exc:
                return 'Clipboard paste failed: '+str(exc)[:100]
            return None
        if action=='clear_input':
            self._release_keys(st)
            if anchor or ('x' in step and 'y' in step):
                resolved=self._resolve(step,bounds,st)
                if resolved.get('strategy')=='unresolved':return 'Input target unresolved'
                px,py=resolved['x'],resolved['y']
                if resolved.get('strategy')=='relative': px+=st.origin[0]; py+=st.origin[1]
                gui.click(px,py)
                st.adaptations.append({'step':index+1,'strategy':resolved['strategy']})
            if not clear_input_and_verify(None,lambda:gui.hotkey('ctrl','a')):
                return 'Input focus could not be verified'
            return None
        key_aliases={'control':'ctrl','escape':'esc','return':'enter','spacebar':'space','page_up':'pageup','page_down':'pagedown','windows':'win'}
        allowed=set(getattr(gui,'KEYBOARD_KEYS',()))
        if action in {'key_down','key_up','key_press'}:
            raw_key=str(step.get('key',''))[:32].casefold()
            if not raw_key and action!='key_press':return None
            key=key_aliases.get(raw_key,raw_key)
            if not key or (len(key)!=1 and key not in allowed):return 'Unsupported keyboard event'
            if action=='key_press':
                gui.keyDown(key);gui.keyUp(key)
            elif action=='key_down':
                if key not in st.pressed:gui.keyDown(key);st.pressed.add(key)
            elif key in st.pressed:
                gui.keyUp(key);st.pressed.discard(key)
            return None
        if action=='shortcut':
            gui.hotkey(*workflow_schema.shortcut_keys(step.get('keys')));return None
        if action=='mouse_scroll':
            if 'x' in step and 'y' in step:
                resolved=self._resolve(step,bounds,st)
                px,py=resolved['x'],resolved['y']
                if resolved.get('strategy')=='relative': px+=st.origin[0]; py+=st.origin[1]
                gui.moveTo(px,py)
                st.adaptations.append({'step':index+1,'strategy':resolved['strategy'],'attempts':resolved['attempts']})
            dx=float(step.get('delta_x',0));dy=float(step.get('delta_y',0))
            if not math.isfinite(dx) or not math.isfinite(dy) or abs(dx)>2400 or abs(dy)>2400:
                return 'Invalid scroll delta'
            if dy:gui.scroll(int(dy/120))
            if dx and os.name=='nt':
                import ctypes
                ctypes.windll.user32.mouse_event(0x01000,0,0,ctypes.c_ulong(int(dx)).value,0)
            return None
        return f'Unsupported workflow action: {str(action)[:40]}'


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
    if data.get("schema_version", 1) not in (1, 2) or not isinstance(data.get("steps"), list):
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
                                          name: str | None = None, schema_version: int = 1) -> Path:
    """Convert an MP4 plus its consented replay-safe control-event sidecar into workflow JSON.

    MP4 pixels alone cannot establish reliable mouse/keyboard semantics; a matching sidecar is required.
    """
    import hashlib
    import re
    if schema_version not in (1, 2):
        raise ValueError("Unsupported workflow schema.")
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
    allowed = {"mouse_down", "key_down", "key_up", "mouse_scroll", "clear_input", "shortcut", "text"}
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
        elif action == "shortcut":
            step["keys"] = workflow_schema.shortcut_keys(event.get("keys"))
        elif action == "text":
            value = event.get("text")
            if event.get("text_opt_in") is not True or not isinstance(value, str) or not 0 < len(value) <= 10000:
                raise ValueError("Recording contains text without explicit opt-in")
            step.update({"action": "paste_text", "text": value, "text_opt_in": True})
            if steps and steps[-1]["action"] == "paste_text" and len(steps[-1]["text"]) + len(value) <= 10000:
                steps[-1]["text"] += value
                continue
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
        "privacy": {"typed_text_recorded": any(step.get("text_opt_in") is True for step in steps),
                    "clipboard_recorded": False, "local_only": True},
        "source_recording": {"filename": filename, "sha256": digest.hexdigest()}
    }
    if schema_version == 2:
        payload = workflow_schema.convert_v1_to_v2(payload)
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, target)
    return target
