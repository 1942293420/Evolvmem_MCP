from __future__ import annotations

import pytest
from evolvmem.history_pg.workspace_views import WorkspaceHistoryReader
from evolvmem.history_pg.history_web_pg import dispatch_pg_history_api
from evolvmem.history_pg.workspace_paths import workspace_key
from tests.stage5.test_workspace_history_views import seeded


def set_dates(cfg, bids):
    dates = {'a': '2026-11-17T15:59:59Z', 'case': '2026-11-17T16:00:00Z',
             'other': '2026-11-16T16:00:00Z', 'unknown': '2026-11-17 23:00:00',
             'mixed': 'invalid', 'bad': '2026-11-18'}
    with cfg.connect(cfg.history_migration_db) as conn:
        for name, stamp in dates.items():
            conn.execute('UPDATE em_history.blocks SET observed_last_at=%s WHERE block_id=%s', (stamp, bids[name]))
        conn.commit()


def test_calendar_range_matches_beijing_boundaries_without_shrinking_delete_counts(seeded):
    cfg, prefix, proj, bids = seeded
    set_dates(cfg, bids)
    reader = WorkspaceHistoryReader(cfg, user_id='workspace-test', date_from='2026-11-17', date_to='2026-11-17')
    key = workspace_key(r'C:\One\App')
    project = reader.project_overview(key)
    assert [b['block_id'] for b in project['blocks']] == [bids['a']]
    groups = {p['project']: p for p in reader.projects()['projects']}
    assert groups[key]['block_count'] == 1 and groups[key]['total_block_count'] == 2
    assert [b['block_id'] for b in reader.unassigned()['blocks'] if b['block_id'].startswith(prefix)] == [bids['unknown']]
    empty = WorkspaceHistoryReader(cfg, user_id='workspace-test', date_from='2026-12-01').project_overview(key)
    assert empty['ok'] and empty['blocks'] == [] and empty['total_block_count'] == 2


def test_date_search_filters_before_limit_and_selected_turns_remain_complete(seeded):
    cfg, prefix, proj, bids = seeded
    set_dates(cfg, bids)
    reader = WorkspaceHistoryReader(cfg, user_id='workspace-test', date_from='2026-11-17', date_to='2026-11-17')
    hits = reader.hybrid_search('needle', project=workspace_key(r'C:\One\App'), limit=1)
    assert [h['block_id'] for h in hits] == [bids['a']]
    with cfg.connect(cfg.history_migration_db) as conn:
        conn.execute("UPDATE em_history.messages SET recorded_at='2020-01-01' WHERE block_id=%s", (bids['a'],))
        conn.commit()
    result = reader.block_turn_page(bids['a'], limit=1)
    assert result['ok'] and len(result['messages']) == 1
    assert result['messages'][0]['recorded_at'] == '2020-01-01'


def test_trash_date_range_uses_conversation_activity_and_reports_entire_group(seeded):
    cfg, prefix, proj, bids = seeded
    set_dates(cfg, bids)
    first, second = workspace_key(r'C:\One\App'), workspace_key(r'C:\Two\App')
    writer = WorkspaceHistoryReader(cfg, user_id='workspace-test')
    for key in (first, second):
        writer.manage('delete', kind='workspace', key=key, project=key, request_id=prefix+key)
    reader = WorkspaceHistoryReader(cfg, user_id='workspace-test', date_from='2026-11-18', date_to='2026-11-18')
    items = {x['key']: x for x in reader.manage('trash')['items']}
    assert first in items and second not in items
    assert items[first]['block_count'] == 1 and items[first]['total_block_count'] == 2
    # Date filters must never change what a restore operation addresses.
    reader.manage('restore', kind='workspace', key=first, project=first, request_id=prefix+'restore')
    assert len(writer.project_overview(first)['blocks']) == 2


@pytest.mark.parametrize('params', [{'date_from':'2026-02-30'}, {'date_from':'2026-11-18','date_to':'2026-11-17'}, {'date_to':'yesterday'}])
def test_bad_date_query_is_rejected_without_falling_back_to_an_unfiltered_result(seeded, params):
    cfg, prefix, proj, bids = seeded
    status, payload = dispatch_pg_history_api('GET','/api/history-candidate/projects',{'grouping':'workspace',**params},{},owner_verified=True,pg_config=cfg,environ={'EVOLVMEM_CONSOLE_OWNER_ID':'workspace-test','EVOLVMEM_HISTORY_CANDIDATE_NAMESPACE':'workspace-test'})
    assert status == 400 and payload['ok'] is False


