"""Tests for dynamic recall tuning, L0 pinned ironclad rules, and context-trigger channel."""
from __future__ import annotations

import json
import sys
import types
from types import SimpleNamespace

import pytest

if sys.platform == 'win32' and 'fcntl' not in sys.modules:
    _fake_fcntl = types.ModuleType('fcntl')
    _fake_fcntl.LOCK_SH = 1
    _fake_fcntl.LOCK_EX = 2
    _fake_fcntl.LOCK_NB = 4
    _fake_fcntl.LOCK_UN = 8
    _fake_fcntl.flock = lambda *a, **kw: None
    sys.modules['fcntl'] = _fake_fcntl

from evolvmem.experience_v2 import changes_sync, hybrid_search
from evolvmem.experience_v2.mcp_tools import valid_experience_recall_args
from evolvmem.experience_v2.recall_tuning import (
    DEFAULT_RECALL_TUNING,
    channel_search_params,
    invalidate_recall_tuning_cache,
    load_effective_recall_tuning,
    normalize_recall_tuning,
)
from evolvmem.web_v2 import api_client_fleet
from evolvmem.web_v2.common import V2ApiError


def test_normalize_recall_tuning_bounds_and_channel_params() -> None:
    norm = normalize_recall_tuning({
        'l0_pinned_enabled': False,
        'l0_pinned_limit': 999,
        'l0_pinned_max_chars': -10,
        'context_min_similarity': 1.5,
        'context_min_keyword_score': 0.01,
        'context_min_keyword_matches': True,
        'context_cooldown_seconds': 'abc',
        'context_categories': ['前端经验', '非法分类', '前端经验', '数据经验'],
    })
    assert norm['l0_pinned_enabled'] is False
    assert norm['l0_pinned_limit'] == 20
    assert norm['l0_pinned_max_chars'] == 0
    assert norm['context_min_similarity'] == 0.95
    assert norm['context_min_keyword_score'] == 0.10
    assert norm['context_min_keyword_matches'] == DEFAULT_RECALL_TUNING['context_min_keyword_matches']
    assert norm['context_cooldown_seconds'] == DEFAULT_RECALL_TUNING['context_cooldown_seconds']
    assert norm['context_categories'] == ['前端经验', '数据经验']
    assert DEFAULT_RECALL_TUNING['context_cooldown_seconds'] == 0
    assert DEFAULT_RECALL_TUNING['context_max_per_session'] == 0
    assert DEFAULT_RECALL_TUNING['context_min_similarity'] == 0.68
    assert DEFAULT_RECALL_TUNING['context_min_keyword_score'] == 0.58
    assert DEFAULT_RECALL_TUNING['context_min_keyword_matches'] == 3
    assert DEFAULT_RECALL_TUNING['context_relative_floor'] == 0.56

    ctx_params = channel_search_params(norm, mode='hook', channel='context-trigger')
    assert ctx_params['limit'] == DEFAULT_RECALL_TUNING['context_limit']
    assert ctx_params['min_similarity'] == 0.95
    assert ctx_params['min_keyword_score'] == 0.10
    assert ctx_params['relative_floor'] == DEFAULT_RECALL_TUNING['context_relative_floor']

    prompt_params = channel_search_params(norm, mode='hook', channel='prompt-submit')
    assert prompt_params['min_similarity'] == DEFAULT_RECALL_TUNING['prompt_min_similarity']
    assert prompt_params['min_keyword_matches'] == DEFAULT_RECALL_TUNING['prompt_min_keyword_matches']

    mcp_params = channel_search_params(norm, mode='full', channel='mcp')
    assert mcp_params['limit'] == DEFAULT_RECALL_TUNING['mcp_limit']
    assert mcp_params['min_similarity'] == DEFAULT_RECALL_TUNING['mcp_min_similarity']


