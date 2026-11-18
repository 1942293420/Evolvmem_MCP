"""Zero-model correlation of confirmed deliveries with bounded native turn evidence."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import ntpath
import posixpath
import re

from evolvmem.transcript_formats import CODEX_FORMAT, DSH_FORMAT

# Only literal, scoped verification invocations. Store their hashes, never arguments.
_RUNNER = re.compile(r'(?:python(?:3)? -m pytest|pytest|go test|cargo test|dotnet test|npm (?:run )?test) ')
_NONRUN = re.compile(r'(?:--(?:collect-only|co|help|version|list(?:Tests)?|no-run|dry-run)|-h)(?:\s|$)', re.I)
_TARGET = re.compile(r'(?:[/\\]|::|[\w-]+\.(?:py|csproj|rs|[jt]sx?)\b|--test\s+[\w-]+)')
_PASSED = re.compile(r'(?im)^(?:=*\s*)?[1-9]\d* passed(?:[, ]|$)|^ok\s+\S+\s+[\d.]+s|^test result: ok\.\s+[1-9]\d* passed')
_TERMINALS = {'task_complete':'closed','turn_complete':'closed','session_end':'closed',
              'turn_aborted':'interrupted','task_started':'start'}
_SHELL = {'exec_command','functions.exec_command','shell','shell_command','bash','Bash','terminal'}


def command_key(command):
    if not isinstance(command, str):
        return ''
    cmd = command.strip()
    if len(cmd) > 400 or _NONRUN.search(cmd) or re.search(r'[\r\n;&|<>$\x60]',cmd):
        return ''
    digest = hashlib.sha256(cmd.encode()).hexdigest()
    if _RUNNER.match(cmd) and _TARGET.search(cmd):
        return digest
    # Scoped diagnostic commands can establish recovery only when a matching
    # earlier attempt failed. A first zero exit has no known business outcome.
    probe = re.fullmatch(
        r'(?:python(?:3)? (?:[\w./\\-]+[/\\])?(?:check|verify|validate|health)[\w.-]*\.py(?: .+)?'
        r'|pg_isready .*(?:-d |-h |--dbname=|--host=)\S+.*'
        r'|git -C \S+ diff --check(?: .+)?'
        r'|docker compose -f \S+ config(?: --quiet|-q)?)', cmd)
    return 'probe:'+digest if probe else ''


def command_keys(solution):
    # Bind the exact delivered solution, including plain lines and inline code.
    excluded = re.compile(r"不要|不能|禁止|避免|别(?:再)?(?:用|运行)|示例|反例|例如|假设|(?:do not|don't|never|avoid|example)\b", re.I)
    keys = set()
    suppress_block = False
    for line in solution.splitlines():
        if excluded.search(line):
            suppress_block = True
            continue
        if not line.strip():
            suppress_block = False
        if not suppress_block:
            candidates = [line,*re.findall(r'\x60([^\x60\n]+)\x60', line)]
            keys.update(key for cmd in candidates if (key := command_key(cmd)))
    return sorted(keys)


@dataclass(frozen=True)
class Exposure:
    token: str
    note: str
    at: datetime
    keys: tuple[str, ...]


@dataclass(frozen=True)
class Event:
    line: int
    at: datetime
    kind: str
    key: str = ''
    cid: str = ''
    rc: int | None = None
    passed: bool = False
    text: str = ''
    cwd: str = ''


def _parts(message):
    return '\n'.join(p['text'] for p in message.get('content', []) if isinstance(p, dict)
                     and isinstance(p.get('text'), str) and p.get('type') in ('input_text','text'))


def _call(line, at, name, cid, args):
    if name not in _SHELL or not isinstance(cid, str) or not cid:
        return
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return
    if isinstance(args, dict) and (key := command_key(args.get('cmd') or args.get('command'))):
        return Event(line, at, 'call', key=key, cid=cid, cwd=str(args.get('workdir') or args.get('cwd') or ''))


def _codex(row, line):
    data = row.get('payload')
    if not isinstance(data, dict):
        return
    kind = data.get('type')
    if row.get('type') not in ('response_item','event_msg'):
        return
    at = datetime.fromisoformat(str(row.get('timestamp') or '').replace('Z','+00:00'))
    if at.tzinfo is None:
        return
    if row['type'] == 'event_msg':
        if kind in _TERMINALS:
            return Event(line, at, _TERMINALS[kind])
        if kind == 'user_message':
            return Event(line, at, 'user', text=str(data.get('message') or '')[:1500])
        if kind == 'exec_command_end' and type(data.get('exit_code')) is int:
            return Event(line, at, 'result', cid=str(data.get('call_id','')), rc=data['exit_code'],
                         passed=bool(_PASSED.search(str(data.get('aggregated_output') or '')[-2000:])))
        return
    if kind == 'message' and data.get('role') == 'user':
        msg = _parts(data)
        if msg and not msg.lstrip().startswith(('<','# AGENTS.md instructions')):
            return Event(line, at, 'user', text=msg[:1500])
    if kind == 'custom_tool_call' and data.get('name') in ('exec','functions.exec'):
        # Recognize one literal call only; arbitrary orchestration has no reliable
        # binding between a particular nested command and a returned object.
        single = re.fullmatch(r'\s*text\(\s*await\s+tools\.exec_command\(\s*(\{[^\n]*\})\s*\)\s*\)\s*;?\s*', str(data.get('input') or ''))
        if single:
            args = re.sub(r'([{,]\s*)(cmd|workdir|yield_time_ms|max_output_tokens|sandbox_permissions|justification)\s*:',r'\1"\2":',single[1])
            return _call(line,at,'exec_command',data.get('call_id'),args)
    if kind == 'custom_tool_call_output' and isinstance(data.get('output'),str):
        wrapper=re.fullmatch(r'Script completed\r?\nWall time [\d.]+ seconds\r?\nOutput:\r?\n(.*)',data['output'],re.S)
        if wrapper:
            result=json.loads(wrapper[1])
            if isinstance(result,dict) and isinstance(result.get('chunk_id'),str) and type(result.get('exit_code')) is int and isinstance(result.get('output'),str):
                return Event(line,at,'result',cid=data.get('call_id',''),rc=result['exit_code'],
                             passed=bool(_PASSED.search(result['output'][-3000:])))
    if kind == 'function_call':
        return _call(line, at, data.get('name'), data.get('call_id'), data.get('arguments'))
    if kind == 'function_call_output' and (cid := data.get('call_id')):
        out = data.get('output')
        # The executor envelope precedes stdout. Never scan stdout for an exit code.
        if isinstance(out, str):
            hdr = re.match(r'\A(?:Exit code: |Process exited with code )(-?\d+)\r?\n', out)
            if hdr:
                return Event(line, at, 'result', cid=cid, rc=int(hdr[1]), passed=bool(_PASSED.search(out[-3000:])))


def _dsh(row, line):
    if row.get('type') == 'session':
        return
    data = row.get('data')
    if not isinstance(data, dict) or type(row.get('time')) is not int:
        return
    at = datetime.fromtimestamp(row['time']/1000, timezone.utc)
    kind = row.get('type')
    if kind == 'turn/start':
        return Event(line, at, 'start')
    if kind == 'turn/end':
        completed = (data.get('reason') or {}).get('kind') == 'completed'
        return Event(line, at, 'closed' if completed else 'interrupted')
    if kind == 'user/message' and data.get('role') == 'user' and (data.get('source') or {}).get('kind') == 'user':
        return Event(line, at, 'user', text=_parts(data)[:1500])
    if kind == 'tool/call':
        return _call(line, at, data.get('name'), data.get('callId'), data.get('arguments',data.get('input')))
    if kind == 'tool/result':
        msg = data.get('message') or {}
        cid = msg.get('toolCallId') or msg.get('callId')
        if msg.get('role') == 'tool' and cid and type(msg.get('exitCode')) is int:
            return Event(line, at, 'result', cid=cid, rc=msg['exitCode'],
                         passed=bool(_PASSED.search(_parts(msg)[-3000:])))


def _feedback(event, exp, siblings):
    text = event.text.strip().rstrip('。！.!').strip()
    if len(text) > 220:
        return
    # Whole-message patterns prevent a quote, question, or example becoming feedback.
    refs = [re.escape(exp.token)]
    if sum(e.note == exp.note for e in siblings) == 1:
        refs.append(re.escape(exp.note))
    ref = r'(?:经验\s*)?(?:'+'|'.join(refs)+r')'
    if len(siblings) == 1:
        ref = '(?:'+ref+'|这条经验|这个方法)'
    if len(siblings) == 1 and (m := re.fullmatch(r'(?:不对[，, ]*)?(?:请)?(?:不要|别)(?:再)?(?:用|执行|运行)\s*\x60([^\x60]+)\x60',text)):
        if command_key(m[1]) in exp.keys:
            return 'correction'
    if re.fullmatch(r'(?:我)?(?:没采用|没有采用|没用|未使用)\s*'+ref+r'(?:[，, ]*换了别的方法)?',text):
        return 'not_used'
    m = re.fullmatch(r'(?:不对[，, ]*)?(?:我)?(?:按|照|用了|使用了|采用了)?\s*'+ref+
                     r'\s*[，, ]*(?:(?:做了|试了)[，, ]*)?(解决了问题|问题解决了|还是同样的报错|修好了|验证通过|确实有效|用了还是失败|还是失败|仍然报错|没有解决问题|不适用|没有采用|没采用|未采用|已采用|用了)', text)
    if m:
        value=m[1]
        if value == '不适用':
            return 'inapplicable'
        if value in ('没有采用','没采用','未采用'):
            return 'not_used'
        if value in ('用了还是失败','还是失败','仍然报错','没有解决问题','还是同样的报错'):
            return 'failure'
        return 'used' if value in ('已采用','用了') else 'success'


def _pointer(e):
    return {'line':e.line, 'kind':e.kind, **({'exit_code':e.rc} if e.rc is not None else {})}


def _decision(adoption='unknown', outcome='unknown', reason='insufficient_evidence', evidence=()):
    return dict(adoption=adoption, outcome=outcome, reason=reason,
                evidence=[_pointer(e) for e in evidence], llm_calls=0)


def _closed(exp, siblings, events, close, following):
    calls, results = {}, {}
    for event in events:
        if event.kind == 'call' and event.key in exp.keys:
            calls[event.cid] = event
        elif event.kind == 'result' and event.cid in calls:
            results[event.cid] = event
    matched = []
    prior = {}
    for cid, result in results.items():
        call = calls[cid]
        if result.line <= call.line or result.at < call.at:
            continue
        if result.at < exp.at:
            prior[call.key] = result
        elif call.at >= exp.at and sum(call.key in e.keys and e.at <= call.at for e in siblings) == 1:
            matched.append((call,result))
    after = [e for e in events if e.kind == 'user' and e.at >= exp.at]
    if following:
        after.append(following)
    feedback = [(e,s) for e in after if (s := _feedback(e,exp,siblings))]
    if feedback:
        event, signal = feedback[-1]
        if signal == 'inapplicable':
            return _decision('used' if matched else 'unknown',reason='user_reported_inapplicable',evidence=(event,close))
        if signal == 'not_used':
            return _decision('not_used',reason='user_declined',evidence=(event,close))
        if signal in ('success','failure'):
            return _decision('used',signal,'user_reported_'+signal,(event,close))
        if signal == 'correction' and matched:
            return _decision('used','failure','user_corrected_method',(*matched[-1],close,event))
        if signal == 'used' and not matched:
            return _decision('used',reason='user_reported_use',evidence=(event,close))
    if not matched:
        return _decision(evidence=(close,))
    latest = {call.key: (call,result) for call,result in matched}
    verdicts = {('failure' if r.rc != 0 else 'success' if r.passed else 'unknown') for _,r in latest.values()}
    if len(verdicts) > 1:
        pointers = [event for pair in latest.values() for event in pair]
        return _decision('used',reason='mixed_verification_results',evidence=(*pointers,close))
    call,result = matched[-1]
    pointers = (call,result,close)
    if result.rc != 0:
        return _decision('used','failure','verification_failed',pointers)
    previous = prior.get(call.key)
    for earlier, checked in matched[:-1]:
        if earlier.key == call.key:
            previous = checked
    if call.key.startswith('probe:'):
        if previous and previous.rc != 0:
            return _decision('used','success','command_recovered',(previous,*pointers))
        return _decision('used',reason='command_exit_zero_without_baseline',evidence=pointers)
    if previous and previous.rc != 0 and result.passed:
        return _decision('used','success','failed_then_passed',(previous,*pointers))
    if result.passed:
        return _decision('used','success','targeted_test_passed',pointers)
    return _decision('used',reason='exit_zero_without_test_result',evidence=pointers)


def attribute(rows, fmt, exposures):
    """Attribute within a closed native turn, plus its first genuine follow-up."""
    parser = {CODEX_FORMAT:_codex, DSH_FORMAT:_dsh}[fmt]
    events = []
    cwd = None
    for line,row in enumerate(rows,1):
        if not isinstance(row,dict):
            continue
        payload=row.get('payload') or {}
        if row.get('type') in ('session_meta','turn_context') and isinstance(payload,dict):
            cwd=payload.get('cwd') or cwd
        elif fmt == DSH_FORMAT and row.get('type')=='session':
            cwd=row.get('cwd')
        try:
            event=parser(row,line)
        except (ValueError,TypeError,OverflowError,OSError,AttributeError):
            continue
        if event and event.cwd:
            paths=ntpath if ntpath.splitdrive(event.cwd)[0] else posixpath
            if not cwd or paths.normcase(paths.normpath(event.cwd)) != paths.normcase(paths.normpath(cwd)):
                continue
        if event:
            events.append(event)
    boundaries=[(i,e) for i,e in enumerate(events) if e.kind in ('start','closed','interrupted')]
    stamps=[e.at for _,e in boundaries]
    if stamps != sorted(stamps):
        return {e.token:_decision(reason='ambiguous_event_clock') for e in exposures}
    groups={}
    for exp in exposures:
        groups.setdefault(bisect_right(stamps,exp.at),[]).append(exp)
    outcomes={}
    for slot, siblings in groups.items():
        stop, end = boundaries[slot] if slot<len(boundaries) else (len(events),None)
        begin = boundaries[slot-1][0]+1 if slot else 0
        following=None
        for e in events[stop+1:]:
            if e.kind=='user':
                following=e
                break
            if e.kind in ('closed','interrupted','call','result'):
                break
        for exp in siblings:
            if end is None or end.kind != 'closed':
                outcomes[exp.token]=_decision(reason='turn_interrupted' if end and end.kind=='interrupted' else 'awaiting_turn_end')
            else:
                outcomes[exp.token]=_closed(exp,siblings,events[begin:stop],end,following)
    return outcomes
