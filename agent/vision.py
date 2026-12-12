'''Local Ollama vision tier. Every failure degrades to None; screenshots never leave loopback.'''
from __future__ import annotations

import base64
import io
import json
import logging
import os
import urllib.request
from urllib.parse import urlsplit

log = logging.getLogger('remote-desk-agent.vision')
DEFAULT_URL = 'http://localhost:11434'
DEFAULT_MODEL = 'llama3.2-vision'


def settings() -> tuple[str, str, bool]:
    url = os.getenv('OLLAMA_URL', DEFAULT_URL).rstrip('/')
    model = os.getenv('OLLAMA_VISION_MODEL', DEFAULT_MODEL)
    enabled = os.getenv('RDP_VISION_ENABLED', '1') != '0'
    return url, model, enabled and urlsplit(url).hostname in {'localhost', '127.0.0.1', '::1'}


def _screenshot_png() -> str:
    import pyautogui
    image = pyautogui.screenshot().convert('RGB')
    image.thumbnail((1120, 1120))
    buffer = io.BytesIO()
    image.save(buffer, format='PNG')
    return base64.b64encode(buffer.getvalue()).decode('ascii')


def ask(prompt: str, *, opener=None, capture=None) -> dict | None:
    url, model, enabled = settings()
    if not enabled:
        return None
    try:
        body = json.dumps({'model': model, 'prompt': prompt, 'images': [(capture or _screenshot_png)()],
                           'stream': False, 'format': 'json', 'options': {'temperature': 0}}).encode('utf-8')
        request = urllib.request.Request(url + '/api/generate', data=body,
                                         headers={'Content-Type': 'application/json'})
        timeout = float(os.getenv('OLLAMA_TIMEOUT_SECONDS', '45'))
        with (opener or urllib.request.urlopen)(request, timeout=timeout) as response:
            answer = json.loads(json.loads(response.read(1_000_000))['response'])
        return answer if isinstance(answer, dict) else None
    except Exception as exc:
        log.info('Local vision unavailable: %s', exc)
        return None


def locate(description: str, screen_size: tuple[int, int], *, opener=None, capture=None):
    '''Return a screen point for the described element, or None.'''
    answer = ask('Find this element in the screenshot: ' + str(description)[:500] +
                 '. Reply only with JSON {found: boolean, x: number, y: number} where x and y are the '
                 'element centre as fractions of image width and height from 0 to 1.',
                 opener=opener, capture=capture)
    if not answer or answer.get('found') is not True:
        return None
    x, y = answer.get('x'), answer.get('y')
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1 for v in (x, y)):
        return None
    return round(x * (screen_size[0] - 1)), round(y * (screen_size[1] - 1))


def read_value(description: str, *, opener=None, capture=None) -> str | None:
    answer = ask('Read the text value of this element: ' + str(description)[:500] +
                 '. Reply only with JSON {found: boolean, value: string}.', opener=opener, capture=capture)
    if not answer or answer.get('found') is not True or not isinstance(answer.get('value'), str):
        return None
    return answer['value'][:10000]
