"""Three-tier adaptive replay: Windows UIA, OCR text anchors, then relative coordinates."""
from __future__ import annotations
import difflib
import time
from typing import Any, Callable

def load_pytesseract():
    '''Import pytesseract and point it at a Windows Tesseract install that is not on PATH.'''
    import os
    import shutil
    import pytesseract
    engine = getattr(pytesseract, 'pytesseract', None)
    if os.name == 'nt' and engine is not None and not shutil.which(engine.tesseract_cmd):
        roots = [os.getenv('ProgramFiles'), os.getenv('ProgramFiles(x86)'),
                 os.path.join(os.getenv('LOCALAPPDATA', ''), 'Programs')]
        candidates = [os.getenv('TESSERACT_CMD')] + [
            os.path.join(root, 'Tesseract-OCR', 'tesseract.exe') for root in roots if root]
        for candidate in candidates:
            if candidate and os.path.isfile(candidate):
                engine.tesseract_cmd = candidate
                break
    return pytesseract

def runtime_capabilities() -> dict[str, bool]:
    '''Report which optional replay tiers can actually run on this host.'''
    import importlib
    import shutil
    found = {}
    for name, module in (('uia', 'pywinauto'), ('template', 'cv2')):
        try:
            importlib.import_module(module)
            found[name] = True
        except Exception:
            found[name] = False
    try:
        engine = load_pytesseract().pytesseract.tesseract_cmd
        found['ocr'] = bool(shutil.which(engine))
    except Exception:
        found['ocr'] = False
    found['captcha_detection'] = found['uia'] or found['ocr']
    return found

