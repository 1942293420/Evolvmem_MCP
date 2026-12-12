"""Record native failure evidence when an authorized backfill already reads a session."""
from datetime import datetime
import re

from evolvmem.experience_v2.personal_habits import _is_inherited, _UNKNOWN_PROJECTS
from evolvmem.pitfall_hook import error_signature, event_key
from evolvmem.experience_v2.native_commands import agy_result, codex_args, codex_result


_NATIVE_ID = re.compile(r'[A-Za-z0-9_.:-]{1,128}\Z')


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return '\n'.join(part['text'] for part in value if isinstance(part, dict)
                         and part.get('type') == 'text' and isinstance(part.get('text'), str))
    return ''


def _stamp(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return dt if dt.utcoffset() is not None else None


def _codex(rows):
    outputs, wrapped, receipts = {}, set(), {}
    for row in rows:
        payload = row.get('payload')
        if (row.get('type') == 'response_item' and isinstance(payload,dict)
                and isinstance(payload.get('call_id'),str)):
            cid=payload['call_id']
            if codex_args(payload):
                wrapped.add(cid)
            if payload.get('type')=='custom_tool_call_output' and cid in wrapped:
                result=codex_result(payload.get('output'))
                if result:
                    receipts[cid]=(row.get('timestamp'),result)
                wrapped.discard(cid)
        if (row.get('type') == 'response_item' and isinstance(payload, dict)
                and payload.get('type') in ('function_call_output', 'custom_tool_call_output')
                and isinstance(payload.get('call_id'), str)):
            outputs[payload['call_id']] = _text(payload.get('output'))
    for row in rows:
        payload = row.get('payload')
        if row.get('type') != 'event_msg' or not isinstance(payload, dict):
            continue
        item = payload.get('item')
        if payload.get('type') == 'exec_command_end':
            call_id, code = payload.get('call_id'), payload.get('exit_code')
            output = payload.get('aggregated_output') or payload.get('stderr') or payload.get('stdout')
        elif payload.get('type') == 'item_completed' and isinstance(item, dict) and item.get('type') == 'CommandExecution':
            call_id, code = item.get('id'), item.get('exit_code')
            output = item.get('aggregated_output') or item.get('output')
        elif (payload.get('type') == 'item_completed' and isinstance(item, dict)
              and item.get('type') == 'McpToolCall' and item.get('status') == 'failed'):
            result = item.get('result')
            if isinstance(result, dict) and result.get('isError') is True:
                yield item.get('id'), row.get('timestamp'), _text(result.get('content'))
            continue
        else:
            continue
        # The executor's native terminal record takes priority over a wrapper.
        if isinstance(call_id, str):
            receipts.pop(call_id,None)
        if type(code) is int and code != 0 and isinstance(call_id, str):
            yield call_id, row.get('timestamp'), _text(output) or outputs.get(call_id, '')


    for cid,(stamp,result) in receipts.items():
        if result['exit_code'] != 0:
            yield cid, stamp, result['output']


def _antigravity(rows):
    for pos, row in enumerate(rows):
        if pos and (result:=agy_result(rows[pos-1],row)):
            key,rc,output=result
            if rc!=0:
                yield key,row.get('created_at'),output


def _claude(rows):
    for row in rows:
        message = row.get('message')
        if (row.get('type') != 'user' or not isinstance(message, dict) or message.get('role') != 'user'
                or not isinstance(message.get('content'), list)):
            continue
        for part in message['content']:
            if isinstance(part, dict) and part.get('type') == 'tool_result' and part.get('is_error') is True:
                yield part.get('tool_use_id'), row.get('timestamp'), _text(part.get('content'))


def native_session_rows(session):
    """Return one non-inherited native conversation from this archive snapshot."""
    adapter = session.summary.adapter
    if adapter not in ('codex', 'claude', 'antigravity'):
        return None
    rows = [r.raw_event for r in session.records if isinstance(r.raw_event, dict)]
    if any(row.get('type') == 'session_meta' and not isinstance(row.get('payload'), dict) for row in rows):
        return None
    if _is_inherited(session):
        return None
    if adapter == 'codex':
        ids = {row['payload']['id'] for row in rows if row.get('type') == 'session_meta'
               and isinstance(row['payload'].get('id'), str)}
    elif adapter=='antigravity':
        if (not rows or rows[0].get('type')!='antigravity_session' or rows[0].get('version')!=1
                or not isinstance(rows[0].get('id'),str)
                or sum(r.get('type')=='antigravity_session' for r in rows)!=1):
            return None
        ids = {rows[0]['id']}
    else:
        ids = {row['sessionId'] for row in rows if isinstance(row.get('sessionId'), str)}
    if len(ids) != 1:
        return None
    sid = ids.pop()
    if not _NATIVE_ID.fullmatch(sid) or (session.summary.logical_session_id and session.summary.logical_session_id != sid):
        return None
    return sid, rows


def native_failures(adapter, rows):
    return {'codex':_codex, 'claude':_claude, 'antigravity':_antigravity}[adapter](rows)


def observations(session):
    source = native_session_rows(session)
    if source is None:
        return None
    sid, rows = source
    adapter = session.summary.adapter
    events, missing = {}, set()
    for call, raw_stamp, output in native_failures(adapter, rows):
        if not isinstance(call, str) or not _NATIVE_ID.fullmatch(call):
            continue
        signature = error_signature(output)
        if not signature:
            continue
        key = event_key(adapter, call)
        at = _stamp(raw_stamp)
        if at is None:
            missing.add(key)
        elif key not in events or at < events[key][1]:
            events[key] = signature, at
    return sid, events, len(missing.difference(events))


def scan_session(conn, owner, session):
    summary = session.summary
    if (not owner or summary.library != 'personal' or not summary.source_ref or
            (summary.history_owner_id is not None and summary.history_owner_id != owner)):
        return
    project = (summary.project or '').strip()
    observation = observations(session) if project.lower() not in _UNKNOWN_PROJECTS else None
    status, missing = 'unavailable', 0
    if observation is not None:
        sid, events, missing = observation
        status = 'partial' if missing else 'checked'
        if events:
            with conn.cursor() as cur:
                cur.executemany("""
                    INSERT INTO experience_pitfall_events(owner_id, project, session_id, event_key, signature, source_track, observed_at)
                    VALUES (%s, %s, %s, %s, %s, 'backfill', %s) ON CONFLICT(owner_id, session_id, event_key) DO NOTHING""",
                    [(owner, project, sid, key, signature, at) for key, (signature, at) in events.items()])
    conn.execute("""INSERT INTO experience_pitfall_backfill_scans(owner_id,source_ref,status,missing_time)
                  VALUES (%s,%s,%s,%s) ON CONFLICT(owner_id,source_ref) DO UPDATE SET status=excluded.status,
                  missing_time=excluded.missing_time,checked_at=clock_timestamp()""", (owner, summary.source_ref, status, missing))
