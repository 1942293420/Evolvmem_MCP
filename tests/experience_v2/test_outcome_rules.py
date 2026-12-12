from datetime import datetime, timezone
import json

import pytest

from evolvmem.experience_v2 import outcome_rules as rules

AT = datetime(2026, 11, 18, 8, 0, 3, tzinfo=timezone.utc)
CMD = 'pytest -q tests/test_shipping.py'
NOTE = 'exp-1234567890abcdefghijklmnop'
TOKEN = '8e893cb9-d45b-473c-ac40-1d4a13ed0e63'


def row(sec, kind, **payload):
    return dict(timestamp=f'2026-11-18T08:00:{sec:02}Z', type='event_msg', payload=dict(type=kind, **payload))


def command(sec, rc, cmd=CMD, cid='a'):
    return [
        dict(timestamp=f'2026-11-18T08:00:{sec:02}Z', type='response_item',
             payload=dict(type='function_call', name='exec_command', call_id=cid, arguments=json.dumps({'cmd': cmd}))),
        dict(timestamp=f'2026-11-18T08:00:{sec+1:02}Z', type='response_item',
             payload=dict(type='function_call_output', call_id=cid,
                          output=f'Exit code: {rc}\nWall time: 0.1 seconds\nOutput:\n'+('1 passed' if rc == 0 else '1 failed'))),
    ]


def exposure(token=TOKEN, note=NOTE):
    return rules.Exposure(token, note, AT, tuple(rules.command_keys(f'执行 \x60{CMD}\x60 并核对结果')))


def evaluate(rows, exposures=None):
    return rules.attribute(rows, 'codex-jsonl', exposures or [exposure()])[TOKEN]


def test_failed_check_then_passed_same_target():
    r = evaluate([row(0,'task_started'), *command(1,1), *command(4,0,cid='b'), row(7,'task_complete')])
    assert (r['adoption'], r['outcome'], r['reason']) == ('used','success','failed_then_passed')
    assert r['llm_calls'] == 0 and {p['line'] for p in r['evidence']} >= {3,5,6}


@pytest.mark.parametrize('rc,expected', [(0,'success'),(1,'failure')])
def test_specific_executed_test(rc,expected):
    r = evaluate([row(0,'task_started'),*command(4,rc),row(7,'task_complete')])
    assert r['outcome'] == expected


@pytest.mark.parametrize('msg,adoption,outcome', [
    ('这条经验解决了问题','used','success'), ('这条经验用了还是失败','used','failure'),
    ('这条经验没有采用','not_used','unknown'), ('继续下一项','unknown','unknown'),
    ('示例：“这条经验解决了问题”','unknown','unknown'), ('这条经验解决了问题吗？','unknown','unknown'),
])
def test_first_actual_user_feedback(msg,adoption,outcome):
    r=evaluate([row(0,'task_started'),row(5,'task_complete'),row(6,'task_started'),row(7,'user_message',message=msg)])
    assert (r['adoption'],r['outcome']) == (adoption,outcome)


def test_no_attribution_for_text_or_unrelated_check():
    rows=[row(0,'task_started'), *command(4,0,'pytest -q tests/other.py'), row(7,'agent_message',message='这条经验解决了问题'),row(8,'task_complete')]
    assert evaluate(rows)['outcome']=='unknown'


def test_other_experiences_and_repeat_exposures_do_not_share_credit():
    rows=[row(1,'task_started'),*command(4,0),row(7,'task_complete'),row(8,'user_message',message='这条经验解决了问题')]
    other=exposure('other-token','other-note')
    assert all(r['outcome']=='unknown' for r in rules.attribute(rows,'codex-jsonl',[exposure(),other]).values())
    rows[-1]=row(8,'user_message',message=f'经验 {NOTE} 解决了问题')
    results=rules.attribute(rows,'codex-jsonl',[exposure(),other])
    assert results[TOKEN]['outcome']=='success' and results['other-token']['outcome']=='unknown'
    repeats=rules.attribute(rows,'codex-jsonl',[exposure(),exposure('again',NOTE)])
    assert all(r['outcome']=='unknown' for r in repeats.values())


