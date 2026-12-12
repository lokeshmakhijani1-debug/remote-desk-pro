'''Post-step verification checkpoints and on-screen value extraction.'''
from __future__ import annotations

import os

try:
    import adaptive_replay as adaptive
    import vision
except ModuleNotFoundError:
    from agent import adaptive_replay as adaptive
    from agent import vision


def foreground_title() -> str:
    try:
        import win32gui
        return str(win32gui.GetWindowText(win32gui.GetForegroundWindow()) or '')
    except Exception:
        return ''


def foreground_urls() -> list[str]:
    '''Values of edit controls in the foreground window (includes the address bar).'''
    values = []
    try:
        import win32gui
        from pywinauto import Desktop
        window = Desktop(backend='uia').window(handle=win32gui.GetForegroundWindow())
        for control in window.descendants(control_type='Edit'):
            try:
                label = str(control.window_text() or '').casefold()
                if 'address' in label or 'url' in label:
                    values.append(str(control.get_value() or ''))
            except Exception:
                continue
    except Exception:
        pass
    return values


def screen_text() -> str:
    try:
        import pyautogui
        return str(adaptive.load_pytesseract().image_to_string(pyautogui.screenshot()))
    except Exception:
        return ''


def check(verify: dict) -> bool:
    '''Run one verification probe. Anything that cannot be checked counts as not verified.'''
    kind = verify.get('type')
    expected = str(verify.get('expected', ''))
    if not expected:
        return False
    wanted = ' '.join(expected.casefold().split())
    if kind == 'window_title':
        return wanted in ' '.join(foreground_title().casefold().split())
    if kind == 'url':
        return any(expected.casefold() in url.casefold() for url in foreground_urls())
    if kind == 'ocr':
        return wanted in ' '.join(screen_text().casefold().split())
    if kind == 'uia':
        return adaptive._uia_anchor({'name': expected}) is not None
    if kind == 'template':
        return adaptive._template_anchor({'template_png': expected}, (0, 0)) is not None
    return False


def wait_verify(verify: dict, checker=None, cancel_event=None) -> bool:
    probe = checker or check

    def done():
        return bool(cancel_event is not None and cancel_event.is_set()) or bool(probe(verify))

    passed = adaptive.wait_until(done, verify.get('timeout_ms', 5000) / 1000)
    return passed and not (cancel_event is not None and cancel_event.is_set())


def extract_value(step: dict, window_bounds=None) -> str | None:
    '''Read a value from the targeted UIA control, else ask the local vision model.'''
    anchor = step.get('anchor') or {}
    name = ' '.join(str(anchor.get('name', '')).casefold().split())
    role = str(anchor.get('role', '')).casefold()
    if os.name == 'nt' and (name or role):
        try:
            from pywinauto import Desktop
            for window in Desktop(backend='uia').windows():
                for control in window.descendants():
                    try:
                        label = ' '.join(str(control.window_text() or '').casefold().split())
                        kind = str(control.element_info.control_type or '').casefold()
                        if (name and name != label) or (role and role != kind):
                            continue
                        if window_bounds:
                            rect = control.rectangle()
                            x, y = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
                            if not (window_bounds[0] <= x <= window_bounds[2] and window_bounds[1] <= y <= window_bounds[3]):
                                continue
                        element = getattr(control.element_info, 'element', None)
                        if element is not None and element.CurrentIsPassword:
                            return None
                        getter = getattr(control, 'get_value', None)
                        value = getter() if getter else control.window_text()
                        return str(value)[:10000] if value else None
                    except Exception:
                        continue
        except Exception:
            pass
    if anchor.get('vision_prompt'):
        return vision.read_value(anchor['vision_prompt'])
    return None
