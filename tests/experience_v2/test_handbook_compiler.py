import json

import pytest

from evolvmem.experience_v2 import handbook
from evolvmem.experience_v2.handbook_files import FileState, HandbookError


def source(uid='h', rule='按原始记录核对', **extra):
    return {'id': uid, 'revision': 1, 'kind': 'habit', 'rule': rule, 'scope': {'project':'demo'}, **extra}


def draft(existing, sources):
    return handbook.compile_draft(FileState(existing, None), sources, owner='alice', project='demo',
                                  directory='/srv/test', filename='AGENTS.md', prior_revision=0)


def test_exact_budget_with_multibyte_input_and_honest_diff():
    # Include CRLF and both markers in the limit. One extra Unicode rule cannot displace a fitting one.
    before = '\ufeff# 手写\r\n\r\n' + handbook.START + '\r\n旧规则\r\n' + handbook.END + '\r\n尾部无换行'
    base = len(draft(before.encode(), [source(rule='x')])[0]['managed'].encode()) - 1
    exact = '甲' * ((1500-base)//3) + 'x' * ((1500-base)%3)
    d, data = draft(before.encode(), [source(rule=exact), source('ignored', '多一条')])
    assert d['token_upper_bound'] == len(d['managed'].encode()) == 1500
    assert len(d['sources']) == d['omitted']['budget'] == 1
    assert data.startswith('\ufeff# 手写\r\n\r\n'.encode()) and data.endswith('\r\n尾部无换行'.encode())
    assert '\n-旧规则\r\n' in d['diff'] and exact in d['diff']
    assert draft(data, [source(rule=exact)])[0]['changed'] is False


def test_empty_or_oversized_source_never_erases_existing_managed_region():
    before = ('手写开头\n' + handbook.START + '\n保留旧条目\n' + handbook.END + '\n结尾').encode()
    for candidates in ([], [source(rule='用' * 1500)], [source(rule=handbook.END)]):
        d, data = draft(before, candidates)
        assert data == before and d['preserved_previous'] and not d['changed']
        assert d['diff'] == '' and d['sources'] == []
    d, data = draft(None, [])
    assert data == b'' and not d['changed'] and not d['preserved_previous']
    assert draft(b'plain EOF', [source()])[0]['diff'].count('No newline at end of file') == 1


@pytest.mark.parametrize('before', [handbook.START, handbook.END,
    handbook.END + '\n' + handbook.START, handbook.START + '\n' + handbook.START + '\n' + handbook.END,
    '<example>' + handbook.START + '\n' + handbook.END, 'before\0after'])
def test_malformed_file_is_rejected_before_a_draft(before):
    with pytest.raises(HandbookError):
        draft(before.encode(), [source()])


def test_rebinding_or_source_revision_changes_confirmation_and_preserves_extra_conditions():
    item = source(scope={'project':'demo','platform':'linux','role':'管理员'})
    first = draft(None, [item])[0]
    second = draft(None, [{**item, 'revision':2}])[0]
    assert '管理员' in first['managed'] and 'linux' in first['managed']
    assert first['preview_id'] != second['preview_id']
    assert first['preview_id'] != draft(b'', [item])[0]['preview_id']


def test_allowlist_rejects_traversal_duplicate_paths_and_unknown_scopes(monkeypatch):
    for bad in ('/srv/p/../somewhere', '//wsl/home/test', 'C:/tmp', '/', '/srv//app', '/tmp/app/'):
        monkeypatch.setenv('EVOLVMEM_HANDBOOK_TARGETS', json.dumps([dict(owner_id='a',project='p',directory=bad)]))
        with pytest.raises(HandbookError):
            handbook.configured_targets()
    monkeypatch.setenv('EVOLVMEM_HANDBOOK_TARGETS', json.dumps([
        dict(owner_id='a',project='p',directory='/srv/test'),
        dict(owner_id='b',project='q',directory='/srv/test')]))
    with pytest.raises(HandbookError):
        handbook.configured_targets()