def test_load_effective_recall_tuning_ttl_cache_and_invalidate(monkeypatch) -> None:
    invalidate_recall_tuning_cache()
    calls = {'count': 0, 'sim': 0.61}

    def _fake_effective(store, *, user_id='', device_id=''):
        calls['count'] += 1
        return {'features': {'recall_tuning': {'context_min_similarity': calls['sim']}}}

    monkeypatch.setattr('evolvmem.client_fleet.get_effective_policy', _fake_effective)
    sentinel_store = object()

    r1 = load_effective_recall_tuning(sentinel_store, user_id='u1', device_id='d1', cache_ttl_s=60.0)
    r2 = load_effective_recall_tuning(sentinel_store, user_id='u1', device_id='d1', cache_ttl_s=60.0)
    assert r1['context_min_similarity'] == 0.61
    assert r2['context_min_similarity'] == 0.61
    assert calls['count'] == 1

    calls['sim'] = 0.72
    invalidate_recall_tuning_cache()
    r3 = load_effective_recall_tuning(sentinel_store, user_id='u1', device_id='d1', cache_ttl_s=60.0)
    assert r3['context_min_similarity'] == 0.72
    assert calls['count'] == 2


def test_valid_experience_recall_args_supports_context_trigger_and_category() -> None:
    assert valid_experience_recall_args({
        'query': '前端经验 render-recall-analytics.js',
        'category': '前端经验',
        'mode': 'hook',
        'surface': 'context-trigger',
        'session_id': 'sess-123',
        'timeout_ms': 700,
    }) is True
    assert valid_experience_recall_args({
        'query': 'test query',
        'category': '未知分类',
        'session_id': 'sess-123',
    }) is False


def test_experience_catalog_summary_pinned_rules_limits() -> None:
    class _CatalogCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class _CatalogConn:
        def __init__(self):
            self.queries = []

        def execute(self, sql, params=()):
            self.queries.append((sql, params))
            if 'GROUP BY category' in sql:
                return _CatalogCursor([('前端经验', 12, 2, 4), ('业务经验', 8, 1, 0)])
            if 'pinned = TRUE' in sql:
                limit = int(params[-1])
                rows = [
                    ('exp-p1', '前端经验', 'P1', '高密度明细列表禁用窄侧边抽屉，必须使用页内全宽视图'),
                    ('exp-p2', '前端经验', 'P2', '前端表格数字列必须开启 tabular-nums 对齐'),
                    ('exp-p3', '系统环境经验', 'P3', '严禁覆盖远端数据库与运行态配置'),
                ]
                return _CatalogCursor(rows[:limit])
            raise AssertionError(f'Unexpected SQL: {sql}')

    conn = _CatalogConn()
    res = changes_sync.experience_catalog_summary(
        conn, owner_ids=['jiangli'], project='evolvmem',
        pinned_enabled=True, pinned_limit=2, pinned_max_chars=200,
    )
    assert res['total'] == 20
    assert len(res['pinned_rules']) == 2
    assert [r['id'] for r in res['pinned_rules']] == ['exp-p1', 'exp-p2']

    res_char_capped = changes_sync.experience_catalog_summary(
        conn, owner_ids=['jiangli'], project='evolvmem',
        pinned_enabled=True, pinned_limit=5, pinned_max_chars=45,
    )
    assert len(res_char_capped['pinned_rules']) == 1
    assert sum(len(r['rule']) for r in res_char_capped['pinned_rules']) <= 45

    res_disabled = changes_sync.experience_catalog_summary(
        conn, owner_ids=['jiangli'], project='evolvmem', pinned_enabled=False,
    )
    assert res_disabled['pinned_rules'] == []


