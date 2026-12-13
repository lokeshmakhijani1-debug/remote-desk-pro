"""Adapter from repo-2 normalized workflow JSON into Remote Desk Pro schema-v2.

This deliberately reuses WorkflowReplayEngine/runtime_step rather than introducing
a second desktop-input backend. Coordinates remain normalized and screen-relative.
"""
from __future__ import annotations
from copy import deepcopy
from typing import Any
try:
    from agent import workflow_schema
except ImportError:
    import workflow_schema

ACTIONS={"open_app","focus_window","wait","mouse_move","click","type_text","shortcut","key_press","ocr_check"}

def convert_repo2_document(document:dict[str,Any])->dict[str,Any]:
    if not isinstance(document,dict) or document.get("schema_version")!=1:
        raise ValueError("Expected repo-2 schema_version=1.")
    if document.get("coordinate_space")!="normalized_0_to_1":
        raise ValueError("Only normalized_0_to_1 coordinates can be imported.")
    source_steps=document.get("steps")
    if not isinstance(source_steps,list) or not 1<=len(source_steps)<=1000:
        raise ValueError("Workflow must contain 1..1000 steps.")
    converted=[]
    for index,source in enumerate(source_steps,1):
        if not isinstance(source,dict) or source.get("action") not in ACTIONS:
            raise ValueError(f"Step {index}: unsupported repo-2 action.")
        action=source["action"]
        step={"id":f"repo2-step-{index}","delay_ms":0}
        if action=="open_app":
            app=str(source.get("app","")).strip()
            if not app: raise ValueError(f"Step {index}: app is required.")
            # Engine focuses an already-running process; it does not launch applications.
            step.update({"action":"wait","timeout_ms":0,"context":{"process_name":app}})
        elif action=="focus_window":
            title=str(source.get("title","")).strip()
            if not title: raise ValueError(f"Step {index}: title is required.")
            step.update({"action":"wait","timeout_ms":0,"context":{"window_title":title}})
        elif action=="wait":
            ms=source.get("duration_ms",0)
            if type(ms) is not int or not 0<=ms<=120000: raise ValueError(f"Step {index}: invalid wait.")
            step.update({"action":"wait","timeout_ms":ms})
        elif action in {"mouse_move","click"}:
            x,y=source.get("x"),source.get("y")
            if not all(isinstance(v,(int,float)) and not isinstance(v,bool) and 0<=v<=1 for v in (x,y)):
                raise ValueError(f"Step {index}: coordinates must be normalized 0..1.")
            target={"coordinates":{"x":float(x),"y":float(y)},"coordinate_mode":"screen"}
            step.update({"action":action,"target":target})
            if action=="click":
                button=source.get("button","left")
                if button not in {"left","middle","right"}: raise ValueError(f"Step {index}: invalid button.")
                step["button"]=button
        elif action=="type_text":
            value=source.get("text")
            if not isinstance(value,str) or not 1<=len(value)<=10000 or source.get("text_opt_in") is not True:
                raise ValueError(f"Step {index}: text requires explicit text_opt_in=true.")
            step.update({"action":"text","value":value,"text_opt_in":True})
        elif action=="shortcut":
            keys=source.get("keys")
            step.update({"action":"shortcut","keys":deepcopy(keys)})
        elif action=="key_press":
            key=str(source.get("key","")).lower()
            step.update({"action":"key","key":key})
            if source.get("text_opt_in") is True: step["text_opt_in"]=True
        elif action=="ocr_check":
            expected=source.get("expected")
            if not isinstance(expected,str) or not expected.strip(): raise ValueError(f"Step {index}: OCR expected text required.")
            step.update({"action":"wait","timeout_ms":0,
                         "verify":{"type":"ocr","expected":expected[:90000],"timeout_ms":5000}})
        converted.append(step)
    result={"schema_version":2,"coordinate_space":"normalized_0_to_1",
            "name":str(document.get("workflow_name","Imported repo-2 workflow"))[:80],
            "steps":converted,"step_count":len(converted),
            "notes":"Imported from repo-2 schema v1; normalized screen coordinates retained."}
    workflow_schema.validate_host_workflow(result)
    return result

def load_and_convert(path):
    import json
    from pathlib import Path
    return convert_repo2_document(json.loads(Path(path).read_text(encoding="utf-8")))

def make_screen_verifier(*,text_verifier=None,vision_verifier=None,deterministic_check=None):
    """Return the WorkflowReplayEngine verifier hook.

    Deterministic OCR/UIA/window/template checks always run first. Optional
    callbacks can then route an OCR failure to llama3.2:3b or a visual failure
    to moondream. Callbacks receive the verify dict and must return bool.
    """
    if deterministic_check is None:
        try: from agent.verification import check as deterministic_check
        except ImportError: from verification import check as deterministic_check
    def verify(block):
        try:
            if deterministic_check(block): return True
        except Exception:
            pass
        kind=block.get("type") if isinstance(block,dict) else None
        callback=text_verifier if kind=="ocr" else vision_verifier if kind in {"uia","template"} else None
        if callback is None: return False
        try: return bool(callback(block))
        except Exception: return False
    return verify
