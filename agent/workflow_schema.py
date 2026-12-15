'''Workflow schema v1/v2 rules shared by the recorder, converter and replay engine.

backend/main.py mirrors these rules (the server image does not ship agent/);
tests/test_workflow_v2.py asserts that the two stay in step.
'''
from __future__ import annotations

import copy
import re
from typing import Any

V2_ACTIONS = frozenset({'click', 'text', 'paste', 'key', 'shortcut', 'scroll', 'mouse_move',
                        'clear_input', 'extract', 'wait', 'pause_captcha'})
V1_HOST_ACTIONS = frozenset({'mouse_down', 'key_down', 'key_up', 'mouse_scroll', 'clear_input',
                             'checkpoint', 'paste_text', 'shortcut'})
V1_BROWSER_HOST_ACTIONS = frozenset({'mouse_move', 'text'})
VERIFY_TYPES = frozenset({'uia', 'ocr', 'template', 'window_title', 'url'})
SAFE_KEYS = frozenset({'ctrl', 'alt', 'shift', 'win', 'enter', 'tab', 'esc', 'backspace', 'delete',
                       'up', 'down', 'left', 'right', 'home', 'end', 'pageup', 'pagedown', 'space'})
SHORTCUT_MODIFIERS = frozenset({'ctrl', 'alt', 'shift', 'win'})
SHORTCUT_LETTERS = frozenset('acvxzysfnd')
IDENTIFIER = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,63}$')


def schema_version(workflow: Any) -> int:
    '''Return 1 or 2; a missing version means 1.'''
    version = workflow.get('schema_version', 1) if isinstance(workflow, dict) else None
    if type(version) is not int or version not in (1, 2):
        raise ValueError('Unsupported workflow schema.')
    return version


def shortcut_keys(value: Any) -> list[str]:
    '''Validate an allow-listed shortcut such as ctrl+c or [alt, tab].'''
    keys = value.split('+') if isinstance(value, str) else value
    if not isinstance(keys, list) or not 2 <= len(keys) <= 4:
        raise ValueError('Invalid shortcut')
    keys = [str(key).strip().lower() for key in keys]
    *modifiers, last = keys
    shift_only = modifiers == ['shift'] and last not in SHORTCUT_LETTERS
    if not all(key in SHORTCUT_MODIFIERS for key in modifiers) or not (set(modifiers) & {'ctrl', 'alt', 'win'} or shift_only):
        raise ValueError('Invalid shortcut')
    if last not in SHORTCUT_LETTERS and (last not in SAFE_KEYS or last in SHORTCUT_MODIFIERS):
        raise ValueError('Invalid shortcut')
    return keys