def test_recall_pg_experiences_context_trigger_policy_and_excludes(monkeypatch) -> None:
    class _RecallCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class _RecallConn:
        def execute(self, sql, params=()):
            if 'FROM retrieval_impressions' in sql:
                return _RecallCursor([('exp-delivered-1',)])
            if 'pinned = TRUE' in sql:
                return _RecallCursor([('exp-pinned-1', '前端经验', 'P', 'R')])
            if 'set_config' in sql:
                return _RecallCursor([])
            raise AssertionError(f'Unexpected SQL: {sql}')

        def commit(self):
            return None

    conn = _RecallConn()

    # 1. Disabled context-trigger returns zero-cost response without calling hybrid_search
    def _boom_search(*a, **kw):
        raise AssertionError('hybrid_search must not run when context-trigger disabled')

    monkeypatch.setattr('evolvmem.experience_v2.hybrid_search.hybrid_search', _boom_search)
    monkeypatch.setattr('evolvmem.experience_v2.hybrid_search._validate', lambda *a, **kw: None)
    monkeypatch.setattr('evolvmem.experience_v2.hybrid_search._budget', lambda *a, **kw: None)

    off_res = changes_sync.recall_pg_experiences(
        conn, owner_id='jiangli', query='css layout', category='前端经验',
        mode='hook', channel='context-trigger',
        tuning={'context_trigger_enabled': False},
    )
    assert off_res['diagnostics']['disabled_by_policy'] is True
    assert off_res['results'] == []

    cat_off_res = changes_sync.recall_pg_experiences(
        conn, owner_id='jiangli', query='css layout', category='前端经验',
        mode='hook', channel='context-trigger',
        tuning={'context_trigger_enabled': True, 'context_categories': ['系统环境经验']},
    )
    assert cat_off_res['diagnostics']['disabled_by_policy'] is True

    # 2. Enabled context-trigger forwards dynamic params + category + excludes L0 pinned IDs
    captured = {}

    def _fake_hybrid(c, **kw):
        captured.update(kw)
        return {'items': [], 'total': 0, 'diagnostics': {'mode': 'keywords_only'}}

    monkeypatch.setattr('evolvmem.experience_v2.hybrid_search.hybrid_search', _fake_hybrid)
    monkeypatch.setattr('evolvmem.experience_v2.embedding_client.EmbeddingClient', SimpleNamespace(from_environment=lambda: None))

    on_res = changes_sync.recall_pg_experiences(
        conn, owner_id='jiangli', query='css layout drawer', category='前端经验',
        mode='hook', channel='context-trigger', session_id='sess-xyz',
        tuning={
            'l0_pinned_enabled': True,
            'l0_pinned_limit': 5,
            'context_trigger_enabled': True,
            'context_categories': ['前端经验'],
            'context_limit': 4,
            'context_min_similarity': 0.58,
            'context_min_keyword_score': 0.42,
            'context_min_keyword_matches': 2,
            'context_relative_floor': 0.46,
            'context_relative_margin': 0.04,
        },
    )
    assert captured['category'] == '前端经验'
    assert captured['limit'] == 4
    assert captured['min_similarity'] == 0.58
    assert captured['min_keyword_score'] == 0.42
    assert captured['min_keyword_matches'] == 2
    assert captured['relative_floor'] == 0.46
    assert captured['relative_margin'] == 0.04
    assert set(captured['exclude_ids']) == {'exp-delivered-1', 'exp-pinned-1'}
    assert on_res['diagnostics']['tuning']['channel'] == 'context-trigger'

    # 3. Cross-category thought recall (category=None) forwards context_categories to hybrid_search
    captured.clear()
    changes_sync.recall_pg_experiences(
        conn, owner_id='jiangli', query='调整页面布局和样式', category=None,
        mode='hook', channel='context-trigger', session_id='sess-xyz',
        tuning={'context_trigger_enabled': True, 'context_categories': ['前端经验', '系统环境经验']},
    )
    assert captured['category'] is None
    assert captured['categories'] == ['前端经验', '系统环境经验']

    # 4. hybrid_search._where handles categories filter properly
    sql_cats, p_cats = hybrid_search._where(
        ['jiangli'], '', {}, 'active', None, None, None, categories=['前端经验', '业务经验'],
    )
    assert 'n.category = ANY(%s::text[])' in sql_cats
    assert ['前端经验', '业务经验'] in p_cats
    sql_empty, _ = hybrid_search._where(
        ['jiangli'], '', {}, 'active', None, None, None, categories=[],
    )
    assert 'FALSE' in sql_empty


