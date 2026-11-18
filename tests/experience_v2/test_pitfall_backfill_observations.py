from datetime import datetime, timezone

from evolvmem.experience_v2.backfill.pitfall_observations import observations
from evolvmem.experience_v2.pipeline.history_reader import HistoryRawRecord, HistorySession, HistorySessionSummary
from evolvmem.pitfall_hook import error_signature, event_key


def native_session(adapter, rows, *, sid='native-1', ref='archive:21'):
    summary = HistorySessionSummary(session_id='upload-snapshot', adapter=adapter, source_format=adapter+'-jsonl',
        project='工具库', source_ref=ref, library='personal', external_session_id='snapshot-1',
        created_at='2026-11-18T00:00:00Z', logical_session_id=sid, history_owner_id='alice')
    records = tuple(HistoryRawRecord(event_index=i,role='unknown',content='',raw_event=r) for i,r in enumerate(rows,1))
    return HistorySession(summary=summary,records=records)


def codex_rows(sid, stamp):
    return [
        {'type':'session_meta','payload':{'id':sid}},
        {'type':'event_msg','timestamp':stamp,'payload':{'type':'exec_command_end','call_id':'failure','exit_code':1}},
        {'type':'response_item','payload':{'type':'function_call_output','call_id':'failure','output':'ENOSPC on device'}},
        {'type':'event_msg','timestamp':stamp,'payload':{'type':'item_completed','item':{
            'type':'CommandExecution','id':'failure','exit_code':1,'aggregated_output':'ENOSPC on device'}}},
        {'type':'event_msg','timestamp':stamp,'payload':{'type':'exec_command_end','call_id':'success','exit_code':0,'stdout':'ENOSPC'}},
        {'type':'response_item','payload':{'type':'function_call_output','call_id':'stdout-only','output':'ENOSPC'}},
        {'type':'event_msg','timestamp':'2026-11-11T08:00:00','payload':{
            'type':'exec_command_end','call_id':'no-zone','exit_code':1,'stderr':'ENOSPC'}},
        {'type':'event_msg','timestamp':stamp,'payload':{'type':'exec_command_end','call_id':'weak','exit_code':1,'stderr':'error'}},
    ]


def test_codex_only_timed_native_failures_linked_to_the_correct_tool_call():
    s = native_session('codex', codex_rows('native-1','2026-11-11T08:00:00+08:00'))
    sid, failures, missing_time = observations(s)
    assert sid == 'native-1' and missing_time == 1
    assert failures == {event_key('codex','failure'): (error_signature('ENOSPC'), datetime(2026,11,11,tzinfo=timezone.utc))}


def test_claude_checks_native_failure_boolean_and_ignores_success_with_error_examples():
    def row(call, failed):
        return {'type':'user','sessionId':'native-1','timestamp':'2026-11-11T01:30:00Z',
                'message':{'role':'user','content':[{'type':'tool_result','tool_use_id':call,'is_error':failed,
                                                     'content':[{'type':'text','text':'ENOSPC on device'}]}]}}
    sid, failures, missing = observations(native_session('claude',[row('bad',True),row('ok',False),row('text','true')]))
    assert sid == 'native-1' and missing == 0
    assert failures == {event_key('claude','bad'): (error_signature('ENOSPC'),datetime(2026,11,11,1,30,tzinfo=timezone.utc))}


def test_inherited_combined_or_unverified_sessions_do_not_create_failure_observations():
    rows = codex_rows('native-1','2026-11-11T00:00:00Z')
    assert observations(native_session('codex',rows,sid='different-native-id')) is None
    assert observations(native_session('codex',rows+[{'type':'session_meta','payload':{'id':'second'}}])) is None
    rows[0]['payload']['parent_session_id']='original'
    assert observations(native_session('codex',rows)) is None
    assert observations(native_session('dsh',[])) is None