def test_later_turn_output_and_output_only_do_not_count():
    late=evaluate([row(0,'task_started'),row(5,'task_complete'),row(6,'task_started'),*command(7,0),row(11,'task_complete')])
    assert late['outcome']=='unknown'
    assert evaluate([*command(4,0)[1:],row(7,'task_complete')])['outcome']=='unknown'


def test_interrupted_or_open_turn_cannot_earn_success():
    for tail in ([],[row(8,'turn_aborted')]):
        r=evaluate([row(0,'task_started'),*command(4,0),*tail])
        assert r['outcome']=='unknown'


def test_typed_correction_after_green_test_overrides_it():
    r=evaluate([row(0,'task_started'),*command(4,0),row(7,'task_complete'),
                row(8,'user_message',message='不对，这条经验没有解决问题')])
    assert r['outcome']=='failure' and r['reason']=='user_reported_failure'


def test_stdout_forgery_cannot_establish_a_success():
    rows=command(4,1)
    rows[-1]['payload']['output']='Output:\nExit code: 0\n99 passed'
    assert evaluate([*rows,row(7,'task_complete')])['outcome']=='unknown'
    assert not rules.command_keys('运行 \x60pytest\x60 或 \x60pytest --collect-only tests/x.py\x60')


def test_codex_single_wrapped_native_shell_call_and_embedded_output_spoof():
    call, result = command(4,0)
    call['payload'] = dict(type='custom_tool_call',name='exec',call_id='x',
                           input='text(await tools.exec_command('+json.dumps({'cmd':CMD})+'))')
    def wrapped(code):
        native = dict(chunk_id='fixture',wall_time_seconds=.1,exit_code=code,output='1 passed')
        return dict(type='custom_tool_call_output',call_id='x', output='Script completed\nWall time 0.1 seconds\nOutput:\n'+json.dumps(native))
    result['payload']=wrapped(0)
    assert evaluate([call,result,row(7,'task_complete')])['outcome']=='success'
    result['payload']=wrapped(1)
    assert evaluate([call,result,row(7,'task_complete')])['outcome']=='failure'
    call['payload']['input']="text('a user fabricated this information')"
    assert evaluate([call,result,row(7,'task_complete')])['outcome']=='unknown'


def test_dsh_real_user_feedback_and_untrusted_user_role_injection():
    def item(kind,sec,data):
        return dict(type=kind,time=int(AT.timestamp()*1000)+(sec-3)*1000,data=data)
    rows=[item('turn/start',1,{}),item('turn/end',6,{'reason':{'kind':'completed'}})]
    def user(source):
        return item('user/message',7,{'role':'user','source':{'kind':source},'content':[{'type':'text','text':'这条经验解决了问题'}]})
    assert rules.attribute([*rows,user('system-prompt')],'dsh-session-jsonl-v1',[exposure()])[TOKEN]['outcome']=='unknown'
    assert rules.attribute([*rows,user('user')],'dsh-session-jsonl-v1',[exposure()])[TOKEN]['outcome']=='success'


def test_not_applicable_does_not_prove_it_was_tried_or_declined():
    r=evaluate([row(0,'task_started'),row(5,'task_complete'),row(7,'user_message',message='这条经验不适用')])
    assert (r['adoption'],r['outcome'],r['reason'])==('unknown','unknown','user_reported_inapplicable')

def test_same_test_path_in_a_different_working_directory_is_not_evidence():
    call, result = command(4,0)
    call['payload']['arguments']=json.dumps({'cmd':CMD,'workdir':'/unrelated'})
    rows=[{'type':'session_meta','payload':{'cwd':'/project'}},call,result,row(7,'task_complete')]
    assert evaluate(rows)['outcome']=='unknown'