def _uia_anchor(anchor: dict[str, Any], window_bounds=None):
    if not anchor.get("name") and not anchor.get("role"):
        return None
    try:
        from pywinauto import Desktop
        expected = " ".join(str(anchor.get("name", "")).casefold().split())
        role = str(anchor.get("role", "")).casefold()
        best = None
        for window in Desktop(backend="uia").windows():
            for control in window.descendants():
                try:
                    name = " ".join(str(control.window_text() or "").casefold().split())
                    actual_role = str(control.element_info.control_type or "").casefold()
                    score = difflib.SequenceMatcher(None, expected, name).ratio() if expected and name else 0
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
    expected = " ".join(str(anchor.get("text", "")).casefold().split())
    if not expected:
        return None
    try:
        import pyautogui
        pytesseract = load_pytesseract()
        from pytesseract import Output
        data = pytesseract.image_to_data(pyautogui.screenshot(), output_type=Output.DICT)
        groups: dict[tuple[int,int,int], list[int]] = {}
        for i, token in enumerate(data.get("text", [])):
            if str(token).strip():
                groups.setdefault((int(data["block_num"][i]), int(data["par_num"][i]), int(data["line_num"][i])), []).append(i)
        best = None
        for indices in groups.values():
            text = " ".join(str(data["text"][i]).strip() for i in indices)
            score = difflib.SequenceMatcher(None, expected, " ".join(text.casefold().split())).ratio()
            if best is None or score > best[0]:
                left=min(int(data["left"][i]) for i in indices)
                top=min(int(data["top"][i]) for i in indices)
                right=max(int(data["left"][i])+int(data["width"][i]) for i in indices)
                bottom=max(int(data["top"][i])+int(data["height"][i]) for i in indices)
                best=(score,((left+right)//2,(top+bottom)//2))
        return best[1] if best and best[0] >= 0.72 else None
    except Exception:
        return None

def _template_anchor(anchor: dict[str, Any], screen_size: tuple[int,int]):
    """Optional icon-only match using a bounded, caller-supplied PNG patch."""
    encoded = anchor.get("template_png")
    if not isinstance(encoded, str) or len(encoded) > 90000:
        return None
    try:
        import base64
        import cv2
        import numpy as np
        import pyautogui
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > 65536:
            return None
        template = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        screen = cv2.cvtColor(np.asarray(pyautogui.screenshot()), cv2.COLOR_RGB2GRAY)
        if template is None or template.size == 0 or template.shape[0] > screen.shape[0] or template.shape[1] > screen.shape[1]:
            return None
        result = cv2.matchTemplate(screen, template, cv2.TM_CCOEFF_NORMED)
        _, score, _, location = cv2.minMaxLoc(result)
        if score < 0.86:
            return None
        return (location[0] + template.shape[1]//2, location[1] + template.shape[0]//2)
    except Exception:
        return None

def resolve_target(step: dict[str, Any], screen_size: tuple[int,int],
                   window_bounds: tuple[int,int,int,int] | None = None, *,
                   uia_resolver: Callable[[dict[str,Any],Any],Any] | None = None,
                   ocr_resolver: Callable[[dict[str,Any]],Any] | None = None,
                   vision_resolver: Callable[[str,Any],Any] | None = None,
                   strategy: str | None = None) -> dict[str,Any]:
    anchor = step.get("anchor") if isinstance(step.get("anchor"),dict) else {}
    tiers=[]
    if anchor.get("name") or anchor.get("role"): tiers.append("uia")
    if anchor.get("text"): tiers.append("ocr")
    if anchor.get("template_png"): tiers.append("template")
    if anchor or step.get("intent"): tiers.append("vision")
    tiers.append("relative")
    if strategy: tiers=[strategy]
    attempts=[]
    for tier in tiers:
        point=None
        try:
            if tier=="uia" and (anchor.get("name") or anchor.get("role")):
                point=(uia_resolver or _uia_anchor)(anchor,window_bounds)
            elif tier=="ocr" and anchor.get("text"):
                point=(ocr_resolver or _ocr_anchor)(anchor)
            elif tier=="template" and anchor.get("template_png"):
                point=_template_anchor(anchor,screen_size)
            elif tier=="vision" and anchor.get("vision_prompt"):
                if vision_resolver is None:
                    try: from vision import locate as vision_resolver
                    except ModuleNotFoundError: from agent.vision import locate as vision_resolver
                point=vision_resolver(anchor["vision_prompt"],screen_size)
            elif tier=="vision":
                # Ollama by default; cloud providers only when RDP_VISION_PROVIDER selects one.
                try: from agent.llm_provider import VisionProvider
                except ModuleNotFoundError: from llm_provider import VisionProvider
                found=VisionProvider().resolve_target(step.get("intent") or anchor.get("name") or anchor.get("text") or step.get("action"))
                if found.get("found") and float(found.get("confidence",0))>=0.65:
                    point=(round(float(found["x"])*(screen_size[0]-1)),round(float(found["y"])*(screen_size[1]-1)))
        except Exception:
            point=None
        attempts.append(tier)
        if point and len(point)==2:
            return {"x":int(point[0]),"y":int(point[1]),"strategy":tier,"attempts":attempts}
        if tier=="relative":
            sw,sh=max(1,int(screen_size[0])),max(1,int(screen_size[1]))
            x=max(0.0,min(1.0,float(step.get("x",0))))
            y=max(0.0,min(1.0,float(step.get("y",0))))
            if window_bounds and step.get("coordinate_mode") != "screen":
                left,top,right,bottom=window_bounds
                if right>left and bottom>top:
                    return {"x":round(left+x*(right-left)),"y":round(top+y*(bottom-top)),"strategy":"relative","attempts":attempts}
            return {"x":round(x*(sw-1)),"y":round(y*(sh-1)),"strategy":"normalized","attempts":attempts}
    return {"x":0,"y":0,"strategy":"unresolved","attempts":attempts}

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

def wait_for_anchor(anchor: dict[str,Any], timeout_seconds: float=15.0, *, uia_resolver=None, ocr_resolver=None,
                    scroll_until_found: bool=False, max_scroll_attempts: int=5, scroll_delta: int=-3) -> bool:
    def ready():
        if anchor.get("name") or anchor.get("role"):
            point=(uia_resolver or _uia_anchor)(anchor,None)
            if point and len(point)==2 and point[0]>=0 and point[1]>=0:
                return True
        if anchor.get("text"):
            point=(ocr_resolver or _ocr_anchor)(anchor)
            return bool(point and len(point)==2 and point[0]>=0 and point[1]>=0)
        return False
    if ready(): return True
    if scroll_until_found:
        try:
            import pyautogui
            for _ in range(max(0,min(int(max_scroll_attempts),20))):
                pyautogui.scroll(int(scroll_delta))
                if wait_until(ready,min(1.0,max(0.1,float(timeout_seconds)))):
                    return True
        except Exception:
            pass
    return wait_until(ready,timeout_seconds)

def wait_for_target_stability(step: dict[str,Any], screen_size: tuple[int,int], window_bounds=None,
                              timeout_seconds: float=15.0, *, uia_resolver=None, ocr_resolver=None) -> bool:
    anchor=step.get("anchor") if isinstance(step.get("anchor"),dict) else {}
    if not anchor: return True
    def stable():
        for tier in ("uia","ocr","template"):
            result=resolve_target(step,screen_size,window_bounds,uia_resolver=uia_resolver,
                                  ocr_resolver=ocr_resolver,strategy=tier)
            if result["strategy"]==tier and result["x"]>=0 and result["y"]>=0:
                return True
        return False
    return wait_until(stable,timeout_seconds)

def dismiss_common_popups(window_bounds=None) -> bool:
    """Dismiss common non-destructive buttons in the active window only."""
    labels={"close","dismiss","not now","skip","ok","×","x","accept cookies","reject optional"}
    try:
        from pywinauto import Desktop
        for window in Desktop(backend="uia").windows():
            for control in window.descendants():
                try:
                    role=str(control.element_info.control_type or "").casefold()
                    label=" ".join(str(control.window_text() or "").casefold().split())
                    if role!="button" or label not in labels: continue
                    rect=control.rectangle()
                    if rect.right<=rect.left or rect.bottom<=rect.top: continue
                    x=(rect.left+rect.right)//2; y=(rect.top+rect.bottom)//2
                    if window_bounds and not (window_bounds[0]<=x<=window_bounds[2] and window_bounds[1]<=y<=window_bounds[3]): continue
                    control.click_input()
                    return True
                except Exception: continue
    except Exception: pass
    try:
        import pyautogui
        pytesseract = load_pytesseract()
        from pytesseract import Output
        data=pytesseract.image_to_data(pyautogui.screenshot(),output_type=Output.DICT)
        for i,token in enumerate(data.get("text",[])):
            if " ".join(str(token).casefold().split()) in labels:
                x=int(data["left"][i])+int(data["width"][i])//2
                y=int(data["top"][i])+int(data["height"][i])//2
                if not window_bounds or (window_bounds[0]<=x<=window_bounds[2] and window_bounds[1]<=y<=window_bounds[3]):
                    pyautogui.click(x,y); return True
    except Exception: pass
    return False

def detect_human_intervention() -> str | None:
    """Detect CAPTCHA/OTP challenges without attempting to solve them."""
    terms=("captcha","verify you are human","enter otp","enter verification code","two-factor","two factor authentication")
    try:
        import pyautogui
        pytesseract = load_pytesseract()
        text=str(pytesseract.image_to_string(pyautogui.screenshot())).casefold()
        for term in terms:
            if term in text: return term
    except Exception: pass
    try:
        from pywinauto import Desktop
        for window in Desktop(backend="uia").windows():
            for control in window.descendants():
                try:
                    text=str(control.window_text() or "").casefold()
                    for term in terms:
                        if term in text: return term
                except Exception: continue
    except Exception: pass
    return None

def dismiss_known_popups(handler: Callable[[],bool] | None) -> bool:
    """Invoke only an explicitly supplied, application-specific safe popup handler."""
    if handler is None:
        return False
    try:
        return bool(handler())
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
