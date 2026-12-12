"""HTTP route dispatcher for /v2 static assets and /api/console-v2/* endpoints."""
from __future__ import annotations

from functools import lru_cache
import gzip
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qs, unquote

from evolvmem.web_v2.api_handbook import handbook_request
from evolvmem.web_v2.api_workflows import workflows_request
from evolvmem.web_v2.api_stars import get_stars
from evolvmem.web_v2.api_history_images import handle_history_image
from evolvmem.web_v2.api_history_raw import serve_history_raw
from evolvmem.web_v2.api_client_fleet import (
    get_client_fleet,
    get_recall_tuning,
    post_client_fleet_channel,
    post_client_fleet_device,
    post_client_fleet_policy,
    post_recall_tuning,
)
from evolvmem.web_v2.api_recall_analytics import get_recall_analytics, get_recall_chain
from evolvmem.web_v2.api_pitfall_events import binding_request
from evolvmem.web_v2.api_team_access import build_windows_client_zip
from evolvmem.web_v2.api_device_enroll import (
    build_setup_exe,
    decide_enroll_request,
    lookup_enroll_request,
)

from evolvmem.web_v2.api_effects import get_effects, post_gate_control
from evolvmem.web_v2.api_experiences import (
    ai_review_delivery,
    get_experience_trace,
    list_delivery_records,
    handle_model_rollback,
    list_experiences,
    submit_delivery_feedback,
    write_experience,
)
from evolvmem.web_v2.api_interceptions_and_inbox import (
    get_evidence_context,
    get_review_inbox,
    get_review_guidance,
    get_review_sources,
    list_interceptions,
    post_review_decide,
    rescue_interception,
    trace_interception,
)
from evolvmem.web_v2.api_pipeline_history_and_control import (
    get_control,
    get_evolution_and_skills,
    get_overview,
    get_pipeline,
    handle_history,
    post_control_action,
)
from evolvmem.web_v2.common import V2ApiError, parse_bool_flag, resolve_actor_and_library

_V2_ROOT = (Path(__file__).resolve().parent.parent / 'web_static' / 'v2').resolve()
_EXP_TRACE_RE = re.compile(r'^/experiences/([^/]+)/trace$')
_INT_TRACE_RE = re.compile(r'^/interceptions/([^/]+)/trace$')

_MIME_TYPES = {
    '.html': 'text/html; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.svg': 'image/svg+xml; charset=utf-8',
    '.ico': 'image/x-icon',
    '.png': 'image/png',
    '.webp': 'image/webp',
    '.woff2': 'font/woff2',
}


@lru_cache(maxsize=64)
def _gzip_static(raw: bytes) -> bytes:
    """Only immutable, account-independent JS and CSS reach this cache."""
    return gzip.compress(raw, compresslevel=4, mtime=0)


def _accepts_gzip(header: str) -> bool:
    match = re.search(
        r'(?:^|,)\s*gzip\s*(?:;\s*q\s*=\s*(0(?:\.\d{0,3})?|1(?:\.0{0,3})?))?\s*(?=,|$)',
        header, re.IGNORECASE,
    )
    return bool(match and (match[1] is None or float(match[1]) > 0))


def _send_bytes(handler: Any, status: int, content_type: str, data: bytes, *,
                filename: str = '', static_text: bool = False) -> None:
    handler.send_response(status)
    handler.send_header('Content-Type', content_type)
    if static_text:
        handler.send_header('Vary', 'Accept-Encoding')
        if _accepts_gzip(handler.headers.get('Accept-Encoding', '')):
            data = _gzip_static(data)
            handler.send_header('Content-Encoding', 'gzip')
    handler.send_header('Content-Length', str(len(data)))
    handler.send_header('Cache-Control', 'private, max-age=604800' if content_type == 'font/woff2' else 'no-store')
    handler.send_header('X-Content-Type-Options', 'nosniff')
    if filename:
        handler.send_header('Content-Disposition', f'attachment; filename="{filename}"')
    if content_type.startswith('image/'):
        handler.send_header('Cross-Origin-Resource-Policy', 'same-origin')
    handler.end_headers()
    handler.wfile.write(data)


def _serve_v2_static(handler: Any, req_path: str) -> bool:
    rel = 'index.html' if req_path in ('/v2', '/v2/', '/v2/index.html') else unquote(req_path[len('/v2/'):])
    if not rel or '..' in Path(rel).parts or rel.startswith('/'):
        handler._send_json({'ok': False, 'error': 'forbidden_path'}, 403)
        return True
    target = (_V2_ROOT / rel).resolve()
    if not target.is_relative_to(_V2_ROOT) or not target.is_file() or target.suffix not in _MIME_TYPES:
        handler._send_json({'ok': False, 'error': 'not_found'}, 404)
        return True
    raw = target.read_bytes()
    if rel == 'index.html' and b'<base ' not in raw:
        raw = raw.replace(b'<head>', b'<head><base href="/v2/">', 1)
    _send_bytes(handler, 200, _MIME_TYPES[target.suffix], raw,
                static_text=target.suffix in {'.js', '.css'} and len(raw) > 1024)
    return True


