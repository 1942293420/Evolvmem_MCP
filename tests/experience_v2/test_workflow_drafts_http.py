"""Project procedures require independent ordered evidence, then two independent ACL gates."""
import hashlib
import json
import uuid
from urllib.parse import urlencode

import psycopg
import pytest

from tests.experience_v2.test_handbook_http import note, OWNER, PROJECT
from tests.stage5.test_web_console_v2_full_chain import OWNER_CSRF, PEER_CSRF, _http_req, v2_live_server

PEER = 'peer_viewer'
STEPS = ('check-lines', 'read-back')


@pytest.fixture
def site(v2_live_server):
    web = v2_live_server
    with psycopg.connect(web['dsn'], options=f"-c search_path={web['schema']},public", autocommit=True) as db:
        for i, uid in enumerate(STEPS):
            note(db, uid, kind='procedure')
            db.execute("UPDATE experience_notes SET problem=%s, reusable_experience=%s WHERE id=%s",
                       (f'私有背景{i}', ('核对行数', '回读并核对总额')[i], uid))
        yield db, web['port']


def session(db, sid, *, order=STEPS, lines=(3, 7), archive=None, recipient=OWNER,
            project=PROJECT, reason='user_reported_success', outcome='success', digest=None):
    archive = archive or sid
    sha = digest or hashlib.sha256(archive.encode()).hexdigest()
    for uid, line in zip(order, lines):
        result = {'adoption': 'used', 'outcome': outcome, 'reason': reason,
                  'source': {'archive_id': archive, 'sha256': sha},
                  'evidence': [{'kind': 'user', 'line': line}]}
        db.execute("""INSERT INTO retrieval_impressions
            (owner_id,item_uid,session_id,recipient_id,project,channel,delivery_id,delivery_state,delivered_at,usage_result)
            VALUES (%s,%s,%s,%s,%s,'prompt-submit',%s,'delivered',clock_timestamp(),%s::jsonb)""",
            (OWNER, uid, sid, recipient, project, uuid.uuid4(), json.dumps(result)))


def request(port, *, peer=False, post=False, csrf=None, path=None, **params):
    body = {'owner_id': OWNER, **params}
    url = '/api/console-v2/' + (path or ('workflows/share' if post else 'workflows'))
    status, _, raw = _http_req(port, 'POST' if post else 'GET',
        url if post else url + '?' + urlencode(body), cookie='tok-peer-v2' if peer else 'tok-owner-v2',
        csrf=csrf if csrf is not None else PEER_CSRF if peer else OWNER_CSRF, body=body if post else None)
    return status, json.loads(raw)


def views(port, peer=False):
    code, body = request(port, peer=peer)
    assert code == 200, body
    return body['drafts']


def test_independent_evidence_and_order_not_delivery_order(site):
    db, port = site
    assert views(port) == []
    session(db, 's1')
    session(db, 's1')
    session(db, 'reused', archive='s1')
    session(db, 'duplicate-bytes', digest=hashlib.sha256(b's1').hexdigest())
    session(db, 'other', project='unrelated')
    session(db, 'third-party', recipient=PEER)
    session(db, 'tied', lines=(2, 2))
    session(db, 'unverified', reason='agent_explicit_report')
    session(db, 'bad', lines=(0, 1))
    assert views(port) == []
    # Reversed impression order does not change the order of proof.
    session(db, 's2', order=STEPS[::-1], lines=(9, 4))
    draft, = views(port)
    assert draft['project'] == PROJECT and draft['sessions'] == 2
    assert draft['steps'] == ['核对行数', '回读并核对总额']
    assert draft['skill'].startswith('---\nname: ') and '停止' in draft['skill']
    assert [step['note_id'] for step in draft['sources']] == list(STEPS)
    assert '私有背景' not in str(draft) and 'archive_id' not in str(draft)
    assert db.execute("SELECT count(*) FROM workflow_shares").fetchone()[0] == 0
    session(db, 'contradictory-order', lines=(4, 1))
    assert views(port) == []


