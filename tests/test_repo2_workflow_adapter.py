import unittest
from agent.repo2_workflow_adapter import convert_repo2_document,make_screen_verifier

class Repo2AdapterTests(unittest.TestCase):
 def doc(self,steps):
  return {"schema_version":1,"coordinate_space":"normalized_0_to_1","workflow_name":"sample","steps":steps}
 def test_mapping_preserves_normalized_screen_coordinates(self):
  out=convert_repo2_document(self.doc([{"action":"click","x":.25,"y":.75}]))
  step=out["steps"][0]
  self.assertEqual(out["schema_version"],2)
  self.assertEqual(step["target"]["coordinates"],{"x":.25,"y":.75})
  self.assertEqual(step["target"]["coordinate_mode"],"screen")
 def test_text_requires_opt_in_and_maps_to_v2(self):
  out=convert_repo2_document(self.doc([{"action":"type_text","text":"sample","text_opt_in":True}]))
  self.assertEqual(out["steps"][0]["action"],"text")
  self.assertTrue(out["steps"][0]["text_opt_in"])
  with self.assertRaises(ValueError):
   convert_repo2_document(self.doc([{"action":"type_text","text":"sample"}]))
 def test_app_context_is_focus_not_launch(self):
  out=convert_repo2_document(self.doc([{"action":"open_app","app":"notepad.exe"}]))
  self.assertEqual(out["steps"][0]["action"],"wait")
  self.assertEqual(out["steps"][0]["context"]["process_name"],"notepad.exe")
 def test_ocr_hook_uses_deterministic_then_optional_text_model(self):
  calls=[]
  verify=make_screen_verifier(deterministic_check=lambda block:False,text_verifier=lambda block:calls.append(block) or True)
  self.assertTrue(verify({"type":"ocr","expected":"hello"}))
  self.assertEqual(len(calls),1)
 def test_rejects_non_normalized(self):
  with self.assertRaises(ValueError):
   convert_repo2_document({"schema_version":1,"coordinate_space":"pixels","steps":[{"action":"click","x":20,"y":20}]})

if __name__=="__main__":unittest.main()
