"""S3 업로드 이벤트로 실행되어 Claude API로 사진을 분류하고, 결과를 찍 API로 보낸다.

트리거: S3 ObjectCreated, 접미사 `display.jpg` (1600px 이하 JPEG라 Claude 이미지 한도 안에 든다).
외부 패키지 없이 Lambda Python 런타임의 boto3와 표준 라이브러리만 쓴다.

환경 변수
  CLAUDE_API_KEY       강사에게 받은 Claude API 키 (필수)
  RESULT_URL           예: http://<EC2 공인 IP>/api/internal/analysis-results (예비값)
                       EC2 API가 켜질 때 S3 <prefix>system/server.json 에 현재 주소를 남기므로,
                       그 파일이 있으면 그 주소를 쓰고 없을 때만 이 값을 쓴다.
  INTERNAL_API_TOKEN   EC2 .env 의 INTERNAL_API_TOKEN 과 같은 값 (필수)
  CLAUDE_MODEL         기본 claude-haiku-5-5
  (CLAUDE_TEMPERATURE는 쓰지 않는다. Claude 5.x 모델은 temperature를 400으로 거절한다)
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import boto3

log = logging.getLogger()
log.setLevel(logging.INFO)

CLAUDE_URL = 'https://api.anthropic.com/v1/messages'
PROMPT = (
    '이 여행 사진을 분류해 주세요. 다른 말 없이 JSON 객체 하나만 답하세요.\n'
    '{"scene": "장면을 나타내는 한국어 단어 하나 (예: 바다, 산, 음식, 카페, 야경, 노을, 도시, 실내)",'
    ' "tags": ["사진 속 대상을 나타내는 한국어 단어, 최대 5개"],'
    ' "people_count": 사진에 보이는 사람 수 (정수),'
    ' "people": [{"box": [left, top, width, height], "description": "위치와 옷차림 등 짧은 한국어 설명", "eyes_open": true}]}\n'
    'people에는 얼굴이 보이는 사람을 왼쪽부터 최대 20명 넣으세요. box는 그 사람의 얼굴(머리)을 감싸는 상자이고,'
    ' 사진 너비·높이에 대한 0~1 비율입니다. 얼굴이 보이는 사람이 없으면 빈 배열로 두세요.\n'
    'eyes_open은 두 눈을 뜨고 있으면 true, 감았거나 깜빡이는 중이면 false, 선글라스·옆모습 등으로 알 수 없으면 null입니다.\n'
    '사람이 누구인지, 이름이나 신원은 추측하지 마세요.'
)
MAX_PEOPLE = 20
# Structured outputs: the API guarantees the answer is valid JSON in this shape
# (Claude sometimes left a stray quote or comma in free-form JSON -> JSONDecodeError).
RESULT_SCHEMA = {
    'type': 'object',
    'properties': {
        'scene': {'type': 'string'},
        'tags': {'type': 'array', 'items': {'type': 'string'}},
        'people_count': {'type': 'integer'},
        'people': {'type': 'array', 'items': {
            'type': 'object',
            'properties': {
                'box': {'type': 'array', 'items': {'type': 'number'}},
                'description': {'type': 'string'},
                # null when Claude can't tell (sunglasses, side view); closed eyes rank a photo lower in Best Pick.
                'eyes_open': {'anyOf': [{'type': 'boolean'}, {'type': 'null'}]},
            },
            'required': ['box', 'description', 'eyes_open'],
            'additionalProperties': False,
        }},
    },
    'required': ['scene', 'tags', 'people_count', 'people'],
    'additionalProperties': False,
}
DISPLAY_KEY = re.compile(r'(?:.+/)?albums/[^/]+/photos/[^/]+/display\.jpg')

s3 = boto3.client('s3')


class ClaudeError(Exception):
    """Claude API error with its status and reason, e.g. 'HTTP 400 invalid_request_error: ...'."""
    def __init__(self, status: int, raw: bytes):
        try:
            error = json.loads(raw).get('error') or {}
            detail = f"{error.get('type', 'error')}: {error.get('message', '')}"
        except (ValueError, AttributeError):
            detail = raw[:200].decode('utf-8', 'replace')
        super().__init__(f'HTTP {status} {detail}'[:300])


def claude_classify(image: bytes) -> dict:
    body = {
        'model': os.environ.get('CLAUDE_MODEL', 'claude-haiku-5-5'),
        'max_tokens': 4000,
        'output_config': {'format': {'type': 'json_schema', 'schema': RESULT_SCHEMA}},
        'messages': [{'role': 'user', 'content': [
            {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg',
                                         'data': base64.b64encode(image).decode()}},
            {'type': 'text', 'text': PROMPT},
        ]}],
    }
    # No temperature: Claude 5.x models reject it with a 400 (CLAUDE_TEMPERATURE is ignored).
    request = urllib.request.Request(CLAUDE_URL, data=json.dumps(body).encode(), method='POST', headers={
        'content-type': 'application/json',
        'x-api-key': os.environ['CLAUDE_API_KEY'],
        'anthropic-version': '2023-06-01',
    })
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        raise ClaudeError(exc.code, exc.read()) from None
    if data.get('stop_reason') == 'max_tokens':
        raise ValueError('Claude 응답이 너무 길어 중간에 끊겼어요.')
    if data.get('stop_reason') == 'refusal':
        raise ValueError('Claude가 이 사진의 분석을 거절했어요.')
    text = ''.join(block.get('text', '') for block in data.get('content', []) if block.get('type') == 'text')
    return parse_result(text) | {'model': data.get('model') or body['model']}


def parse_result(text: str) -> dict:
    match = re.search(r'\{.*\}', text, re.S)
    if not match:
        raise ValueError('Claude 응답에서 JSON을 찾지 못했어요.')
    raw = json.loads(match.group(0))
    scene = str(raw.get('scene') or '').strip()[:40] or None
    tags = [str(tag).strip()[:30] for tag in raw.get('tags') or [] if str(tag).strip()][:5]
    faces = parse_people(raw.get('people'))
    try:
        people = max(0, min(500, int(raw.get('people_count') or 0)))
    except (TypeError, ValueError):
        people = 0
    return {'scene': scene, 'tags': tags, 'people_count': max(people, len(faces)), 'people': faces}


def parse_people(raw) -> list[dict]:
    """Keep only well-formed boxes, clamped to the image. Claude's boxes are approximate."""
    faces = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        box = item.get('box')
        try:
            left, top, width, height = (float(value) for value in box)
        except (TypeError, ValueError):
            continue
        left, top = min(max(left, 0.0), 1.0), min(max(top, 0.0), 1.0)
        width, height = min(width, 1.0 - left), min(height, 1.0 - top)
        if width <= 0.005 or height <= 0.005:
            continue
        description = str(item.get('description') or '').strip()[:80]
        eyes_open = item.get('eyes_open')
        faces.append({'box': {'left': round(left, 4), 'top': round(top, 4),
                              'width': round(width, 4), 'height': round(height, 4)},
                      'description': description,
                      'eyes_open': eyes_open if isinstance(eyes_open, bool) else None})
        if len(faces) == MAX_PEOPLE:
            break
    return faces


