"""Zero-model correlation of confirmed deliveries with bounded native turn evidence."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import ntpath
import posixpath
import re

from evolvmem.transcript_formats import ANTIGRAVITY_FORMAT, CODEX_FORMAT, DSH_FORMAT
from .native_commands import agy_result, codex_args, codex_result

# Only literal, scoped verification invocations. Store their hashes, never arguments.
_RUNNER = re.compile(r'(?:python(?:3)? -m pytest|pytest|go test|cargo test|dotnet test|npm (?:run )?test) ')
_NONRUN = re.compile(r'(?:--(?:collect-only|co|help|version|list(?:Tests)?|no-run|dry-run)|-h)(?:\s|$)', re.I)
_TARGET = re.compile(r'(?:[/\\]|::|[\w-]+\.(?:py|csproj|rs|[jt]sx?)\b|--test\s+[\w-]+)')
_PASSED = re.compile(r'(?im)^(?:=*\s*)?[1-9]\d* passed(?:[, ]|$)|^ok\s+\S+\s+[\d.]+s|^test result: ok\.\s+[1-9]\d* passed')
_TERMINALS = {'task_complete':'closed','turn_complete':'closed','session_end':'closed',
              'turn_aborted':'interrupted','task_started':'start'}
_SHELL = {'exec_command','functions.exec_command','shell','shell_command','bash','Bash','terminal','run_command'}
_READONLY_CMDS = re.compile(r'^\s*(?:cat|head|tail|less|more|grep|rg|ls|ll|find|stat|wc|echo|printf|pwd|which|type)\b')
_SIG_EXCLUDED_RE = re.compile(r"不要|不能|禁止|避免|别(?:再)?(?:用|运行)|示例|反例|例如|假设|(?:do not|don't|never|avoid|example)\b", re.I)
_CLI_STARTERS = frozenset({'python', 'python3', 'pytest', 'docker', 'systemctl', 'psql', 'pg_dump', 'pg_restore',
                           'git', 'pip', 'uv', 'npm', 'npx', 'node', 'bash', 'sh', 'ssh', 'scp', 'curl', 'sqlite3',
                           'alembic', 'powershell', 'pwsh'})
_GENERIC_PATHS = frozenset({'test.py', 'main.py', 'index.js', 'index.ts', 'config.json', 'settings.json', 'package.json', 'readme.md'})
_GENERIC_ENVS = frozenset({'PYTHONPATH', 'CREATED_AT', 'UPDATED_AT', 'DELETED_AT', 'ERROR_CODE', 'EXIT_CODE'})
_GENERIC_IDENTS = frozenset({'owner_id', 'user_id', 'session_id', 'project_id', 'event_key', 'error_message',
                             'exit_code', 'file_path', 'created_at', 'updated_at', 'deleted_at', 'input_tokens', 'output_tokens'})
_GENERIC_FLAGS = frozenset({'--help', '--version', '--quiet', '--verbose', '--json', '--force', '--check',
                            '--output', '--input', '--format', '--limit', '--offset', '--host', '--port', '--user', '--config'})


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


def _extract_signatures_from_text(text: str) -> set[str]:
    sigs: set[str] = set()
    if not isinstance(text, str) or not text.strip():
        return sigs
    for raw_cmd in re.findall(r'\x60([^\x60\n]{3,220})\x60', text) + [line.strip() for line in text.splitlines() if line.strip()]:
        toks = [t for t in raw_cmd.lstrip('$ ').split() if t]
        if len(toks) >= 2 and toks[0].lower() in _CLI_STARTERS:
            t0 = toks[0].lower()
            t1 = toks[1].lower()
            if t1 == '-m' and len(toks) >= 3:
                sigs.add(f'sig:cmd:{t0} -m {toks[2].lower()}')
            elif re.fullmatch(r'[a-z0-9._-]+', t1):
                sigs.add(f'sig:cmd:{t0} {t1}')
    for m in re.finditer(r'(?<!:)\b([\w.-]+/[\w./-]{3,}|[\w.-]+\.(?:py|sql|json|toml|ya?ml|sh|ps1|[cm]?js|tsx?|conf|service))\b', text):
        cand = m.group(1).strip('./').lower()
        if len(cand) >= 6 and not cand.startswith(('http/', 'https/')) and cand not in _GENERIC_PATHS:
            sigs.add('sig:path:' + cand)
            base = posixpath.basename(cand)
            if len(base) >= 7 and base not in _GENERIC_PATHS:
                sigs.add('sig:path:' + base)
    for m in re.finditer(r'\b([A-Z][A-Z0-9_]{4,60})\b', text):
        env_name = m.group(1)
        if '_' in env_name and env_name not in _GENERIC_ENVS:
            sigs.add('sig:env:' + env_name)
    for m in re.finditer(r'\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b', text):
        ident = m.group(1)
        if len(ident) >= 8 and ident not in _GENERIC_IDENTS:
            sigs.add('sig:ident:' + ident)
    for m in re.finditer(r'(?<![\w-])(--[a-z][a-z0-9-]{3,40})(?![\w-])', text):
        flag = m.group(1).lower()
        if flag not in _GENERIC_FLAGS:
            sigs.add('sig:flag:' + flag)
    return sigs


def extract_experience_signatures(problem: str, solution: str, reusable_experience: str = '') -> list[str]:
    """Extract deterministic non-generic commands, paths, env vars, flags, and identifiers."""
    sigs: set[str] = set()
    for field in (problem or '', solution or '', reusable_experience or ''):
        suppress_block = False
        kept_lines: list[str] = []
        for line in str(field).splitlines():
            if _SIG_EXCLUDED_RE.search(line):
                suppress_block = True
                continue
            if not line.strip():
                suppress_block = False
            if not suppress_block:
                kept_lines.append(line)
        sigs.update(_extract_signatures_from_text('\n'.join(kept_lines)))
    return sorted(sigs)[:24]


@dataclass(frozen=True)
class Exposure:
    token: str
    note: str
    at: datetime
    keys: tuple[str, ...]
    signatures: tuple[str, ...] = ()
    channel: str = ""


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
    raw_text: str = ''
    read_only: bool = False


def _parts(message):
    return '\n'.join(p['text'] for p in message.get('content', []) if isinstance(p, dict)
                     and isinstance(p.get('text'), str) and p.get('type') in ('input_text','text'))


def _flatten_raw_args(args, depth: int = 0) -> str:
    if depth > 2 or args is None:
        return ''
    if isinstance(args, str):
        return args[:2000]
    if isinstance(args, dict):
        parts = []
        for k, v in args.items():
            if isinstance(v, (str, dict, list)):
                sub = _flatten_raw_args(v, depth + 1)
                if sub:
                    parts.append(sub)
        return ' '.join(parts)[:2000]
    if isinstance(args, list):
        return ' '.join(_flatten_raw_args(x, depth + 1) for x in args[:8])[:2000]
    return ''


def _call(line, at, name, cid, args):
    if not isinstance(cid, str) or not cid:
        return
    parsed = args
    if isinstance(parsed, str):
        try:
            parsed = json.loads(parsed)
        except ValueError:
            if name in _SHELL:
                return
            parsed = {'raw': args}
    if name in _SHELL:
        if not isinstance(parsed, dict):
            return
        cmd = parsed.get('cmd') or parsed.get('command')
        if not isinstance(cmd, str) or not cmd.strip():
            return
        return Event(line, at, 'call', key=command_key(cmd), cid=cid,
                     cwd=str(parsed.get('workdir') or parsed.get('cwd') or ''),
                     raw_text=cmd[:2000], read_only=bool(_READONLY_CMDS.match(cmd)))
    raw = _flatten_raw_args(parsed)
    if raw:
        cwd = str(parsed.get('workdir') or parsed.get('cwd') or '') if isinstance(parsed, dict) else ''
        return Event(line, at, 'tool_call', cid=cid, cwd=cwd,
                     raw_text=f'{name or ""} {raw}'[:2000], read_only=True)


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
    if kind == 'custom_tool_call' and (args:=codex_args(data)):
        return _call(line,at,'exec_command',data.get('call_id'),args)
    if kind == 'custom_tool_call_output' and (result:=codex_result(data.get('output'))):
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
    calls, all_calls, results = {}, {}, {}
    for event in events:
        if event.kind in ('call', 'tool_call'):
            all_calls[event.cid] = event
            if event.kind == 'call' and event.key and event.key in exp.keys:
                calls[event.cid] = event
        elif event.kind == 'result' and event.cid in all_calls:
            results[event.cid] = event
    matched = []
    prior = {}
    for cid, result in results.items():
        if cid not in calls:
            continue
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
        if exp.signatures:
            t2_matched: list[tuple[Event, Event | None]] = []
            for event in events:
                if event.kind not in ('call', 'tool_call') or event.at < exp.at or not event.raw_text:
                    continue
                call_sigs = _extract_signatures_from_text(event.raw_text)
                overlap = [s for s in exp.signatures if s in call_sigs]
                if any(sum(s in e.signatures and e.at <= event.at for e in siblings) == 1 for s in overlap):
                    paired = results.get(event.cid)
                    if paired is not None and (paired.line <= event.line or paired.at < event.at):
                        paired = None
                    t2_matched.append((event, paired))
            if t2_matched:
                action_pairs = [(c, r) for c, r in t2_matched if c.kind == 'call' and not c.read_only and r is not None]
                if action_pairs:
                    last_c, last_r = action_pairs[-1]
                    if last_r.rc != 0:
                        return _decision('used', 'failure', 'rule_signature_matched_failed', (last_c, last_r, close))
                    return _decision('used', 'success', 'rule_signature_matched_succeeded', (last_c, last_r, close))
                first_c, _ = t2_matched[-1]
                return _decision('used', 'unknown', 'rule_signature_referenced', (first_c, close))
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


def _make_antigravity_parser():
    from evolvmem.antigravity_transcript import HEADER_TYPE, clean_user_request
    pending = None

    def parse(row, line):
        nonlocal pending
        previous, pending = pending, None
        rtype = row.get('type')
        if rtype == HEADER_TYPE:
            return None
        ts = str(row.get('created_at') or '')
        if not ts:
            return None
        at = datetime.fromisoformat(ts.replace('Z', '+00:00'))
        if at.tzinfo is None:
            return None
        if rtype == 'USER_INPUT' and row.get('source') == 'USER_EXPLICIT':
            txt = clean_user_request(row.get('content'))
            if txt:
                return [Event(line, at, 'start'), Event(line, at, 'user', text=txt[:1500])]
            return Event(line, at, 'start')
        if rtype == 'PLANNER_RESPONSE':
            tool_calls = row.get('tool_calls')
            if isinstance(tool_calls, list) and tool_calls:
                emitted = []
                for idx, tc in enumerate(tool_calls):
                    if not isinstance(tc, dict):
                        continue
                    tname = str(tc.get('name') or '')
                    raw_args = tc.get('args')
                    if isinstance(raw_args, dict):
                        norm_args = {}
                        for k, v in raw_args.items():
                            if isinstance(v, str) and len(v) >= 2 and v[0] == '"' and v[-1] == '"':
                                try:
                                    dec = json.loads(v)
                                    norm_args[k] = dec if isinstance(dec, str) else v
                                    continue
                                except ValueError:
                                    pass
                            norm_args[k] = v
                        if 'CommandLine' in norm_args and 'command' not in norm_args:
                            norm_args['command'] = norm_args['CommandLine']
                        if 'Cwd' in norm_args and 'cwd' not in norm_args:
                            norm_args['cwd'] = norm_args['Cwd']
                        if 'Path' in norm_args and 'path' not in norm_args:
                            norm_args['path'] = norm_args['Path']
                    else:
                        norm_args = raw_args
                    cid = f'agy-{line}-{idx}'
                    ev = _call(line, at, tname, cid, norm_args)
                    if ev is not None:
                        if len(tool_calls) == 1 and ev.kind == 'call':
                            pending = (row, line, cid)
                        emitted.append(ev)
                return emitted if emitted else None
            if row.get('status') == 'DONE':
                return Event(line, at, 'closed')
            return None
        if rtype == 'GENERIC' and previous and previous[1] + 1 == line:
            result = agy_result(previous[0], row)
            if result and not row.get('error'):
                _, rc, out = result
                return Event(line, at, 'result', cid=previous[2], rc=rc,
                             passed=bool(_PASSED.search(out[-3000:])))
        if rtype == 'ERROR_MESSAGE':
            return Event(line, at, 'interrupted')
        return None

    return parse


# Both supported clients emit the same receipt syntax. Only the newest
# header also reminds the model to follow the current authorization.
_L1_HEADER = re.compile(
    r'\[EvolvMem L1 线索｜(?:以本次要求和授权为准，)?相关时调 experience_get\(ids, session_id\) '
    r'获取完整做法，采纳或跳过后调 experience_feedback_report 回报\]'
)
_L1_ITEM = re.compile(r'^- \[([^\s\]|]+) \| deliv:([0-9a-f-]{36})\](?: |$)')


def _codex_receipts(row, line, wanted, markers):
    """Keep one line pointer per confirmed delivery. Never trust quoted user or tool text."""
    data = row.get('payload')
    if (row.get('type') != 'response_item' or not isinstance(data, dict)
            or data.get('type') != 'message' or data.get('role') != 'developer'):
        return
    at = datetime.fromisoformat(str(row.get('timestamp') or '').replace('Z', '+00:00'))
    if at.tzinfo is None:
        return
    in_list = False
    for text in _parts(data).splitlines():
        item = _L1_ITEM.match(text) if in_list else None
        if item is None:
            in_list = bool(_L1_HEADER.fullmatch(text))
            continue
        note, token = item.groups()
        if token not in wanted:
            continue
        # Repeated or conflicting receipt lines are ambiguous, even across turns.
        if token in markers or note != wanted[token]:
            markers[token] = None
        else:
            markers[token] = Event(line, at, 'receipt')


def _early_prompt(exp, slot, marker, boundaries, events) -> str | None:
    """A hook may finish before Codex writes task_started. The receipt must be in that exact turn."""
    if marker is None or slot >= len(boundaries):
        return None
    index, start = boundaries[slot]
    if start.kind != 'start' or (slot and boundaries[slot-1][1].kind == 'start'):
        return None
    # This narrow guard alone never permits assignment to a different turn.
    if not (exp.at < start.at <= marker.at <= exp.at + timedelta(seconds=5)):
        return None
    if marker.line <= start.line:
        return None
    if slot+1 < len(boundaries) and boundaries[slot+1][1].at < marker.at:
        return None
    prompts = set()
    for pos in range(index+1, len(events)):
        event = events[pos]
        if event.line >= marker.line:
            break
        if event.kind != 'user' or not start.at <= event.at <= marker.at:
            return None
        prompts.add(event.text.strip())
    return prompts.pop() if len(prompts) == 1 else None


def attribute(rows, fmt, exposures):
    """Attribute within a closed native turn, plus its first genuine follow-up."""
    parser = {CODEX_FORMAT:_codex, DSH_FORMAT:_dsh, ANTIGRAVITY_FORMAT:_make_antigravity_parser()}[fmt]
    exposures = list(exposures)
    wanted = {x.token: x.note for x in exposures if x.channel == 'prompt-submit'} if fmt == CODEX_FORMAT else {}
    markers = {}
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
        elif fmt == ANTIGRAVITY_FORMAT and row.get('type')=='antigravity_session':
            cwd=row.get('cwd') or cwd
        try:
            if wanted:
                _codex_receipts(row, line, wanted, markers)
            event=parser(row,line)
        except (ValueError,TypeError,OverflowError,OSError,AttributeError):
            continue
        batch = event if isinstance(event, list) else ([event] if event else [])
        for item in batch:
            if item.cwd:
                paths=ntpath if ntpath.splitdrive(item.cwd)[0] else posixpath
                if not cwd or paths.normcase(paths.normpath(item.cwd)) != paths.normcase(paths.normpath(cwd)):
                    continue
            events.append(item)
    boundaries=[(i,e) for i,e in enumerate(events) if e.kind in ('start','closed','interrupted')]
    stamps=[e.at for _,e in boundaries]
    if stamps != sorted(stamps):
        return {e.token:_decision(reason='ambiguous_event_clock') for e in exposures}
    groups={}
    anchored = {}
    for exp in exposures:
        slot = bisect_right(stamps, exp.at)
        marker = markers.get(exp.token)
        if prompt := _early_prompt(exp, slot, marker, boundaries, events):
            anchored[exp.token] = marker, prompt
            exp = replace(exp, at=marker.at)
            slot += 1
        groups.setdefault(slot, []).append(exp)
    outcomes={}
    for slot, siblings in groups.items():
        stop, end = boundaries[slot] if slot<len(boundaries) else (len(events),None)
        begin = boundaries[slot-1][0]+1 if slot else 0
        following=None
        for e in events[stop+1:]:
            if e.kind=='user':
                following=e
                break
            if e.kind in ('closed','interrupted','call','tool_call','result'):
                break
        for exp in siblings:
            if end is None or end.kind != 'closed':
                outcomes[exp.token]=_decision(reason='turn_interrupted' if end and end.kind=='interrupted' else 'awaiting_turn_end')
            else:
                marker, prompt = anchored.get(exp.token, (None, None))
                turn = events[begin:stop]
                if marker:
                    # Codex may emit the original request twice, once on either side of the hint.
                    turn = [e for e in turn if e.line > marker.line and not (
                        e.kind == 'user' and e.text.strip() == prompt
                        and e.at <= marker.at + timedelta(seconds=5))]
                result = _closed(exp, siblings, turn, end, following)
                if marker:
                    result['prompt_receipt'] = dict(start_line=boundaries[slot-1][1].line,
                                                    line=marker.line, close_line=end.line)
                outcomes[exp.token] = result
    return outcomes
