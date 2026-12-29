import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from agent.workflow_assistant import GroqWorkflowPlanner, WorkflowPlanningError, _summary
from agent.voice_input import transcribe_from_microphone, VoiceInputError
from agent.notifications import speak_alert
from agent.workflow_engine import WorkflowReplayEngine
from types import SimpleNamespace
from unittest.mock import Mock

class WorkflowAssistantTests(unittest.TestCase):
 def test_planner_is_disabled_by_default(self):
  with patch.dict(os.environ,{},clear=True):
   with self.assertRaisesRegex(WorkflowPlanningError,"disabled"): GroqWorkflowPlanner().plan("open my reports")
 def test_planner_requires_api_key(self):
  with patch.dict(os.environ,{"RDP_GROQ_PLANNER_ENABLED":"true"},clear=True):
   with self.assertRaisesRegex(WorkflowPlanningError,"GROQ_API_KEY"): GroqWorkflowPlanner().plan("open reports")
 def test_summary_omits_coordinates_and_text_payloads(self):
  data={"steps":[{"action":"paste_text","text":"private value","x":0.5,"y":0.2,
    "context":{"application":"notepad.exe","window_title":"Notes"},
    "anchor":{"name":"Save","role":"Button"}}]}
  result=_summary(data)[0]
  self.assertTrue(result["semantic"])
  self.assertNotIn("private value",str(result))
  self.assertNotIn("x",result)
 def test_groq_selection_is_bound_to_existing_workflow_and_foreground_context(self):
  with tempfile.TemporaryDirectory() as td:
   wf=Path(td,"workflow_notes.json")
   wf.write_text(json.dumps({"steps":[{"action":"mouse_down","x":0.4,"y":0.5,"anchor":{"name":"Save","role":"Button"},"context":{"application":"notepad","window_title":"Notes"}}]}))
   answer={"workflow_file":wf.name,"reason":"Matches the active notes app","confidence":0.91,"required_process":"notepad.exe","required_window_contains":"Notes"}
   class Response:
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def read(self,n): return json.dumps({"choices":[{"message":{"content":json.dumps(answer)}}]}).encode()
   with patch.dict(os.environ,{"RDP_GROQ_PLANNER_ENABLED":"true","GROQ_API_KEY":"test-secret","RDP_PLANNER_MODEL":"test-planner-model"}), \
        patch("agent.workflow_engine._active_context",return_value={"process_name":"notepad.exe","window_title":"Notes - Untitled"}), \
        patch("agent.workflow_assistant.urlopen",return_value=Response()) as send:
    result=GroqWorkflowPlanner(td).plan("save the current notes password=secret123")
   self.assertEqual(result["path"],wf)
   request=send.call_args.args[0]
   payload=json.loads(request.data)
   self.assertEqual(payload["model"],"test-planner-model")
   sent=json.dumps(payload)
   self.assertNotIn("0.4",sent)
   self.assertNotIn("secret123",sent)
   self.assertNotIn("test-secret",sent)
   self.assertNotIn("private text",sent)
 def test_groq_notepad_target_and_empty_shortcut_target_are_normalized(self):
  with tempfile.TemporaryDirectory() as td:
   Path(td,"workflow_example.json").write_text(json.dumps({"steps":[{"action":"mouse_down","x":0.3,"y":0.4,"anchor":{"name":"Save","role":"Button"},"context":{"application":"notepad"}}]}))
   answer={"workflow_file":None,"steps":[{"action":"wait","target":{"uia":"Window"}},{"action":"click","target":{"name":"Text Editor","role":"Document"}},{"action":"shortcut","key":"ctrl+a","target":None}],
    "reason":"Use the Save control","confidence":0.9,"required_process":"notepad.exe","required_window_contains":"Notes"}
   class Response:
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def read(self,n): return json.dumps({"choices":[{"message":{"content":json.dumps(answer)}}]}).encode()
   with patch.dict(os.environ,{"RDP_GROQ_PLANNER_ENABLED":"true","GROQ_API_KEY":"test"}), \
        patch("agent.workflow_engine._active_context",return_value={"process_name":"notepad.exe","window_title":"Notes - Untitled"}), \
        patch("agent.workflow_assistant.urlopen",return_value=Response()):
    result=GroqWorkflowPlanner(td).plan("save current notes password=secret123")
   self.assertTrue(result["generated"])
   document=json.loads(result["path"].read_text())
   self.assertEqual(len(document["steps"]),2)
   self.assertEqual(document["steps"][0]["target"]["uia"],"Text Editor")
   self.assertEqual(document["steps"][1]["keys"],["ctrl","a"])
   self.assertNotIn("coordinates",document["steps"][0]["target"])
 def test_groq_rejects_generated_coordinate_plan(self):
  with tempfile.TemporaryDirectory() as td:
   Path(td,"workflow_example.json").write_text(json.dumps({"steps":[{"action":"mouse_down","x":0.3,"y":0.4,"anchor":{"name":"Save","role":"Button"},"context":{"application":"notepad"}}]}))
   answer={"workflow_file":None,"steps":[{"action":"key","target":{"coordinates":{"x":0.4,"y":0.5}}}],
    "reason":"bad","confidence":0.9,"required_process":"notepad.exe","required_window_contains":"Notes"}
   class Response:
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def read(self,n): return json.dumps({"choices":[{"message":{"content":json.dumps(answer)}}]}).encode()
   with patch.dict(os.environ,{"RDP_GROQ_PLANNER_ENABLED":"true","GROQ_API_KEY":"test"}), \
        patch("agent.workflow_engine._active_context",return_value={"process_name":"notepad.exe","window_title":"Notes"}), \
        patch("agent.workflow_assistant.urlopen",return_value=Response()):
    with self.assertRaisesRegex(WorkflowPlanningError,"never coordinates"): GroqWorkflowPlanner(td).plan("save notes")
 def test_coordinate_only_workflows_are_not_sent_to_planner(self):
  with tempfile.TemporaryDirectory() as td:
   Path(td,"workflow_coords.json").write_text(json.dumps({"steps":[{"action":"mouse_down","x":0.4,"y":0.5}]}))
   with patch.dict(os.environ,{"RDP_GROQ_PLANNER_ENABLED":"true","GROQ_API_KEY":"test"}), patch("agent.workflow_engine._active_context",return_value={"process_name":"notepad.exe","window_title":"Notes"}):
    with self.assertRaisesRegex(WorkflowPlanningError,"No semantic-target"): GroqWorkflowPlanner(td).plan("do a thing")
 def test_assistant_replay_blocks_coordinate_fallback(self):
  engine=WorkflowReplayEngine()
  gui=Mock()
  state=SimpleNamespace(require_semantic_targets=True,cancel=None,size=(1920,1080),uia=None,ocr=None,vision=None,
    click_verifier=None,adaptations=[],origin=(0,0),gui=gui)
  step={"action":"mouse_down","x":0.5,"y":0.5,"anchor":{"name":"Save","role":"Button"}}
  with patch("agent.workflow_engine.wait_for_target_stability",return_value=True), patch.object(engine,"_resolve",return_value={"x":960,"y":540,"strategy":"relative","attempts":["uia"]}):
   result=engine._click(step,0,None,state)
  self.assertIn("Click failed",result)
  gui.click.assert_not_called()
 def test_speech_requires_key_without_recording(self):
  with patch.dict(os.environ,{},clear=True):
   with self.assertRaisesRegex(VoiceInputError,"GROQ_API_KEY"): transcribe_from_microphone()
 def test_tts_is_opt_in(self):
  with patch.dict(os.environ,{},clear=True):
   self.assertFalse(speak_alert("test alert"))

if __name__=="__main__": unittest.main()
