"""Opt-in spoken alerts using Windows SAPI."""
import os,threading,logging
log=logging.getLogger("remote-desk-agent.notifications")
def speak_alert(message):
 if os.getenv("RDP_TTS_ALERTS","").lower() not in ("1","true","yes","on"): return False
 text=" ".join(str(message).split())[:220]
 if not text: return False
 def worker():
  try:
   import pythoncom,win32com.client
   pythoncom.CoInitialize()
   try:
    voice=win32com.client.Dispatch("SAPI.SpVoice"); voice.Rate=0; voice.Speak(text)
   finally: pythoncom.CoUninitialize()
  except Exception: log.debug("Speech alert unavailable",exc_info=True)
 threading.Thread(target=worker,name="RDPSpokenAlert",daemon=True).start()
 return True