def serve_v2_index(handler: Any) -> bool:
    """Serve Web Console v2 entry page with <base href="/v2/"> for root routes."""
    return _serve_v2_static(handler, '/v2/index.html')


def _dispatch_api(console: Any, policy: Any, method: str, rel: str, params: dict[str, Any], session: Any) -> tuple[int, dict[str, Any]]:
    if method == 'GET' and rel == '/me':
        st, _, res = console.dispatch('GET', '/me', {'inspect': '1'} if params.get('inspect') == '1' else {}, session)
        if isinstance(res, dict) and st == 200:
            res = {**res, 'policy': {**(res.get('policy') or {}), **policy.as_dict()}}
        return st, res if isinstance(res, dict) else {'ok': False, 'error': 'unexpected_response'}

    if method == 'GET' and rel == '/overview/stars':
        return 200, get_stars(console, session, params)
    if method == 'GET' and rel == '/overview':
        return 200, get_overview(console, policy, session, params)
    if method == 'GET' and rel == '/recall-analytics':
        return 200, get_recall_analytics(console, session, params)
    if method == 'GET' and rel == '/recall-analytics/chain':
        return 200, get_recall_chain(console, session, params)
    if method == 'GET' and rel == '/experience-deliveries':
        return 200, list_delivery_records(console, session, params)
    if method == 'POST' and rel == '/experience-deliveries/feedback':
        return 200, submit_delivery_feedback(console, session, params)
    if method == 'POST' and rel == '/experience-deliveries/ai-review':
        return 200, ai_review_delivery(console, session, params)
    if method == 'GET' and rel == '/experiences':
        return 200, list_experiences(console, session, params)

    m_exp = _EXP_TRACE_RE.fullmatch(rel)
    if method == 'GET' and m_exp:
        return 200, get_experience_trace(console, session, m_exp.group(1), params)
    if method == 'POST' and rel == '/experiences/write':
        out = write_experience(console, session, params)
        return int(out.pop('http_status', 200)), out
    if method == 'POST' and rel == '/experiences/rollback':
        return 200, handle_model_rollback(console, session, params)

    if method == 'GET' and rel == '/interceptions':
        return 200, list_interceptions(console, session, params)
    m_int = _INT_TRACE_RE.fullmatch(rel)
    if method == 'GET' and m_int:
        return 200, trace_interception(console, session, m_int.group(1), params)
    if method == 'POST' and rel == '/interceptions/rescue':
        return 200, rescue_interception(console, session, params)

    if method == 'GET' and rel == '/review-inbox/sources':
        return 200, get_review_sources(console, session, params)
    if method == 'GET' and rel == '/review-inbox/guidance':
        return 200, get_review_guidance(console, session, params)
    if method == 'GET' and rel == '/review-inbox':
        return 200, get_review_inbox(console, policy, session, params)
    if method == 'POST' and rel == '/review-inbox/decide':
        return 200, post_review_decide(console, policy, session, params, batch=False)
    if method == 'POST' and rel == '/review-inbox/batch':
        return 200, post_review_decide(console, policy, session, params, batch=True)

    if method == 'GET' and rel == '/evidence-context':
        return 200, get_evidence_context(console, session, params)
    if method == 'GET' and rel == '/pipeline':
        return 200, get_pipeline(console, policy, session, params)
    if rel == '/history' and method == 'GET':
        out = handle_history(console, session, 'GET', params)
        return int(out.pop('http_status', 200)), out
    if rel == '/history/manage' and method == 'POST':
        out = handle_history(console, session, 'POST', params)
        return int(out.pop('http_status', 200)), out
    if method == 'GET' and rel == '/evolution-and-skills':
        return 200, get_evolution_and_skills(console, session, params)
    if method == 'GET' and rel == '/evolution/metrics':
        return 200, get_effects(console, session, params)
    if method == 'POST' and rel == '/evolution/gate-control':
        return 200, post_gate_control(console, session, params)
    if rel == '/pitfall-binding' and method in ('GET', 'POST'):
        return 200, binding_request(console, session, params, update=method == 'POST')
    if method == 'GET' and rel == '/workflows':
        return 200, workflows_request(console, session, params)
    if method == 'POST' and rel == '/workflows/share':
        return 200, workflows_request(console, session, params, change=True)
    if method == 'GET' and rel == '/handbook/preview':
        return 200, handbook_request(console, session, params)
    if method == 'POST' and rel == '/handbook/publish':
        return 200, handbook_request(console, session, params, publish=True)
    if method == 'GET' and rel == '/control':
        return 200, get_control(console, policy, session, params)
    if method == 'POST' and rel == '/control/action':
        out = post_control_action(console, session, params)
        return int(out.pop('http_status', 200)), out
    if method == 'GET' and rel == '/client-fleet':
        return 200, get_client_fleet(console, session)
    if method == 'GET' and rel == '/recall-tuning':
        return 200, get_recall_tuning(console, session, params)
    if method == 'POST' and rel == '/recall-tuning':
        return 200, post_recall_tuning(console, session, params)
    if method == 'POST' and rel == '/client-fleet/policy':
        return 200, post_client_fleet_policy(console, session, params)
    if method == 'POST' and rel == '/client-fleet/device':
        return 200, post_client_fleet_device(console, session, params)
    if method == 'POST' and rel == '/client-fleet/channel':
        return 200, post_client_fleet_channel(console, session, params)
    raise V2ApiError('not_found', 404)


