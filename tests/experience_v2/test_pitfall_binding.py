"""A person can connect a real failure to an existing pitfall without rewriting past deliveries."""
from concurrent.futures import ThreadPoolExecutor
import json
import time
from urllib.parse import urlencode

import psycopg

from evolvmem.experience_v2.pitfall_trigger import recall_pitfall
from evolvmem.pitfall_hook import error_signature
from tests.stage5.test_web_console_v2_full_chain import OWNER_CSRF, PEER_CSRF, _http_req, v2_live_server


def test_confirmed_scoped_link_tracks_the_reviewed_version_and_can_be_removed(v2_live_server):
    site = v2_live_server
    owner = 'admin_owner'
    key = 'a' * 64
    sig = error_signature("ModuleNotFoundError: No module named 'tomlkit'")
    evidence = dict(owner_id=owner, session_id='first', event_key=key)

    def request(method='GET', *, cookie='tok-owner-v2', csrf=OWNER_CSRF, **fields):
        payload = {**evidence, **fields}
        url = '/api/console-v2/pitfall-binding'
        if method == 'GET':
            url += '?' + urlencode(payload)
        status, _, raw = _http_req(site['port'], method, url, cookie=cookie, csrf=csrf,
                                   body=payload if method == 'POST' else None)
        return status, json.loads(raw)

    with psycopg.connect(site['dsn'], options=f"-c search_path={site['schema']},public", autocommit=True) as db:
        def observe(letter, *, project='billing', os_name='linux', authorized=None):
            return recall_pitfall(db, owner_id=owner, authorized_owner_ids=authorized or [owner],
                project=project, constraints={'os':os_name}, session_id='first' if letter=='a' else 'next',
                signature=sig, event_key=letter*64, deadline=time.monotonic()+1.8, agent_client='codex', model='')

        for nid, user, project, status in [('known',owner,'billing','active'),('old',owner,'billing','dormant'),
                ('foreign','peer','billing','active'),('elsewhere',owner,'other','active')]:
            db.execute("""INSERT INTO experience_notes(id,owner_id,category,kind,problem,solution,
                reusable_experience,scope,status) VALUES(%s,%s,'数据经验','pitfall','解析账单失败',
                '按照锁定版本安装解析依赖','从同项目锁文件安装',%s::jsonb,%s)""",
                (nid,user,json.dumps(dict(project=project,os='Linux')),status))
        db.execute("""INSERT INTO experience_notes(id,owner_id,category,kind,origin,problem,solution,
            reusable_experience,status) VALUES ('handwritten',%s,'数据经验',NULL,'manual','手工记录的账单校验',
            '按依赖锁安装','校验账单前核对环境','active'),('my-habit',%s,'业务经验','habit','manual',
            '导出格式','导出表格','习惯规则','active')""", (owner, owner))
        for nid, scope in [('nested',{'constraints':{'project':'other'}}),('case-alias',{'Project':'other'}),
                           ('chinese-alias',{'项目':'other'})]:
            db.execute("""INSERT INTO experience_notes(id,owner_id,category,kind,problem,solution,
                reusable_experience,scope) VALUES (%s,%s,'数据经验','pitfall','异项目','按规则处理',
                '其他地区',%s::jsonb)""", (nid, owner, json.dumps(scope)))
        assert observe('a')['results'] == []
        assert observe('9',project='__unbound__')['results'] == []
        assert request(session_id='next',event_key='9'*64)[0] == 409
        status, read = request()
        assert status == 200, read
        initial = read['binding']
        assert initial['revision'] == 0 and initial['note_id'] is None and initial['fingerprint'] == sig[-12:]
        available = {c['id']: c for c in initial['choices']}
        assert not {'old','foreign','elsewhere','my-habit','nested','case-alias','chinese-alias'} & available.keys()
        assert {'key':'os','value':'Linux'} in available['known']['requirements']
        assert available['handwritten']['manual'] is True
        assert available['known']['solution'] == '按照锁定版本安装解析依赖'
        fields = dict(confirmed=True,expected_revision=0,note_id='known',note_revision=1)
        for method, opts, expected in [
            ('GET',dict(inspect='1'),403),('GET',dict(cookie='tok-peer-v2',csrf=PEER_CSRF),403),
            ('GET',dict(event_key='f'*64),404),('POST',{**fields,'csrf':''},403),
            ('POST',{**fields,'inspect':True},403),('POST',{**fields,'inspect':1},403),
            ('POST',{**fields,'inspect':'true'},403),('GET',dict(inspect='true'),403),
            ('POST',{**fields,'confirmed':False},400),('POST',{**fields,'signature':sig},400),
            ('POST',{**fields,'note_id':'foreign'},409),('POST',{**fields,'note_id':'elsewhere'},409),
            ('POST',{**fields,'note_id':'nested'},409),('POST',{**fields,'note_id':'case-alias'},409),
            ('POST',{**fields,'note_revision':5},409)]:
            assert request(method, **opts)[0] == expected
        with ThreadPoolExecutor(max_workers=2) as pool:
            writes = list(pool.map(lambda _: request('POST', **fields), range(2)))
        assert all(st == 200 and r['binding']['revision'] == 1 for st,r in writes), writes
        assert db.execute('SELECT count(*) FROM retrieval_impressions WHERE item_uid=%s',('known',)).fetchone() == (0,)
        assert observe('a')['results'] == [] and observe('b',os_name='windows')['results'] == []
        assert observe('c',project='other')['results'] == [] and observe('d',authorized=['peer'])['results'] == []
        assert [n['id'] for n in observe('e')['results']] == ['known']
        db.execute("UPDATE experience_notes SET revision=2,solution='重装依赖' WHERE id='known'")
        assert observe('f')['results'] == []
        assert request('POST', **{**fields, 'expected_revision':1})[0] == 409
        clear = {**fields, 'note_id':None, 'note_revision':None, 'expected_revision':1}
        assert request('POST', **clear)[1]['binding']['revision'] == 2
        assert request('POST', **fields)[0] == 409
        assert request()[1]['binding']['note_id'] is None and observe('0')['results'] == []
        assert db.execute("SELECT revision,scope->>'error_signature' FROM experience_notes WHERE id='known'").fetchone() == (2,None)
        manual = {**fields, 'note_id':'handwritten', 'expected_revision':2}
        assert request('POST', **manual)[1]['binding']['revision'] == 3
        assert [n['id'] for n in observe('7')['results']] == ['handwritten']
        assert observe('8',project='elsewhere')['results'] == []
        assert db.execute("SELECT kind FROM experience_notes WHERE id='handwritten'").fetchone() == (None,)
