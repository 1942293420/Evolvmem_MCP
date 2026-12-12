from datetime import datetime, timezone

from evolvmem.experience_v2.backfill.pitfall_observations import observations
from evolvmem.experience_v2.pipeline.history_reader import HistoryRawRecord, HistorySession, HistorySessionSummary
from evolvmem.pitfall_hook import error_signature, event_key
from tests.experience_v2.test_hybrid_search import db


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


def native_ag(failed=True, status="DONE"):
    stamp="2026-12-01T00:00:00Z"
    return [
        dict(type="antigravity_session",version=1,id="native-1",cwd="/demo"),
        dict(type="PLANNER_RESPONSE",step_index=10,tool_calls=[dict(name="run_command",args={"CommandLine":"check"})]),
        dict(type="GENERIC",created_at=stamp,step_index=11,source="MODEL",status=status,
             content=f"Created At: {stamp}\nCompleted At: {stamp}\nCommand exited with code {int(failed)}.\n\n"
                     "Command output:\nModuleNotFoundError: No module named 'demo'"),
    ]


def test_antigravity_native_status_requires_a_unique_command_and_an_anchored_envelope():
    old=native_ag()
    sid,events,missing=observations(native_session("antigravity",old))
    assert (sid,missing)==("native-1",0)
    assert events=={event_key("antigravity","agy-step-11"):(
        error_signature("No module named 'demo'"),datetime(2026,12,1,tzinfo=timezone.utc))}
    for variant in ("success","spoof","other_tool","gap","parallel","missing_step","user_text","wrong_time"):
        rows=native_ag(variant!="success")
        if variant=="spoof":
            rows[-1]["content"]="Command exited with code 0.\n\nCommand output:\n"+rows[-1]["content"]
        if variant=="other_tool": rows[1]["tool_calls"][0]["name"]="view_file"
        if variant=="parallel": rows[1]["tool_calls"]*=2
        if variant=="gap": rows[1]["step_index"]=3
        if variant=="missing_step": del rows[2]["step_index"]
        if variant=="user_text": rows[2]["source"]="USER_EXPLICIT"
        if variant=="wrong_time": rows[2]["created_at"]="yesterday"
        assert not observations(native_session("antigravity",rows))[1],variant
    old[0]["parent_conversation_id"]="another"
    assert observations(native_session("antigravity",old)) is None


def test_codex_structured_tool_output_has_to_match_a_single_literal_call():
    import json
    def case(command,rc=1):
        chunk=dict(chunk_id="a1",wall_time_seconds=.23,exit_code=rc,output="ENOSPC on device")
        return [
            dict(type="session_meta",payload=dict(id="native-1")),
            dict(type="response_item",payload=dict(type="custom_tool_call",name="exec",call_id="x",input=command)),
            dict(type="response_item",timestamp="2026-12-01T00:00:00Z",
                 payload=dict(type="custom_tool_call_output",call_id="x",output=[
                  dict(type="input_text",text="Script completed\nWall time 0.3 seconds\nOutput:\n"),
                  dict(type="input_text",text=json.dumps(chunk))])),
        ]
    cmd='text(await tools.exec_command({cmd:"example"}))'
    _,events,_=observations(native_session("codex",case(cmd)))
    assert list(events)==[event_key("codex","x")]
    mismatch=case(cmd)
    mismatch[2]["payload"]["call_id"]="different"
    ambiguous=case(cmd)
    ambiguous[-1]["payload"]["output"].append(ambiguous[-1]["payload"]["output"][-1])
    for rows in [mismatch,ambiguous,case(cmd,0),case(cmd,True),case("text(fake)"),case(cmd+";"+cmd)]:
        assert not observations(native_session("codex",rows))[1]


def test_bounded_archive_scan_supplements_hook_gaps_without_faking_live_delivery(db):
    from dataclasses import replace
    from evolvmem.experience_v2 import personal_habits, effect_metrics
    s=replace(native_session("antigravity",native_ag()),native_records=True)
    class Reader:
        def get_session(self,ref):
            return s
    for n in (1,0):
        assert personal_habits.scan_live(db,"alice",Reader(),[s.summary],2)==dict(scanned=n,errors=0)
    assert db.execute("SELECT owner_id,source_track,delivery_id FROM experience_pitfall_events").fetchall()==[("alice","backfill",None)]
    assert db.execute("SELECT count(*) FROM retrieval_impressions").fetchone()[0]==0
    health=effect_metrics.dashboard(db,"alice")["observation_health"]["pitfall"]
    assert health["recent_sessions"]==0 and health["archive_last_seen"]