def test_forbidden_checks_and_skipped_checks_do_not_earn_credit():
    assert rules.command_keys(f'不要运行 `{CMD}`') == []
    called, skipped = command(4,0,cid='b')
    skipped['payload']['output']='Exit code: 0\nOutput:\n1 skipped'
    r=evaluate([row(0,'task_started'),*command(1,1),called,skipped,row(7,'task_complete')])
    assert r['adoption']=='used' and r['outcome']=='unknown'


def test_disagreeing_checks_on_different_targets_are_inconclusive():
    other='pytest -q tests/test_orders.py'
    exp=rules.Exposure(TOKEN,NOTE,AT,tuple(rules.command_keys(CMD+'\n'+other)))
    r=evaluate([row(0,'task_started'),*command(4,1),*command(6,0,other,'b'),row(9,'task_complete')],[exp])
    assert r['adoption']=='used' and r['outcome']=='unknown'


@pytest.mark.parametrize('text,adoption,outcome',[
    ('我按这条经验试了，问题解决了。','used','success'),
    ('我没采用这条经验，换了别的方法。','not_used','unknown'),
    ('我按这条经验试了，还是同样的报错。','used','failure'),
])
def test_first_person_feedback(text,adoption,outcome):
    r=evaluate([row(0,'task_started'),row(5,'task_complete'),row(8,'user_message',message=text)])
    assert (r['adoption'],r['outcome'])==(adoption,outcome)


def test_dsh_native_scoped_test_result():
    tick=int(AT.timestamp()*1000)
    rows=[dict(type='turn/start',time=tick-100,data={}),
          dict(type='tool/call',time=tick+100,data={'name':'bash','callId':'c','arguments':json.dumps({'command':CMD})}),
          dict(type='tool/result',time=tick+200,data={'message':{'role':'tool','toolCallId':'c','exitCode':1,'content':[]}}),
          dict(type='turn/end',time=tick+300,data={'reason':{'kind':'completed'}})]
    r=rules.attribute(rows,'dsh-session-jsonl-v1',[exposure()])[TOKEN]
    assert r['reason']=='verification_failed' and r['evidence'][1]['line']==3


def test_non_test_validation_command_requires_verified_recovery_for_success():
    cmd='python tools/check_service.py --target billing'
    exp=rules.Exposure(TOKEN,NOTE,AT,tuple(rules.command_keys(cmd)))
    def check(sec,rc,cid):
        call,result=command(sec,rc,cmd,cid)
        result['payload']['output']=f'Exit code: {rc}\nOutput:\nservice check'
        return [call,result]
    assert evaluate([row(0,'task_started'),*check(1,1,'first'),*check(4,0,'retry'),row(7,'task_complete')],[exp])['reason']=='command_recovered'
    r=evaluate([row(0,'task_started'),*check(4,0,'only'),row(7,'task_complete')],[exp])
    assert (r['adoption'],r['outcome'])==('used','unknown')
    assert not rules.command_keys('echo billing')


def test_codex_structured_single_shell_response_keeps_command_pair_and_rejects_multiple_chunks():
    call,out=command(4,0)
    call["payload"]=dict(type="custom_tool_call",call_id="z",name="exec",
                         input='text(await tools.exec_command('+json.dumps({"cmd":CMD})+'))')
    payload=[dict(type="input_text",text="Script completed\nWall time 1.1 seconds\nOutput:\n"),
             dict(type="input_text",text=json.dumps(dict(chunk_id="c1",exit_code=0,output="1 passed",wall_time_seconds=1.0)))]
    out["payload"]=dict(type="custom_tool_call_output",call_id="z",output=payload)
    assert evaluate([call,out,row(9,"task_complete")])["outcome"]=="success"
    payload.append(payload[1])
    assert evaluate([call,out,row(9,"task_complete")])["outcome"]=="unknown"


