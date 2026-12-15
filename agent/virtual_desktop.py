"""Windows virtual desktop bounds (including monitors left/above the primary)."""
from __future__ import annotations

def get_virtual_bounds():
    try:
        import ctypes
        user32=ctypes.windll.user32
        left=int(user32.GetSystemMetrics(76))
        top=int(user32.GetSystemMetrics(77))
        width=int(user32.GetSystemMetrics(78))
        height=int(user32.GetSystemMetrics(79))
        if width>1 and height>1:
            return left,top,width,height
    except Exception:
        pass
    import pyautogui
    size=pyautogui.size()
    return 0,0,int(size.width),int(size.height)

def normalize_point(x, y, bounds):
    left, top, width, height = bounds
    if not (left <= x < left + width and top <= y < top + height):
        return None
    return ((float(x)-left)/max(1,width-1),(float(y)-top)/max(1,height-1))
