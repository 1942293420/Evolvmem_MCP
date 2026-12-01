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
