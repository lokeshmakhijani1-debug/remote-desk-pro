"""Three-tier adaptive replay: Windows UIA, OCR text anchors, then relative coordinates."""
from __future__ import annotations
import difflib
import os
import shutil
import time
from pathlib import Path
from typing import Any, Callable


def _configure_tesseract():
    try:
        import pytesseract
        for candidate in (os.environ.get("TESSERACT_CMD"),
                          r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                          r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
                          shutil.which("tesseract")):
            if candidate and Path(candidate).is_file():
                pytesseract.pytesseract.tesseract_cmd = str(candidate)
                return str(candidate)
        return pytesseract.pytesseract.tesseract_cmd
    except Exception:
        return None


def _uia_segment(control):
    info = control.element_info
    role = str(getattr(info, "control_type", "") or "")[:48]
    aid = str(getattr(info, "automation_id", "") or "")[:128]
    name = "" if role.casefold() == "edit" else str(control.window_text() or "").strip()[:100]
    return {"role": role, "automation_id": aid, "name": name}


def _uia_path_for_control(control, max_depth=12):
    path, current = [], control
    for _ in range(max_depth):
        if current is None:
            break
        try:
            path.append(_uia_segment(current))
            current = current.parent()
        except Exception:
            break
    path.reverse()
    return path


def _uia_path_matches(control, expected_path):
    actual, current = [], control
    for _ in range(12):
        if current is None:
            break
        try:
            actual.append(_uia_segment(current))
            current = current.parent()
        except Exception:
            break
    actual.reverse()
    if len(actual) < len(expected_path):
        return False
    actual = actual[-len(expected_path):]
    for wanted, found in zip(expected_path, actual):
        for key in ("automation_id", "role", "name"):
            value = str(wanted.get(key, "")).casefold().strip()
            if value and value != str(found.get(key, "")).casefold().strip():
                return False
    return True


