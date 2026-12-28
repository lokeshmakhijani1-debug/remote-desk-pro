"""Explicit push-to-talk transcription through Groq Whisper."""
import io,json,os,uuid,wave
from urllib.request import Request,urlopen
class VoiceInputError(RuntimeError): pass
def transcribe_from_microphone(seconds=5,sample_rate=16000):
 key=os.getenv("GROQ_API_KEY","").strip()
 if not key: raise VoiceInputError("GROQ_API_KEY is required for voice input.")
 try:
  import sounddevice as sd
  import numpy as np
  audio=sd.rec(int(sample_rate*max(2,min(float(seconds),12))),samplerate=sample_rate,channels=1,dtype="int16")
  sd.wait()
 except Exception as exc: raise VoiceInputError("Microphone capture failed: "+type(exc).__name__) from exc
 buf=io.BytesIO()
 with wave.open(buf,"wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(sample_rate); w.writeframes(np.asarray(audio,dtype=np.int16).tobytes())
 boundary="----RDP"+uuid.uuid4().hex; parts=[]
 for n,v in (("model","whisper-large-v3-turbo"),("response_format","json")):
  parts.extend([f"--{boundary}\r\n".encode(),f'Content-Disposition: form-data; name="{n}"\r\n\r\n'.encode(),v.encode()+b"\r\n"])
 parts.extend([f"--{boundary}\r\n".encode(),f'Content-Disposition: form-data; name="file"; filename="command.wav"\r\n'.encode(),b"Content-Type: audio/wav\r\n\r\n",buf.getvalue(),b"\r\n",f"--{boundary}--\r\n".encode()])
 req=Request(os.getenv("GROQ_BASE_URL","https://api.groq.com/openai/v1").rstrip("/")+"/audio/transcriptions",data=b"".join(parts),headers={"Authorization":"Bearer "+key,"Content-Type":f"multipart/form-data; boundary={boundary}","User-Agent":"RemoteDeskPro/1.0"})
 try:
  with urlopen(req,timeout=45) as r: result=json.loads(r.read(200000))
  text=" ".join(str(result.get("text","")).split())
  if not text: raise ValueError("empty transcription")
  return text[:1000]
 except Exception as exc: raise VoiceInputError("Groq transcription failed: "+type(exc).__name__) from exc