def result_url(bucket: str, key: str) -> str:
    """Current EC2 address from S3 (written by the API at startup), else the RESULT_URL setting."""
    prefix = key[:key.index('albums/')] if 'albums/' in key else ''
    try:
        info = json.loads(s3.get_object(Bucket=bucket, Key=f'{prefix}system/server.json')['Body'].read())
        url = str(info.get('result_url') or '')
        if re.fullmatch(r'https?://[\w.\-]+(?::\d+)?/api/internal/analysis-results', url):
            return url
    except Exception as exc:  # missing file or old server: use the configured address
        log.info('No server.json (%s), using RESULT_URL', type(exc).__name__)
    return os.environ['RESULT_URL']


def post_result(payload: dict, attempts: int = 5, url: str | None = None):
    """사진 DB 커밋보다 S3 이벤트가 먼저 올 수 있어 404는 잠시 뒤 다시 보낸다."""
    request_body = json.dumps(payload).encode()
    for attempt in range(attempts):
        request = urllib.request.Request(url or os.environ['RESULT_URL'], data=request_body, method='POST', headers={
            'content-type': 'application/json', 'X-Internal-Token': os.environ['INTERNAL_API_TOKEN']})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 422) or attempt == attempts - 1:
                raise
            log.info('Result API %s, retry %s', exc.code, attempt + 1)
        except urllib.error.URLError:
            if attempt == attempts - 1:
                raise
        time.sleep(2 ** attempt)


def handle_record(record: dict):
    bucket = record['s3']['bucket']['name']
    key = urllib.parse.unquote_plus(record['s3']['object']['key'])
    if not DISPLAY_KEY.fullmatch(key):
        log.info('Skip %s', key)
        return
    started = time.monotonic()
    payload = {'key': key}
    try:
        image = s3.get_object(Bucket=bucket, Key=key)['Body'].read()
        payload |= claude_classify(image)
    except Exception as exc:  # 분석 실패도 결과로 보내 화면에 '실패'로 남긴다.
        log.exception('Analysis failed for %s', key)
        reason = str(exc) if isinstance(exc, ClaudeError) else type(exc).__name__
        if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError):
            reason = str(exc)
        payload['error'] = f'CLAUDE_ANALYSIS_FAILED: {reason}'[:500]
    payload['elapsed_ms'] = round((time.monotonic() - started) * 1000)
    result = post_result(payload, url=result_url(bucket, key))
    log.info('Saved %s -> %s', key, result)


def lambda_handler(event, context):
    for record in event.get('Records', []):
        handle_record(record)
    return {'ok': True}