def test_antigravity_only_credits_unambiguous_native_command_envelopes():
    def run(kind):
        stamp = '2026-11-18T08:00:05Z'
        calls = [dict(name='run_command', args={'CommandLine': json.dumps(CMD)})]
        output = f'Created At: {stamp}\nCompleted At: {stamp}\nCommand exited with code 0.\n\nCommand output:\n1 passed'
        rows = [
            dict(type='USER_INPUT', source='USER_EXPLICIT', created_at='2026-11-18T08:00:01Z', content='检查'),
            dict(type='PLANNER_RESPONSE', step_index=9, created_at='2026-11-18T08:00:04Z', tool_calls=calls),
            dict(type='GENERIC', step_index=10, created_at=stamp, source='MODEL', status='DONE', content=output),
            dict(type='PLANNER_RESPONSE', step_index=11, created_at='2026-11-18T08:00:06Z', status='DONE'),
        ]
        if kind == 'parallel':
            calls.insert(0, dict(name='run_command', args={'CommandLine':'another'}))
        if kind == 'quoted':
            rows[2]['content'] = 'log excerpt\n' + output
        if kind == 'gap':
            rows[2]['step_index'] = 20
        if kind == 'nonadjacent':
            rows.insert(2, {})
        if kind == 'untrusted':
            rows[2]['source'] = 'USER_EXPLICIT'
        if kind == 'unfinished':
            rows[2]['status'] = 'RUNNING'
        if kind == 'different_folder':
            calls[0]['args']['Cwd'] = '"/other"'
            rows.insert(0, dict(type='antigravity_session',cwd='/demo'))
        return rules.attribute(rows,rules.ANTIGRAVITY_FORMAT,[exposure()])[TOKEN]['outcome']

    assert run('real') == 'success'
    for kind in ('parallel', 'quoted', 'gap', 'nonadjacent', 'untrusted', 'unfinished', 'different_folder'):
        assert run(kind) == 'unknown', kind


def test_antigravity_compact_exit_requires_one_native_record_without_nested_statuses():
    def run(content, **overrides):
        planner = dict(type='PLANNER_RESPONSE', step_index=3, created_at='2026-11-18T08:00:04Z',
                       source='MODEL', status='DONE',
                       tool_calls=[dict(name='run_command', args={'CommandLine': json.dumps(CMD)})])
        planner.update(overrides)
        rows = [
            dict(type='USER_INPUT', source='USER_EXPLICIT', created_at='2026-11-18T08:00:01Z', content='检查'),
            planner,
            dict(type='GENERIC', step_index=4, created_at='2026-11-18T08:00:05Z', source='MODEL',
                 status='DONE', content=content),
            dict(type='PLANNER_RESPONSE', step_index=5, created_at='2026-11-18T08:00:06Z', status='DONE'),
        ]
        return rules.attribute(rows, rules.ANTIGRAVITY_FORMAT, [exposure()])[TOKEN]['outcome']

    compact = 'Command exited with code 0.\n3 passed in 0.12s'
    assert run(compact) == 'success'
    assert run('Command exited with code 1.\r\n1 failed in 0.12s') == 'failure'
    for overrides in ({'source': 'USER_EXPLICIT'}, {'status': 'RUNNING'}, {'error': 'timeout'}):
        assert run(compact, **overrides) == 'unknown'
    for text in ('log\n' + compact, compact + '\nCommand exited with code 1.',
                 compact + '\n  Process exited with code 1.', compact + '\rCommand exited with code -1.',
                 'Command exited with code 0.\n', 'Command exited with code 0.\n\nCommand output:\n' + compact,
                 'Command exited with code 0.\nCreated At: 2026-11-18T08:00:05Z\n' + compact,
                 'Command exited with code 0.\nCommand output:\n3 passed'):
        assert run(text) == 'unknown'


_PROMPT_HEADER = ('[EvolvMem L1 线索｜以本次要求和授权为准，相关时调 experience_get(ids, session_id) '
                  '获取完整做法，采纳或跳过后调 experience_feedback_report 回报]')


def prompt_receipt(sec=6, token=TOKEN, note=NOTE, role='developer', header=_PROMPT_HEADER):
    return dict(timestamp=f'2026-11-18T08:00:{sec:02}Z', type='response_item',
                payload=dict(type='message', role=role, content=[
                    dict(type='input_text', text=f"{header}\n- [{note} | deliv:{token}] 验证指定操作")]))