def _unit(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def validate_v2_step(step: Any) -> None:
    if not isinstance(step, dict) or step.get('action') not in V2_ACTIONS:
        raise ValueError('Unsupported v2 action')
    action = step['action']
    opt_in = step.get('text_opt_in', False)
    if type(opt_in) is not bool:
        raise ValueError('text_opt_in must be a boolean')
    target = step.get('target', {})
    if not isinstance(target, dict) or set(target) - {'uia', 'ocr', 'template', 'vision_prompt',
                                                      'coordinates', 'coordinate_mode'}:
        raise ValueError('Invalid v2 target')
    if target.get('coordinate_mode', 'window') not in ('window', 'screen'):
        raise ValueError('coordinate_mode must be window or screen')
    point = target.get('coordinates')
    if point is not None and not (isinstance(point, dict) and _unit(point.get('x')) and _unit(point.get('y'))):
        raise ValueError('Coordinates must be normalized')
    value = step.get('value', step.get('text'))
    if action in ('text', 'paste'):
        if not opt_in:
            raise ValueError('Text steps require text_opt_in=true')
        if not isinstance(value, str) or not 0 < len(value) <= 10000:
            raise ValueError('Text must be a bounded non-empty string')
    if action == 'key':
        key = str(step.get('key', value) or '').lower()
        if key not in SAFE_KEYS and not (opt_in and len(key) == 1 and key.isprintable()):
            raise ValueError('Unsupported key (printable keys require text_opt_in)')
    if action == 'shortcut':
        shortcut_keys(step.get('keys', value))
    if action == 'extract' and not IDENTIFIER.match(str(step.get('extract_to', ''))):
        raise ValueError('extract needs a valid extract_to name')
    verify = step.get('verify')
    if verify is not None:
        if not isinstance(verify, dict) or verify.get('type') not in VERIFY_TYPES:
            raise ValueError('Invalid verify block')
        expected = verify.get('expected')
        if not isinstance(expected, str) or not 0 < len(expected) <= 90000:
            raise ValueError('verify.expected is required')
        timeout = verify.get('timeout_ms', 5000)
        if type(timeout) is not int or not 0 <= timeout <= 120000:
            raise ValueError('verify.timeout_ms must be 0..120000')


def runtime_step(step: dict[str, Any]) -> dict[str, Any]:
    '''Translate one (already variable-substituted) v2 step into the engine form.'''
    validate_v2_step(step)
    action = step['action']
    target = step.get('target', {})
    out = {key: step[key] for key in ('id', 'delay_ms', 'button', 'delta_x', 'delta_y', 'context',
                                      'verify', 'extract_to', 'timeout_ms', 'text_opt_in',
                                      'wait_timeout_seconds') if key in step}
    anchor: dict[str, Any] = {}
    uia = target.get('uia')
    if isinstance(uia, str):
        anchor['name'] = uia
    elif isinstance(uia, dict):
        anchor.update({key: uia[key] for key in ('name', 'role') if uia.get(key)})
    ocr = target.get('ocr')
    if ocr:
        anchor['text'] = ocr.get('text', '') if isinstance(ocr, dict) else str(ocr)
    if target.get('template'):
        anchor['template_png'] = target['template']
    if target.get('vision_prompt'):
        anchor['vision_prompt'] = str(target['vision_prompt'])[:500]
    if anchor:
        out['anchor'] = anchor
    point = target.get('coordinates')
    if point:
        out.update({'x': point['x'], 'y': point['y']})
    out['coordinate_mode'] = target.get('coordinate_mode', 'window')
    value = step.get('value', step.get('text'))
    if action == 'click':
        out['action'] = 'mouse_down'
    elif action in ('text', 'paste'):
        out.update({'action': 'paste_text', 'text': value})
    elif action == 'key':
        out.update({'action': 'key_press', 'key': str(step.get('key', value)).lower()})
    elif action == 'shortcut':
        out.update({'action': 'shortcut', 'keys': shortcut_keys(step.get('keys', value))})
    elif action == 'scroll':
        out['action'] = 'mouse_scroll'
    else:
        out['action'] = action
    return out


def convert_v1_to_v2(workflow: dict[str, Any]) -> dict[str, Any]:
    '''Deterministically convert a v1 document to v2 without modifying the input.'''
    if schema_version(workflow) == 2:
        return copy.deepcopy(workflow)
    steps: list[dict[str, Any]] = []
    held: list[str] = []
    used: set[str] = set()
    for index, old in enumerate(workflow.get('steps') or []):
        action = old.get('action')
        new: dict[str, Any] = {'id': f'step-{index + 1}'}
        for key in ('delay_ms', 'context', 'verify', 'wait_timeout_seconds'):
            if key in old:
                new[key] = copy.deepcopy(old[key])
        anchor = old.get('anchor') or {}
        target: dict[str, Any] = {}
        if anchor.get('name') or anchor.get('role'):
            target['uia'] = {key: anchor[key] for key in ('name', 'role') if anchor.get(key)}
        if anchor.get('text'):
            target['ocr'] = anchor['text']
        if anchor.get('template_png'):
            target['template'] = anchor['template_png']
        if 'x' in old and 'y' in old:
            target['coordinates'] = {'x': old['x'], 'y': old['y']}
            target['coordinate_mode'] = old.get('coordinate_mode', 'window')
        if target:
            new['target'] = target
        if held and action == 'mouse_down':
            raise ValueError('Cannot convert a click made while a modifier key is held')
        if action == 'mouse_down':
            new.update({'action': 'click', 'button': old.get('button', 'left')})
        elif action in ('paste_text', 'text'):
            # v1 text already present in a saved document was explicitly supplied.
            new.update({'action': 'paste', 'value': old.get('text', ''), 'text_opt_in': True})
        elif action == 'mouse_scroll':
            new.update({'action': 'scroll', 'delta_x': old.get('delta_x', 0), 'delta_y': old.get('delta_y', 0)})
        elif action == 'key_down':
            key = str(old.get('key', '')).lower()
            if key in SHORTCUT_MODIFIERS:
                held.append(key)
                used.discard(key)
                continue
            if not key:
                continue
            if held:
                new.update({'action': 'shortcut', 'keys': held + [key]})
                used.update(held)
            else:
                new.update({'action': 'key', 'key': key})
        elif action == 'key_up':
            key = str(old.get('key', '')).lower()
            if key in held:
                held.remove(key)
                if key in used:
                    continue
                new.update({'action': 'key', 'key': key})
            else:
                continue
        elif action == 'shortcut':
            new.update({'action': 'shortcut', 'keys': list(old.get('keys', []))})
        elif action == 'clear_input':
            used.update(held)
            new['action'] = action
        elif action == 'mouse_move':
            new['action'] = action
        elif action == 'checkpoint':
            new.update({'action': 'wait', 'timeout_ms': 0})
        else:
            raise ValueError(f'Cannot convert action: {action}')
        steps.append(new)
    result = {key: copy.deepcopy(value) for key, value in workflow.items() if key != 'steps'}
    result.update({'schema_version': 2, 'steps': steps, 'step_count': len(steps)})
    return result


def validate_host_workflow(workflow: Any) -> int:
    '''Validate a relayed workflow before the host stores or runs it.'''
    error = ValueError('Saved workflow payload failed host validation')
    if not isinstance(workflow, dict):
        raise error
    version = schema_version(workflow)
    steps = workflow.get('steps')
    space = workflow.get('coordinate_space', 'normalized_0_to_1' if version == 2 else None)
    if space != 'normalized_0_to_1' or not isinstance(steps, list) or not 1 <= len(steps) <= 10000:
        raise error
    if version == 2:
        for step in steps:
            validate_v2_step(step)
        return version
    allowed = V1_HOST_ACTIONS
    if 'browser-host' in (workflow.get('tags') or []):
        allowed = allowed | V1_BROWSER_HOST_ACTIONS
    if any(not isinstance(step, dict) or step.get('action') not in allowed for step in steps):
        raise error
    return version


def remote_workflow_path(root, workflow_id: int, run_id: Any):
    '''One file per run, so a second request never touches an active run.'''
    safe_run = re.sub(r'[^A-Za-z0-9_-]', '', str(run_id or ''))[:80] or 'run'
    return root / f'workflow_remote_{int(workflow_id)}_{safe_run}.json'


def cleanup_after_replay(workflow_path, result: dict) -> bool:
    '''Delete replay files only after success; otherwise keep them for resume.'''
    if not result or result.get('status') != 'completed':
        return False
    workflow_path.unlink(missing_ok=True)
    if result.get('checkpoint_path'):
        type(workflow_path)(result['checkpoint_path']).unlink(missing_ok=True)
    return True


def describe_result(result: dict) -> str:
    executed = int(result.get('executed', 0))
    if result.get('status') == 'failed':
        reason = (result.get('warnings') or ['unknown error'])[-1]
        return f'Workflow failed after {executed} steps. {reason}'[:240]
    if result.get('cancelled'):
        return f'Workflow replay stopped after {executed} steps.'
    return f'Workflow replayed: {executed} steps.'