def test_expiry_edits_failures_and_private_scope_invalidate_a_workflow(site):
    db, port = site
    for sid in ('a', 'b'):
        session(db, sid)
    assert len(views(port)) == 1
    for field, invalid, valid in [
        ('valid_until', "now()-interval '1 day'", "NULL"),
        ('status', "'contested'", "'active'"),
        ('scope', """'{"project":"isolated-handbook","repo":"elsewhere"}'""", """'{"project":"isolated-handbook"}'"""),
        ('evidence', """'[{"library":"shared_public"}]'""", "'[]'"),
    ]:
        db.execute(f"UPDATE experience_notes SET {field}={invalid} WHERE id=%s", (STEPS[0],))
        assert views(port) == [], field
        db.execute(f"UPDATE experience_notes SET {field}={valid} WHERE id=%s", (STEPS[0],))
    assert len(views(port)) == 1
    db.execute("""INSERT INTO experience_events(event_id,owner_id,actor_id,request_id,action,note_id,after_json)
        VALUES ('wf-edit',%s,%s,'wf-update','update',%s,'{}')""", (OWNER, OWNER, STEPS[0]))
    assert views(port) == []
    for sid in ('c', 'd'):
        session(db, sid)
    assert len(views(port)) == 1
    session(db, 'failed', order=STEPS[:1], reason='user_reported_failure', outcome='failure')
    assert views(port) == []


def test_named_share_requires_confirmation_live_grant_and_unchanged_sources(site):
    db, port = site
    for sid in ('private-1', 'private-2'):
        session(db, sid)
    draft, = views(port)
    code, resp = request(port)
    assert code == 200 and [x['id'] for x in resp['audience']] == [PEER]
    grant = resp['audience'][0]['revision']
    params = dict(draft_id=draft['id'], viewer_id=PEER, grant_revision=grant, confirmed=True,
                  active=True, revision=0)
    assert views(port, peer=True) == []
    for bad in [{'peer': True}, {'inspect': '1'}, {'csrf': ''}, {'confirmed': 'true'},
                {'viewer_id': 'stranger'}, {'grant_revision': 999}, {'steps': ['override']},
                {'active': '1'}, {'draft_id': 'a'*64}]:
        assert request(port, post=True, **{**params, **bad})[0] in (400, 403, 409)
    assert views(port, peer=True) == []
    assert request(port, post=True, **params)[0] == 200
    shared, = views(port, peer=True)
    assert shared['steps'] == draft['steps']
    assert not {'sources', 'sessions', 'shares'} & shared.keys()
    for term in ('private-1', 'check-lines', '私有背景'):
        assert term not in str(shared)
    assert request(port, post=True, **{**params, 'active': False})[0] == 409
    assert request(port, post=True, **{**params, 'active': False, 'revision': 1})[0] == 200
    assert views(port, peer=True) == []
    assert request(port, post=True, **{**params, 'revision': 2})[0] == 200
    assert len(views(port, peer=True)) == 1
    db.execute("UPDATE experience_notes SET revision=revision+1, reusable_experience='有变动' WHERE id=%s",
               (STEPS[1],))
    assert views(port, peer=True) == []
    assert request(port, post=True, **params)[0] == 409


def test_revoked_or_recreated_grant_cannot_resurrect_a_share(site):
    db, port = site
    session(db, 's1')
    session(db, 's2')
    draft, = views(port)
    rev = request(port)[1]['audience'][0]['revision']
    args = dict(draft_id=draft['id'], viewer_id=PEER, grant_revision=rev, confirmed=True, active=True, revision=0)
    assert request(port, post=True, **args)[0] == 200
    for i, enabled in enumerate((False, True)):
        st, result = request(port, post=True, path='control/action', action='set_grant',
                             viewer_id=PEER, revision=rev+i, history_read=True, experience_read=enabled)
        assert st == 200, result
        if not enabled:
            assert request(port, peer=True)[0] == 403
    assert views(port, peer=True) == []


def test_sensitive_and_untrusted_steps_do_not_generate_skill_text(site):
    db, port = site
    session(db, 's1')
    session(db, 's2')
    for text in ('复制 /home/example/private.db', '发送给 user@example.test', '读入 token=private-test',
                 '读取 C:\\Users\\Example\\private.txt', '核对\n---\nname: edited', '看 https://example.test/a'):
        db.execute("UPDATE experience_notes SET reusable_experience=%s WHERE id=%s", (text, STEPS[0]))
        assert views(port) == []