def test_web_recall_tuning_api_and_client_fleet_preserve(monkeypatch) -> None:
    policies: dict[tuple[str, str], dict] = {
        ('global', '*'): {
            'scope_type': 'global',
            'scope_id': '*',
            'excluded_session_ids': ['tmp-*'],
            'excluded_workspaces': ['/tmp/ws'],
            'excluded_projects': ['sandbox'],
            'collectors': ['codex', 'antigravity'],
            'features': {
                'experience_recall_enabled': True,
                'feishu_alert_webhook_url': 'https://open.feishu.cn/open-apis/bot/v2/hook/secret123',
                'recall_tuning': {'context_cooldown_seconds': 90, 'l0_pinned_limit': 3},
            },
            'policy_version': 4,
        },
    }

    class _FakeStore:
        def query(self, sql, params=()):
            assert 'list_agent_policies' in sql
            return [
                {
                    'scope_type': k[0],
                    'scope_id': k[1],
                    'excluded_session_ids': json.dumps(v['excluded_session_ids']),
                    'excluded_workspaces': json.dumps(v['excluded_workspaces']),
                    'excluded_projects': json.dumps(v['excluded_projects']),
                    'collectors': json.dumps(v['collectors']),
                    'features': json.dumps(v['features']),
                    'policy_version': v['policy_version'],
                }
                for k, v in policies.items()
            ]

    def _fake_upsert(store, *, scope_type, scope_id, excluded_session_ids=None, excluded_workspaces=None,
                     excluded_projects=None, collectors=None, features=None, actor_id=''):
        prev = policies.get((scope_type, scope_id), {})
        ver = int(prev.get('policy_version') or 0) + 1
        row = {
            'scope_type': scope_type,
            'scope_id': scope_id,
            'excluded_session_ids': list(excluded_session_ids or []),
            'excluded_workspaces': list(excluded_workspaces or []),
            'excluded_projects': list(excluded_projects or []),
            'collectors': list(collectors or ['codex']),
            'features': dict(features or {}),
            'policy_version': ver,
        }
        policies[(scope_type, scope_id)] = row
        return row

    def _fake_effective(store, *, user_id='', device_id=''):
        return dict(policies[('global', '*')])

    monkeypatch.setattr(api_client_fleet, '_list_policies_raw', lambda store: store.query('SELECT * FROM em_control.list_agent_policies()'))
    monkeypatch.setattr(api_client_fleet, 'get_effective_policy', _fake_effective)
    monkeypatch.setattr(api_client_fleet, 'upsert_policy', _fake_upsert)

    console = SimpleNamespace(_pg_store=_FakeStore())
    # 1. Non-admin can GET but cannot POST
    monkeypatch.setattr(
        api_client_fleet,
        'resolve_actor_and_library',
        lambda c, s, owner=None: ({'id': 'xuan', 'is_admin': False}, 'xuan', True, {}, {'libraries': []}),
    )
    get_res = api_client_fleet.get_recall_tuning(console, {}, {})
    assert get_res['ok'] is True
    assert get_res['can_edit'] is False
    assert get_res['tuning']['context_cooldown_seconds'] == 90
    assert get_res['tuning']['l0_pinned_limit'] == 3

    with pytest.raises(V2ApiError) as exc_info:
        api_client_fleet.post_recall_tuning(console, {}, {'tuning': {'context_cooldown_seconds': 60}})
    assert exc_info.value.status == 403

    # 2. Admin POST recall-tuning preserves excluded_* and feishu_alert_webhook_url
    monkeypatch.setattr(
        api_client_fleet,
        'resolve_actor_and_library',
        lambda c, s, owner=None: ({'id': 'jiangli', 'is_admin': True}, 'jiangli', True, {}, {'libraries': []}),
    )
    post_res = api_client_fleet.post_recall_tuning(
        console,
        {},
        {'scope_type': 'global', 'tuning': {'context_cooldown_seconds': 45, 'l0_pinned_limit': 7}},
    )
    assert post_res['ok'] is True
    assert post_res['tuning']['context_cooldown_seconds'] == 45
    assert post_res['tuning']['l0_pinned_limit'] == 7
    saved_global = policies[('global', '*')]
    assert saved_global['excluded_session_ids'] == ['tmp-*']
    assert saved_global['collectors'] == ['codex', 'antigravity']
    assert saved_global['features']['feishu_alert_webhook_url'].endswith('secret123')

    # 3. post_client_fleet_policy without recall_tuning preserves saved recall_tuning
    fleet_res = api_client_fleet.post_client_fleet_policy(
        console,
        {},
        {
            'scope_type': 'global',
            'excluded_session_ids': ['tmp-*'],
            'excluded_workspaces': [],
            'excluded_projects': [],
            'collectors': ['codex', 'antigravity'],
            'features': {'experience_recall_enabled': True, 'feishu_alert_webhook_url': '***'},
        },
    )
    assert fleet_res['ok'] is True
    assert policies[('global', '*')]['features']['recall_tuning']['context_cooldown_seconds'] == 45
    assert policies[('global', '*')]['features']['feishu_alert_webhook_url'].endswith('secret123')
