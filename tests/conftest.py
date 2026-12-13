"""Keep headless tests from touching the real desktop, screen or local Ollama."""
import os
import sys
import tempfile

# A None entry makes `import name` raise ImportError. Tests that need these
# modules inject their own fakes with monkeypatch.setitem.
for _name in ("pyautogui", "pywinauto", "pytesseract", "pyperclip", "psutil",
              "win32gui", "win32process", "win32con", "mss", "sounddevice"):
    sys.modules[_name] = None

os.environ["OLLAMA_URL"] = "http://127.0.0.1:9"
os.environ["RDP_VISION_ENABLED"] = "0"
# Keep test log lines and workflow files out of the real RemoteDeskPro app data.
os.environ["APPDATA"] = tempfile.mkdtemp(prefix="rdp-tests-")
