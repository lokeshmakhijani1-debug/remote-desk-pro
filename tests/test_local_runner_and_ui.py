import importlib.util, json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('local_runner', ROOT / 'scripts' / 'test_workflow_local.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def _save(tmp_path, steps):
    path = tmp_path / 'workflow_a.json'
    path.write_text(json.dumps({'schema_version': 1, 'coordinate_space': 'normalized_0_to_1', 'steps': steps}), encoding='utf-8')
    return path


def test_check_reports_missing_variable_without_input(tmp_path, capsys):
    path = _save(tmp_path, [{'action': 'paste_text', 'text': 'Hi {{name}}'}])
    assert runner.main([str(path)]) == 1
    assert runner.main([str(path), '--var', 'name=Asha']) == 0
    assert 'CHECK OK' in capsys.readouterr().out


def test_check_rejects_unknown_action(tmp_path):
    assert runner.check(_save(tmp_path, [{'action': 'shell'}]), [{}])


def test_viewer_has_standalone_run_button_and_fresh_ice():
    source = (ROOT / 'frontend' / 'src' / 'App.tsx').read_text(encoding='utf-8-sig')
    assert source.count('onClick={openWorkflowRunner}') == 3
    assert source.count('request<{ice_servers') == 2