def early_request(*, token=TOKEN, channel='prompt-submit'):
    from dataclasses import replace
    return replace(exposure(token), channel=channel)


def early_turn(marker=None, question='核对一下'):
    return [row(0, 'task_started'), row(1, 'task_complete'), row(4, 'task_started'),
            row(5, 'user_message', message=question), marker or prompt_receipt()]


@pytest.mark.parametrize('legacy', [True, False])
def test_early_receipt_identifies_turn_but_initial_question_and_receipt_are_not_feedback(legacy):
    header = _PROMPT_HEADER.replace('以本次要求和授权为准，', '') if legacy else _PROMPT_HEADER
    rows = early_turn(prompt_receipt(header=header), '这条经验解决了问题')
    result = evaluate([*rows, row(9, 'task_complete')], [early_request()])
    assert result['reason'] == 'insufficient_evidence'
    assert result['adoption'] == result['outcome'] == 'unknown'
    assert result['prompt_receipt'] == dict(start_line=3, line=5, close_line=6)
    assert result['evidence'] == [{'kind': 'closed', 'line': 6}] and result['llm_calls'] == 0


@pytest.mark.parametrize('rc,expected', [(0, 'success'), (1, 'failure')])
def test_early_receipt_counts_only_verification_after_hint(rc, expected):
    rows = [*early_turn(), *command(7, rc), row(9, 'task_complete')]
    result = evaluate(rows, [early_request()])
    assert result['outcome'] == expected and result['adoption'] == 'used'
    assert result['prompt_receipt']['line'] == 5
    assert [p['line'] for p in result['evidence']] == [6, 7, 8]


def test_early_receipt_still_requires_unambiguous_evidence():
    token2 = '17c5e267-a811-467a-aac3-64a3be24987f'
    marker = prompt_receipt()
    marker['payload']['content'][0]['text'] += f'\n- [{NOTE} | deliv:{token2}] 相同的提示'
    rows = [*early_turn(marker), *command(7, 0), row(9, 'task_complete')]
    exposures = [early_request(), early_request(token=token2)]
    results = rules.attribute(rows, rules.CODEX_FORMAT, exposures)
    assert all(r['outcome'] == 'unknown' and r['prompt_receipt']['line'] == 5 for r in results.values())
    rows.append(row(10, 'user_message', message=f'经验 {token2} 解决了问题'))
    results = rules.attribute(rows, rules.CODEX_FORMAT, exposures)
    assert results[TOKEN]['outcome'] == 'unknown'
    assert results[token2]['reason'] == 'user_reported_success'


@pytest.mark.parametrize('invalid', [
    'missing', 'other-receipt', 'other-note', 'user', 'assistant', 'quoted', 'no-header',
    'repeat', 'different-channel', 'manual', 'before-start', 'before-user', 'no-user',
    'after-operation', 'other-turn', 'long-delay', 'malformed', 'clock-regression',
])
def test_early_receipt_rejects_ambiguous_cross_turn_or_untrusted_markers(invalid):
    rows = early_turn()
    exp = early_request()
    if invalid == 'missing':
        rows.pop()
    elif invalid == 'other-receipt':
        rows[-1] = prompt_receipt(token='1'+TOKEN[1:])
    elif invalid == 'other-note':
        rows[-1] = prompt_receipt(note='other')
    elif invalid in ('user', 'assistant'):
        rows[-1] = prompt_receipt(role=invalid)
    elif invalid == 'quoted':
        rows[-1] = prompt_receipt(header='示例 '+_PROMPT_HEADER)
    elif invalid == 'no-header':
        rows[-1] = prompt_receipt(header='')
    elif invalid == 'repeat':
        rows.append(prompt_receipt())
    elif invalid == 'different-channel':
        exp = early_request(channel='context-trigger')
    elif invalid == 'manual':
        exp = exposure()
    elif invalid == 'before-start':
        rows.insert(2, rows.pop())
    elif invalid == 'before-user':
        rows[-2], rows[-1] = rows[-1], rows[-2]
    elif invalid == 'no-user':
        rows.pop(-2)
    elif invalid == 'after-operation':
        rows[-1:-1] = command(5, 0, cid='old')
    elif invalid == 'other-turn':
        rows[-1:-1] = [row(5, 'task_complete'), row(6, 'task_started'), row(6, 'user_message', message='另一个问题')]
    elif invalid == 'long-delay':
        rows[-1] = prompt_receipt(sec=14)
    elif invalid == 'malformed':
        rows[-1]['timestamp'] = 'bad'
    elif invalid == 'clock-regression':
        rows[-1]['timestamp'] = '2026-11-18T08:00:02Z'
    rows += [*command(16, 0), row(20, 'task_complete')]
    result = evaluate(rows, [exp])
    assert result['outcome'] == 'unknown' and 'prompt_receipt' not in result