def handle_web_v2_request(
    handler: Any,
    *,
    parsed: Any,
    policy: Any,
    auth: Any,
    auth_lock: Any,
    ensure_control_plane_ready: Any,
) -> bool:
    """Handle /v2* static pages and /api/console-v2/* JSON routes; return False if unrelated."""
    path = parsed.path
    is_static = (path == '/v2' or path.startswith('/v2/'))
    is_api = (path == '/api/console-v2' or path.startswith('/api/console-v2/'))
    if not (is_static or is_api):
        return False

    if is_static:
        if handler.command != 'GET':
            handler._send_json({'ok': False, 'error': 'method_not_allowed'}, 405)
            return True
        with auth_lock:
            if auth.handle_get(handler, parsed):
                return True
        if not policy.console_enabled:
            handler._send_json({'ok': False, 'error': 'knowledge_console_disabled'}, 410)
            return True
        return _serve_v2_static(handler, path)

    if not policy.console_enabled:
        handler._send_json({'ok': False, 'error': 'knowledge_console_disabled'}, 410)
        return True
    session = auth.session(handler) if auth.enabled else None
    if not auth.enabled or not session:
        handler._send_json({'ok': False, 'error': 'login_required'}, 401)
        return True
    if handler.command not in ('GET', 'POST'):
        handler._send_json({'ok': False, 'error': 'method_not_allowed'}, 405)
        return True

    raw_qs = parse_qs(parsed.query)
    if any(len(v) != 1 for v in raw_qs.values()):
        handler._send_json({'ok': False, 'error': 'duplicate_query_parameter'}, 400)
        return True
    params: dict[str, Any] = {k: v[0] for k, v in raw_qs.items()}
    query_inspect = parse_bool_flag(params.get('inspect'))

    if handler.command == 'POST':
        if not auth._valid_csrf(handler, session):
            handler._send_json({'ok': False, 'error': 'invalid_csrf'}, 403)
            return True
        body, failed = handler._read_body()
        if failed:
            return True
        if not isinstance(body, dict):
            handler._send_json({'ok': False, 'error': 'invalid_request'}, 400)
            return True
        params = dict(body)

    if query_inspect or parse_bool_flag(params.get('inspect')):
        params['inspect'] = '1'

    rel = unquote(path[len('/api/console-v2'):] or '/').rstrip('/') or '/'
    try:
        if rel == '/history/raw' and handler.command == 'GET':
            serve_history_raw(handler, ensure_control_plane_ready(), session, params)
            return True
        if rel == '/history/image' and handler.command == 'GET':
            mime, image = handle_history_image(ensure_control_plane_ready(), session, params)
            _send_bytes(handler, 200, mime, image)
            return True
        if rel == '/control/windows-client.zip' and handler.command == 'GET':
            actor, _oid, _is_own, _lib, _me = resolve_actor_and_library(ensure_control_plane_ready(), session, None)
            if not actor.get('is_admin'):
                raise V2ApiError('admin_required', 403)
            blob = build_windows_client_zip()
            _send_bytes(handler, 200, 'application/zip', blob, filename='evolvmem-windows-client.zip')
            return True
        if rel == '/enroll' and handler.command == 'GET':
            approver_ip = handler.client_address[0] if getattr(handler, 'client_address', None) else ''
            payload = lookup_enroll_request(ensure_control_plane_ready(), session, params.get('code', ''), approver_ip)
            handler._send_json(payload, 200)
            return True
        if rel == '/enroll/decide' and handler.command == 'POST':
            payload = decide_enroll_request(
                ensure_control_plane_ready(), session, params.get('code', ''), params.get('decision', ''),
            )
            handler._send_json(payload, 200)
            return True
        if rel == '/client/setup.exe' and handler.command == 'GET':
            resolve_actor_and_library(ensure_control_plane_ready(), session, None)
            exe = build_setup_exe()
            _send_bytes(handler, 200, 'application/vnd.microsoft.portable-executable', exe, filename='EvolvMem-Setup.exe')
            return True
        status, payload = _dispatch_api(ensure_control_plane_ready(), policy, handler.command, rel, params, session)
        handler._send_json(payload, status)
    except V2ApiError as exc:
        err: dict[str, Any] = {'ok': False, 'error': exc.code}
        if exc.detail:
            err['detail'] = exc.detail
        handler._send_json(err, exc.status)
    return True