def _uia_anchor(anchor: dict[str, Any], window_bounds=None):
    if not any(anchor.get(k) for k in ("name", "automation_id", "text", "uia_path")):
        return None
    try:
        from pywinauto import Desktop
        expected = " ".join(str(anchor.get("name") or anchor.get("text") or "").casefold().split())
        role = str(anchor.get("role", "")).casefold()
        expected_id = str(anchor.get("automation_id", "")).casefold()
        best = None
        path = anchor.get("uia_path") if isinstance(anchor.get("uia_path"), list) else []
        for window in Desktop(backend="uia").windows():
            for control in window.descendants():
                try:
                    if path and _uia_path_matches(control, path):
                        rect = control.rectangle()
                        point = ((rect.left+rect.right)//2, (rect.top+rect.bottom)//2)
                        if not window_bounds or (window_bounds[0] <= point[0] <= window_bounds[2] and window_bounds[1] <= point[1] <= window_bounds[3]):
                            return point
                    name = " ".join(str(control.window_text() or "").casefold().split())
                    actual_role = str(control.element_info.control_type or "").casefold()
                    actual_id = str(getattr(control.element_info, "automation_id", "") or "").casefold()
                    score = 1.0 if expected_id and actual_id==expected_id else (difflib.SequenceMatcher(None, expected, name).ratio() if expected and name else 0)
                    if (not expected or score >= 0.78) and (not role or role == actual_role):
                        rect = control.rectangle()
                        point = ((rect.left+rect.right)//2, (rect.top+rect.bottom)//2)
                        if not window_bounds or (window_bounds[0] <= point[0] <= window_bounds[2] and window_bounds[1] <= point[1] <= window_bounds[3]):
                            if best is None or score > best[0]:
                                best = (score, point)
                except Exception:
                    continue
        return best[1] if best else None
    except Exception:
        return None

def _ocr_anchor(anchor: dict[str, Any]):
    expected=" ".join(str(anchor.get("text","")).casefold().split())
    if not expected:return None
    try:
        import pyautogui,pytesseract
        _configure_tesseract()
        from pytesseract import Output
        width,height=pyautogui.size()
        bounds=anchor.get("search_region") or anchor.get("bounds")
        regions=[]
        if isinstance(bounds,(list,tuple)) and len(bounds)==4:
            left,top,right,bottom=map(int,bounds)
            cx,cy=(left+right)//2,(top+bottom)//2
            base_w,base_h=max(40,right-left),max(30,bottom-top)
            for factor in (1.0,1.5,2.25,3.0):
                w=min(width,int(base_w*factor));h=min(height,int(base_h*factor))
                x=max(0,min(width-w,cx-w//2));y=max(0,min(height-h,cy-h//2))
                region=(x,y,w,h)
                if region not in regions:regions.append(region)
        regions.append(None)
        best=None
        for region in regions:
            shot=pyautogui.screenshot(region=region) if region else pyautogui.screenshot()
            data=pytesseract.image_to_data(shot,output_type=Output.DICT)
            groups:dict[tuple[int,int,int],list[int]]={}
            min_confidence=float(anchor.get("min_confidence",55))
            for i,token in enumerate(data.get("text",[])):
                try:confidence=float(data.get("conf",[])[i])
                except Exception:confidence=0
                if str(token).strip() and confidence>=min_confidence:
                    groups.setdefault((int(data["block_num"][i]),int(data["par_num"][i]),int(data["line_num"][i])),[]).append(i)
            for indices in groups.values():
                text=" ".join(str(data["text"][i]).strip() for i in indices)
                score=difflib.SequenceMatcher(None,expected," ".join(text.casefold().split())).ratio()
                if best is None or score>best[0]:
                    left=min(int(data["left"][i]) for i in indices);top=min(int(data["top"][i]) for i in indices)
                    right=max(int(data["left"][i])+int(data["width"][i]) for i in indices)
                    bottom=max(int(data["top"][i])+int(data["height"][i]) for i in indices)
                    ox,oy=(region[0],region[1]) if region else (0,0)
                    best=(score,((left+right)//2+ox,(top+bottom)//2+oy))
            if best and best[0]>=float(anchor.get("threshold",0.72)):return best[1]
        return None
    except Exception:return None

def resolve_target(step: dict[str, Any], screen_size: tuple[int,int],
                   window_bounds: tuple[int,int,int,int] | None = None, *,
                   uia_resolver: Callable[[dict[str,Any],Any],Any] | None = None,
                   ocr_resolver: Callable[[dict[str,Any]],Any] | None = None,
                   monitor_bounds: tuple[int,int,int,int] | None = None) -> dict[str,Any]:
    anchor = step.get("anchor") if isinstance(step.get("anchor"),dict) else {}
    attempts=[]
    if anchor.get("name") or anchor.get("automation_id") or anchor.get("text") or anchor.get("uia_path") or (anchor.get("role") and uia_resolver is not None):
        try:
            point=(uia_resolver or _uia_anchor)(anchor,window_bounds)
            if point and len(point)==2:
                return {"x":int(point[0]),"y":int(point[1]),"strategy":"uia","attempts":["uia"]}
        except Exception:
            pass
        attempts.append("uia")
    if anchor.get("dom"):
        try:
            point=_dom_anchor(anchor)
            if point and len(point)==2:return {"x":int(point[0]),"y":int(point[1]),"strategy":"dom","attempts":attempts+["dom"]}
        except Exception:pass
        attempts.append("dom")
    if anchor.get("text"):
        try:
            point=(ocr_resolver or _ocr_anchor)(anchor)
            if point and len(point)==2:
                return {"x":int(point[0]),"y":int(point[1]),"strategy":"ocr","attempts":attempts+["ocr"]}
        except Exception:
            pass
        attempts.append("ocr")
    if anchor.get("template") or anchor.get("template_path"):
        try:
            point=_template_anchor(anchor)
            if point and len(point)==2:return {"x":int(point[0]),"y":int(point[1]),"strategy":"template","attempts":attempts+["template"]}
        except Exception:pass
        attempts.append("template")
    sw,sh=max(1,int(screen_size[0])),max(1,int(screen_size[1]))
    x=max(0.0,min(1.0,float(step.get("x",0))))
    y=max(0.0,min(1.0,float(step.get("y",0))))
    if window_bounds and step.get("coordinate_mode")!="screen":
        left,top,right,bottom=window_bounds
        if right>left and bottom>top:
            return {"x":round(left+x*(right-left)),"y":round(top+y*(bottom-top)),"strategy":"relative","attempts":attempts+["relative"]}
    if monitor_bounds:
        left,top,right,bottom=monitor_bounds
        if right>left and bottom>top:
            return {"x":round(left+x*(right-left-1)),"y":round(top+y*(bottom-top-1)),"strategy":"monitor-relative","attempts":attempts+["monitor-relative"]}
    return {"x":round(x*(sw-1)),"y":round(y*(sh-1)),"strategy":"normalized","attempts":attempts+["normalized"]}

def wait_until(predicate: Callable[[],bool], timeout_seconds: float, interval_seconds: float=0.2) -> bool:
    deadline=time.monotonic()+max(0.0,min(float(timeout_seconds),120.0))
    while True:
        try:
            if predicate():
                return True
        except Exception:
            pass
        remaining=deadline-time.monotonic()
        if remaining<=0:
            return False
        time.sleep(min(max(0.05,float(interval_seconds)),remaining))

def wait_for_anchor(anchor: dict[str,Any], timeout_seconds: float=15.0, *, uia_resolver=None, ocr_resolver=None) -> bool:
    def ready():
        if anchor.get("name") or anchor.get("automation_id") or anchor.get("text") or anchor.get("uia_path"):
            if (uia_resolver or _uia_anchor)(anchor,None):
                return True
        if anchor.get("text"):
            return bool((ocr_resolver or _ocr_anchor)(anchor))
        return False
    return wait_until(ready,timeout_seconds)

def dismiss_known_popups(handler: Callable[[],bool] | None) -> bool:
    """Invoke only an explicitly supplied, application-specific safe popup handler."""
    if handler is None:
        return False
    try:
        return bool(handler())
    except Exception:
        return False

def clear_input_and_verify(control, key_sender: Callable[[],None], focus_verifier: Callable[[],bool]) -> bool:
    """Focus an accessibility Edit control, send Ctrl+A, and verify focus remains on it."""
    if control is None:
        return False
    try:
        control.set_focus()
        key_sender()
        return bool(focus_verifier())
    except Exception:
        return False


def clear_input_and_verify(control, key_sender: Callable[[],None], focus_verifier: Callable[[],bool] | None = None) -> bool:
    """Focus current UIA control, send Ctrl+A, then verify focus remains."""
    if control is None:
        try:
            from pywinauto import Desktop
            control = Desktop(backend="uia").get_focus()
        except Exception:
            return False
    try:
        control.set_focus()
        key_sender()
        if focus_verifier is not None:
            return bool(focus_verifier())
        try:
            return bool(control.has_keyboard_focus())
        except Exception:
            try:
                return bool(control.element_info.has_keyboard_focus)
            except Exception:
                return False
    except Exception:
        return False


def _dom_anchor(anchor: dict[str, Any]):
    dom=anchor.get("dom") if isinstance(anchor.get("dom"),dict) else anchor
    selector=dom.get("css")
    if not selector and not (dom.get("role") and (dom.get("aria") or dom.get("text"))): return None
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser=None
            for port in (9222,9223,9224,9225):
                try: browser=pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}",timeout=700); break
                except Exception: continue
            if not browser:return None
            expected_url=str(dom.get("url",""))
            for page in [p for c in browser.contexts for p in c.pages]:
                try:
                    if expected_url:
                        from urllib.parse import urlsplit
                        expected=urlsplit(expected_url);actual=urlsplit(page.url)
                        if (expected.scheme,expected.netloc,expected.path.rstrip("/"))!=(actual.scheme,actual.netloc,actual.path.rstrip("/")):continue
                    loc=page.locator(selector).first if selector else page.get_by_role(dom["role"],name=dom.get("aria") or dom.get("text"),exact=True).first
                    loc.wait_for(state="visible",timeout=1200);loc.scroll_into_view_if_needed(timeout=1200)
                    box=loc.bounding_box()
                    if box:
                        metrics=page.evaluate("()=>({sx:window.screenX,sy:window.screenY,dx:(window.outerWidth-window.innerWidth)/2,dy:window.outerHeight-window.innerHeight-(window.outerWidth-window.innerWidth)/2,dpr:window.devicePixelRatio||1})")
                        dpr=float(metrics.get("dpr",1))
                        return (round((metrics["sx"]+metrics["dx"]+box["x"]+box["width"]/2)*dpr),
                                round((metrics["sy"]+metrics["dy"]+box["y"]+box["height"]/2)*dpr))
                except Exception: continue
    except Exception: pass
    return None

def _template_anchor(anchor: dict[str, Any]):
    template=anchor.get("template_path") or anchor.get("template")
    if not template:return None
    try:
        import cv2, numpy as np, pyautogui
        needle=cv2.imread(str(template),cv2.IMREAD_COLOR)
        if needle is None:return None
        screen=cv2.cvtColor(np.asarray(pyautogui.screenshot()),cv2.COLOR_RGB2BGR)
        best=None
        for scale in (0.80,0.85,0.90,0.95,1.0,1.05,1.10,1.15,1.20,1.25):
            resized=cv2.resize(needle,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA if scale<1 else cv2.INTER_CUBIC)
            h,w=resized.shape[:2]
            if h>screen.shape[0] or w>screen.shape[1]:continue
            result=cv2.matchTemplate(screen,resized,cv2.TM_CCOEFF_NORMED);_,score,_,loc=cv2.minMaxLoc(result)
            if best is None or score>best[0]:best=(score,(loc[0]+w//2,loc[1]+h//2))
        return best[1] if best and best[0]>=float(anchor.get("template_threshold",0.82)) else None
    except Exception:return None
