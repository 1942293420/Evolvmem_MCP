"""Real v2 HTTP, disposable PostgreSQL schema and an explicitly mapped temporary Linux project."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import sys
import uuid
from urllib.parse import urlencode

import psycopg
import pytest

from evolvmem.experience_v2 import handbook
from tests.stage5.test_web_console_v2_full_chain import OWNER_CSRF, PEER_CSRF, _http_req, v2_live_server

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Linux-only file publication')
OWNER = 'admin_owner'
PROJECT = 'isolated-handbook'


def note(conn, uid, *, owner=OWNER, project=PROJECT, kind='habit', status='active', origin='manual'):
    conn.execute("""INSERT INTO experience_notes
        (id,owner_id,category,kind,origin,scope,problem,solution,reusable_experience,status)
        VALUES (%s,%s,'系统环境经验',%s,%s,%s::jsonb,'触发情况','做法',%s,%s)""",
        (uid, owner, kind, origin, json.dumps({'project':project} if project else {}), '执行规则 ' + uid, status))


def vote(conn, uid, session, *, project=PROJECT, owner=OWNER, recipient=OWNER, outcome='success', line=2):
    result = {'outcome':outcome, 'adoption':'used', 'source':{'archive_id':session, 'sha256':'a'*64},
        'reason':'user_reported_success' if outcome == 'success' else 'user_reported_failure',
        'evidence':[{'kind':'user','line':line}]}
    conn.execute("""INSERT INTO retrieval_impressions(owner_id,item_uid,session_id,recipient_id,project,channel,
        delivery_id,delivery_state,delivered_at,usage_result)
        VALUES (%s,%s,%s,%s,%s,'prompt-submit',%s,'delivered',clock_timestamp(),%s::jsonb)""",
        (owner, uid, session, recipient, project, uuid.uuid4(), json.dumps(result)))


@pytest.fixture
def site(v2_live_server, tmp_path, monkeypatch):
    web = v2_live_server
    directory = tmp_path / 'published rules'
    directory.mkdir()
    monkeypatch.setenv('EVOLVMEM_HANDBOOK_TARGETS', json.dumps([
        dict(owner_id=OWNER, project=PROJECT, directory=str(directory))]))
    with psycopg.connect(web['dsn'], options=f"-c search_path={web['schema']},public", autocommit=True) as conn:
        note(conn, 'handbook-habit')
        yield directory, conn, web['port']


def request(port, path='preview', *, method='GET', cookie='tok-owner-v2', csrf=OWNER_CSRF, **params):
    vals = {'project':PROJECT, 'filename':'AGENTS.md', **params}
    url = '/api/console-v2/handbook/' + path
    status, _, raw = _http_req(port, method, url + ('?' + urlencode(vals) if method == 'GET' else ''),
        cookie=cookie, csrf=csrf, body=vals if method == 'POST' else None)
    return status, json.loads(raw)


def preview(port, **params):
    st, payload = request(port, **params)
    assert st == 200, payload
    return payload['preview']


def confirm(port, draft, **params):
    return request(port, 'publish', method='POST', **{'preview_id':draft['preview_id'], 'confirmed':True, **params})


def test_http_scope_verified_sessions_and_explicit_publication(site):
    directory, conn, port = site
    file = directory / 'AGENTS.md'
    original = '# 人工维护\n具体的手写规则。\n'.encode()
    file.write_bytes(original)
    file.chmod(0o640)
    for uid, fields in [
        ('other-project', {'project':'different'}), ('unbound', {'project':None}), ('foreign', {'owner':'peer_viewer'}),
        ('shared', {'owner':'public'}), ('retired', {'status':'retired'}), ('unconfirmed-habit', {'origin':'pipeline'}),
        ('verified', {'kind':'procedure'}), ('one-chat', {'kind':'procedure'}), ('outdated', {'kind':'procedure'}),
        ('lost', {'kind':'procedure'}), ('ordinary', {'kind':'procedure'}), ('public-proof', {})]:
        note(conn, uid, **fields)
    conn.execute("""UPDATE experience_notes SET evidence='[{"library":"public","source":"archive:public"}]'
        WHERE id='public-proof'""")
    for uid in ('verified','outdated','lost'):
        vote(conn, uid, uid+'-1')
        vote(conn, uid, uid+'-2')
    for _ in range(3):
        vote(conn, 'one-chat', 'only-one')
    vote(conn, 'one-chat', 'third-party', recipient='peer_viewer')
    vote(conn, 'one-chat', 'another-project', project='other')
    vote(conn, 'one-chat', 'no-line', line=0)
    vote(conn, 'lost', 'lost-2', outcome='failure')
    conn.execute("""INSERT INTO experience_events(event_id,owner_id,actor_id,request_id,action,note_id,after_json)
        VALUES ('edit-handbook',%s,%s,'rev-handbook','update','outdated','{}')""", (OWNER, OWNER))
    for params in [dict(cookie=''), dict(cookie='tok-peer-v2',owner_id=OWNER), dict(owner_id='public'),
                   dict(inspect='1'), dict(project='different'), dict(filename='../other'),
                   dict(directory='/tmp'), dict(managed='injected')]:
        assert request(port, **params)[0] in (400, 401, 403)
    d = preview(port)
    assert {x['id'] for x in d['sources']} == {'handbook-habit', 'verified'}
    success = next(x for x in d['sources'] if x['id'] == 'verified')
    assert success['successes'] == len(success['proof']) == 2
    assert '+- 个人习惯' in d['diff'] and '+- 经验' in d['diff']
    assert file.read_bytes() == original and set(directory.iterdir()) == {file}
    assert conn.execute('SELECT count(*) FROM handbook_publications').fetchone()[0] == 0
    for fields in [dict(confirmed='true'), dict(confirmed=False), dict(csrf=''),
                   dict(cookie='tok-peer-v2', csrf=PEER_CSRF, owner_id=OWNER), dict(filename='CLAUDE.md')]:
        assert confirm(port, d, **fields)[0] in (400, 403, 409)
    assert file.read_bytes() == original and not (directory/'CLAUDE.md').exists()
    with ThreadPoolExecutor(max_workers=2) as workers:
        a, b = list(workers.map(lambda _:confirm(port, d), (1, 2)))
    assert a[0] == b[0] == 200, (a,b)
    assert sorted(x[1]['publication']['replayed'] for x in (a,b)) == [False, True]
    assert all(x[1]['publication']['revision'] == 1 for x in (a,b))
    assert file.read_bytes() == original + d['managed'].encode() and file.stat().st_mode & 0o777 == 0o640
    assert set(directory.iterdir()) == {file}
    latest = preview(port)
    assert latest['last_publication']['file_matches'] and latest['changed'] is False
    assert latest['last_publication']['after_sha256'] == hashlib.sha256(file.read_bytes()).hexdigest()
    assert conn.execute('SELECT status,jsonb_array_length(sources) FROM handbook_publications').fetchall() == [('published',2)]
    conn.execute("UPDATE experience_notes SET status='dormant' WHERE owner_id=%s AND scope->>'project'=%s", (OWNER, PROJECT))
    keep = preview(port)
    assert keep['preserved_previous'] and not keep['changed'] and keep['sources'] == []
    assert confirm(port, keep)[0] == 409 and file.read_bytes() == original + d['managed'].encode()


def test_changed_source_file_crash_recovery_and_both_filenames(site, monkeypatch):
    directory, conn, port = site
    file = directory/'CLAUDE.md'
    opts = {'filename':'CLAUDE.md'}
    first = preview(port, **opts)
    assert not file.exists()
    conn.execute("UPDATE experience_notes SET reusable_experience='修订后的规则',revision=2 WHERE id='handbook-habit'")
    assert confirm(port, first, **opts)[0] == 409 and not file.exists()
    second = preview(port, **opts)
    file.write_bytes(b'Human work without a trailing newline')
    assert confirm(port, second, **opts)[0] == 409 and file.read_bytes().endswith(b'newline')
    reviewed = preview(port, **opts)
    replace = handbook.replace_file
    def interrupted(*args):
        replace(*args)
        raise OSError('after rename, before receipt')
    with monkeypatch.context() as patch:
        patch.setattr(handbook, 'replace_file', interrupted)
        assert confirm(port, reviewed, **opts)[0] == 503
    actual = file.read_bytes()
    assert actual.startswith(b'Human work without a trailing newline\n') and '修订后的规则'.encode() in actual
    pending = preview(port, **opts)
    assert pending['awaiting_receipt']['preview_id'] == reviewed['preview_id']
    assert conn.execute('SELECT status FROM handbook_publications').fetchone() == ('prepared',)
    assert confirm(port, reviewed, **opts)[1]['publication']['replayed']
    assert conn.execute('SELECT status,revision FROM handbook_publications').fetchall() == [('published',1)]
    assert file.read_bytes() == actual and not (directory/'AGENTS.md').exists()
    file.write_bytes(b'External edit after publication')
    replay = confirm(port, reviewed, **opts)
    assert replay[0] == 200 and replay[1]['publication']['file_matches'] is False
    assert file.read_bytes() == b'External edit after publication'
    fresh = preview(port, **opts)
    assert confirm(port, fresh, **opts)[1]['publication']['revision'] == 2
    assert file.read_bytes().startswith(b'External edit after publication\n')


def test_symlinks_hardlinks_and_malformed_markers_block_writes(site):
    directory, _, port = site
    file = directory/'AGENTS.md'
    other = directory.parent/'outside.txt'
    other.write_text('outside')
    file.symlink_to(other)
    assert request(port)[0] == 409 and other.read_text() == 'outside'
    file.unlink()
    os.link(other, file)
    assert request(port)[0] == 409 and other.read_text() == 'outside'
    file.unlink()
    file.write_text(handbook.START)
    assert request(port)[1]['error'] == 'handbook_ambiguous_markers'
    file.unlink()
    new = preview(port)
    assert new['before_sha256'] is None and not file.exists()
    assert confirm(port, new)[0] == 200
    assert file.read_bytes() == new['managed'].encode() and file.stat().st_mode & 0o777 == 0o600