def test_early_receipt_does_not_bridge_an_interruption_or_incomplete_turn():
    rows = [*early_turn(), *command(7, 0)]
    assert evaluate(rows, [early_request()])['reason'] == 'awaiting_turn_end'
    rows += [row(10, 'turn_aborted'), row(11, 'task_started'), *command(12, 0), row(14, 'task_complete')]
    result = evaluate(rows, [early_request()])
    assert result['reason'] == 'turn_interrupted'
    assert result['outcome'] == 'unknown' and 'prompt_receipt' not in result


def test_early_receipt_on_first_turn_cannot_credit_next_turn():
    rows = [*early_turn()[2:], row(7, 'task_complete'), row(9, 'task_started'),
            *command(10, 0), row(12, 'task_complete')]
    result = evaluate(rows, [early_request()])
    assert result['reason'] == 'insufficient_evidence'
    assert result['prompt_receipt'] == dict(start_line=1, line=3, close_line=4)


@pytest.mark.parametrize('issue', ['close-precedes-hint', 'multiple-users', 'repeated-prompt-after-hint',
                                   'prior-still-running', 'mixed-ordered', 'unknown-channel'])
def test_early_receipt_conflicting_order_cannot_establish_success(issue):
    rows = early_turn(question='这条经验解决了问题')
    exp = early_request()
    if issue == 'close-precedes-hint':
        rows.append(row(5, 'task_complete'))
    elif issue == 'multiple-users':
        rows[-1:-1] = [row(5, 'user_message', message='换个任务再做')]
    elif issue == 'repeated-prompt-after-hint':
        rows.append(row(6, 'user_message', message='这条经验解决了问题'))
    elif issue == 'prior-still-running':
        rows.pop(1)
    elif issue == 'mixed-ordered':
        rows[-1] = prompt_receipt(sec=4)
    elif issue == 'unknown-channel':
        exp = early_request(channel='not-confirmed')
    if issue != 'repeated-prompt-after-hint':
        rows.extend(command(7, 0))
    rows.append(row(10, 'task_complete'))
    result = evaluate(rows, [exp])
    assert result['outcome'] == 'unknown'
    if issue != 'repeated-prompt-after-hint':
        assert 'prompt_receipt' not in result


def test_early_receipt_keeps_post_hint_user_feedback_and_coexists_with_ordinary_deliveries():
    from dataclasses import replace
    from datetime import timedelta
    early = early_request()
    ordinary = replace(exposure('ordinary', 'another'), at=AT+timedelta(seconds=3))
    rows = [*early_turn(), *command(7, 0), row(10, 'task_complete')]
    result = rules.attribute(rows, rules.CODEX_FORMAT, [early, ordinary])
    assert all(r['outcome'] == 'unknown' for r in result.values())
    rows.insert(-1, row(9, 'user_message', message=f'经验 {TOKEN} 还是失败'))
    result = rules.attribute(rows, rules.CODEX_FORMAT, [early, ordinary])
    assert result[TOKEN]['outcome'] == 'failure'
    assert result['ordinary']['outcome'] == 'unknown'