def test_http_date_query_reaches_the_actual_workspace_reader(seeded):
    cfg, prefix, proj, bids = seeded
    set_dates(cfg,bids)
    status,payload=dispatch_pg_history_api('GET','/api/history-candidate/search',{'grouping':'workspace','q':'needle','date_from':'2026-11-18','date_to':'2026-11-18','project':workspace_key(r'C:\One\App')},{},owner_verified=True,pg_config=cfg,environ={'EVOLVMEM_CONSOLE_OWNER_ID':'workspace-test','EVOLVMEM_HISTORY_CANDIDATE_NAMESPACE':'workspace-test'})
    assert status == 200 and [x['block_id'] for x in payload['items']] == [bids['case']]


def test_archive_fallback_is_utc_but_unknown_source_zone_keeps_its_displayed_calendar_day(seeded):
    cfg, prefix, proj, bids = seeded
    with cfg.connect(cfg.history_migration_db) as conn:
        conn.execute("UPDATE em_history.blocks SET adapter='dsh',kind='live_session',observed_last_at='2026-11-17 16:00:00' WHERE block_id=%s",(bids['a'],))
        conn.execute("UPDATE em_history.blocks SET observed_last_at='2026-11-17 16:00:00' WHERE block_id=%s",(bids['case'],))
        conn.commit()
    reader=WorkspaceHistoryReader(cfg,user_id='workspace-test',date_from='2026-11-18',date_to='2026-11-18')
    assert [x['block_id'] for x in reader.project_overview(workspace_key(r'C:\One\App'))['blocks']]==[bids['a']]


def test_legacy_project_trash_also_obeys_conversation_date(seeded):
    cfg,prefix,proj,bids=seeded
    with cfg.connect(cfg.history_migration_db) as conn:
        conn.execute("UPDATE em_history.blocks SET observed_last_at='2026-11-18' WHERE block_id=%s",(bids['oldtrash'],))
        conn.commit()
    reader=WorkspaceHistoryReader(cfg,user_id='workspace-test',date_from='2026-11-18',date_to='2026-11-18')
    items={x['key']:x for x in reader.manage('trash')['items']}
    assert proj+'-trash' in items and items[proj+'-trash']['total_block_count']==1
    older=WorkspaceHistoryReader(cfg,user_id='workspace-test',date_to='2026-11-17')
    assert proj+'-trash' not in {x['key'] for x in older.manage('trash')['items']}


def test_console_v2_dates_reach_pg_in_all_read_branches_and_keep_acl(seeded, monkeypatch):
    from evolvmem.web_v2.api_pipeline_history_and_control import handle_history
    from evolvmem.web_v2.common import V2ApiError
    import evolvmem.history_pg.history_web_pg as history_api
    cfg,prefix,proj,bids=seeded
    set_dates(cfg,bids)
    monkeypatch.setattr(history_api, 'load_pg_history_config', lambda: cfg)
    class Console:
        def dispatch(self, method, path, params, session):
            return 200, 'application/json', {'current_user':{'id':'workspace-test'},'libraries':[{'id':'workspace-test','can_read_history':True}]}
    console=Console()
    key=workspace_key(r'C:\One\App')
    params={'grouping':'workspace','date_from':'2026-11-17','date_to':'2026-11-17'}
    def read(view, **extra):
        value=handle_history(console,{},'GET',dict(params,view=view,**extra))
        assert value['http_status']==200 and value['ok'],value
        return value
    groups={x['project']:x for x in read('projects')['projects']}
    assert groups[key]['block_count']==1 and groups[key]['total_block_count']==2
    assert [x['block_id'] for x in read('project',project_id=key)['blocks']]==[bids['a']]
    assert [x['block_id'] for x in read('search',q='needle',project=key)['items']]==[bids['a']]
    unknown=[x['block_id'] for x in read('unassigned')['blocks'] if x['block_id'].startswith(prefix)]
    assert unknown==[bids['unknown']]
    assert len(read('turns',block_id=bids['a'],offset=0,limit=1)['messages'])==1
    assert read('turns',block_id=bids['a'],offset=1,limit=1)['has_more'] is False
    writer=WorkspaceHistoryReader(cfg,user_id='workspace-test')
    writer.manage('delete',kind='workspace',key=key,project=key,request_id=prefix+'v2delete')
    trash={x['key']:x for x in read('trash')['items']}
    assert trash[key]['block_count']==1 and trash[key]['total_block_count']==2
    with pytest.raises(V2ApiError) as denied:
        read('projects',owner_id='ungranted-user')
    assert denied.value.status==403
