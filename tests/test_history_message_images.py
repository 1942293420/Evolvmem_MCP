import base64
import hashlib
import io
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from evolvmem.archive_storage import ArchiveStorage
from evolvmem.config import Config


PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a6wAAAABJRU5ErkJggg==')
GIF = base64.b64decode('R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def item(mime, data):
    return {'type': 'input_image', 'image_url': 'data:' + mime + ';base64,' + base64.b64encode(data).decode()}


def text(value):
    return {'type': 'input_text', 'text': value}


def sample(parts=None):
    return parts or [text('check this'), text('<image name="same.png" path="a.png">'), item('image/png', PNG),
                     text('</image>'), text('<image name="same.png" path="b.png">'), item('image/gif', GIF), text('</image>')]


def native(parts, sid='native-a', *, duplicate=False):
    row = {'type': 'response_item', 'timestamp': '2026-11-17T05:00:00Z',
           'payload': {'type': 'message', 'role': 'user', 'content': parts}}
    rows = [{'type': 'session_meta', 'payload': {'id': sid}}, row]
    if duplicate:
        rows += [row]
    return b''.join((json.dumps(r) + '\n').encode() for r in rows)


def test_message_descriptors_preserve_each_image_ordinal_without_paths_or_data():
    from evolvmem.history_pg.history_images import codex_image_descriptors, public_attachments
    parts = sample()
    desc = codex_image_descriptors(parts, source_line=2)
    assert [d['name'] for d in desc] == ['same.png', 'same.png']
    assert [d['sha256'] for d in desc] == [sha(PNG), sha(GIF)]
    assert all(d['source_line'] == 2 for d in desc)
    assert 'base64' not in json.dumps(desc)
    m = {'ordinal': 17, 'role': 'user', 'content': 'check this', 'attachments': desc}
    visible = public_attachments(m, owner_id='other', block_id='a', revision='r', archives=[8], inspect=True)
    assert [d['status'] for d in visible] == ['recovered', 'recovered']
    assert len({d['url'] for d in visible}) == 2
    for i, d in enumerate(visible):
        url = urlsplit(d['url'])
        assert (url.netloc, url.path) == ('', '/api/console-v2/history/image')
        query = parse_qs(url.query)
        assert {k:v[0] for k,v in query.items() if k!='revision'} == {
            'owner_id':'other','block_id':'a','ordinal':'17','index':str(i),'inspect':'1'}
        assert len(query['revision'][0]) == 64
        assert 'source_line' not in d and 'sha256' not in d


def test_reference_remote_path_active_format_and_malformed_data_are_never_opened():
    from evolvmem.history_pg.history_images import codex_image_descriptors, public_attachments
    parts = [text('<image name=[Image #1] path="C:/private/secret.png"></image>'),
             {'type':'input_image', 'image_url':'https://outside.invalid/photo.png'},
             item('image/svg+xml', b'<svg/>'), item('image/png', b'not an image'),
             {'type':'input_image','image_url':'data:image/png;base64,!!!!'}]
    desc = codex_image_descriptors(parts, source_line=2)
    assert [d['status'] for d in desc] == ['missing','unsupported','invalid','invalid']
    m = {'ordinal': 1, 'role':'user','content':'', 'attachments':desc}
    pub = public_attachments(m, owner_id='o', block_id='b', revision='h', archives=[3], inspect=False)
    assert all('url' not in d for d in pub)
    assert all(v not in json.dumps(pub) for v in ('outside', 'secret', 'base64'))
    only = codex_image_descriptors([parts[0]], source_line=2)
    assert [(d['name'], d['status']) for d in only] == [('Image #1','missing')]


def test_unindexed_historical_tags_can_be_resolved_and_legacy_missing_is_explicit():
    from evolvmem.history_pg.history_images import public_attachments
    m = {'ordinal': 0, 'role':'user', 'content':'<image name=[Image #1] path="/private/x.png"></image>', 'attachments':[]}
    kw = dict(owner_id='o', block_id='b', revision='old', archives=[3], inspect=False)
    pub = public_attachments(m, **kw)
    assert len(pub) == 1 and pub[0]['status'] == 'archived' and pub[0]['url']
    first = pub[0]['url']
    assert first != public_attachments(m, **{**kw, 'revision':'another'})[0]['url']
    assert first != public_attachments({**m, 'content': 'edited\n' + m['content']}, **kw)[0]['url']
    assert first != public_attachments({**m, 'archive_id':222}, **kw)[0]['url']
    assert public_attachments({**m, 'archive_id':222}, **{**kw, 'archives':[]})[0]['status'] == 'archived'
    m['attachments'] = [{'status':'reference_not_recovered', 'source_ref':'/private/x.png'}]
    pub = public_attachments(m, **kw)
    assert pub[0]['status'] == 'missing' and 'url' not in pub[0]
    assert public_attachments({**m, 'role':'assistant'}, **kw) == []


def test_explicit_source_line_and_image_digest_survive_mirror_timestamp_difference(tmp_path):
    from evolvmem.history_pg.history_image_sources import archive_image
    from evolvmem.history_pg.history_images import codex_image_descriptors
    parts = sample()
    source, directory, cas, _ = archive_at(tmp_path, native(parts))
    args = dict(source=source, data_dir=directory, cas_root=cas, namespace='owner', session_id='native-a',
                content='\n'.join(p['text'] for p in parts if 'text' in p), recorded_at='2026-11-17T05:00:00.005Z')
    assert archive_image(**args, index=0, descriptor=codex_image_descriptors(parts, source_line=2)[0]) == ('image/png', PNG)


def test_markup_in_prose_or_code_is_not_an_attachment():
    from evolvmem.history_pg.history_images import codex_image_descriptors, public_attachments
    for body in ('Example: <image name="fake"></image>', '~~~html\n<image name="fake" path="x.png"></image>\n~~~',
                 'The example is\n<image name="fake"></image>\nand has more instructions.'):
        assert codex_image_descriptors([text(body)], source_line=1) == []
        assert public_attachments({'role':'user', 'ordinal':1, 'content':body, 'attachments':[]},
                                  owner_id='a', block_id='b', revision='r', archives=[2]) == []


def archive_at(tmp_path, raw, *, encrypted=False):
    from evolvmem.history_pg.history_image_sources import ArchiveSource
    data_root = tmp_path / 'data'
    cas = tmp_path / 'cas'
    data_root.mkdir(exist_ok=True)
    cas.mkdir(exist_ok=True)
    if encrypted:
        (data_root / 'archive.key').write_bytes(b'x' * 32)
        config = Config(data_dir=data_root, apply_environment=False)
        config.context_archive_min_free_mb = 0
        envelope = json.dumps({'session_id':'native-a', 'transcript': raw.decode()})
        blob, manifest = ArchiveStorage(config, b'x' * 32).pack(envelope)
        directory = data_root/'session_archives'
        directory.mkdir(exist_ok=True)
        path = directory/(sha(envelope.encode())+'.bin')
        path.write_bytes(blob)
        source = ArchiveSource(3, str(path.relative_to(data_root)), sha(envelope.encode()), sha(blob),
                               manifest['sha256'], manifest['size'])
    else:
        directory = cas/sha(raw)[:2]/sha(raw)[2:4]
        directory.mkdir(parents=True, exist_ok=True)
        path = directory/(sha(raw)+'.jsonl')
        path.write_bytes(raw)
        source = ArchiveSource(3, str(path), sha(raw), sha(raw), sha(raw), len(raw))
    return source, data_root, cas, path


@pytest.mark.parametrize('encrypted', [False,True])
def test_hash_verified_plain_and_chunk_manifest_native_images_and_caching(tmp_path, encrypted):
    from evolvmem.history_pg import history_image_sources as src
    from evolvmem.history_pg.history_images import codex_image_descriptors
    parts = sample()
    raw = native(parts)
    source, directory, cas, path = archive_at(tmp_path, raw, encrypted=encrypted)
    text_value = '\n'.join(p['text'] for p in parts if 'text' in p)
    args = dict(source=source, data_dir=directory, cas_root=cas, namespace='owner-a', session_id='native-a',
                content=text_value, recorded_at='2026-11-17T05:00:00Z')
    desc = codex_image_descriptors(parts, source_line=2)
    before = src._cached_index.cache_info().misses
    assert src.archive_image(**args, index=0, descriptor=desc[0]) == ('image/png', PNG)
    assert src.archive_image(**args, index=1, descriptor=desc[1]) == ('image/gif', GIF)
    assert src.archive_image(**args, index=0, descriptor={'status':'archived'}) == ('image/png', PNG)
    assert src._cached_index.cache_info().misses == before + 1
    with pytest.raises(src.ImageUnavailable):
        src.archive_image(**{**args,'session_id':'other'}, index=0, descriptor=desc[0])
    with pytest.raises(src.ImageUnavailable):
        src.archive_image(**{**args,'content':'different'}, index=0, descriptor=desc[0])
    with pytest.raises(src.ImageUnavailable):
        src.archive_image(**args, index=1, descriptor=desc[0])
    path.write_bytes(path.read_bytes()[:-1] + b'!')
    with pytest.raises(src.ImageUnavailable):
        src.archive_image(**args, index=0, descriptor=desc[0])


def test_legacy_local_reference_cannot_select_another_message_and_paths_must_be_owned(tmp_path):
    from dataclasses import replace
    from evolvmem.history_pg import history_image_sources as src
    parts = sample()
    raw = native(parts, duplicate=True)
    source, directory, cas, path = archive_at(tmp_path,raw)
    args = dict(source=source, data_dir=directory, cas_root=cas, namespace='owner', session_id='native-a',
                content='\n'.join(p['text'] for p in parts if 'text' in p), recorded_at='2026-11-17T05:00:00Z',
                index=0, descriptor={'status':'archived'})
    with pytest.raises(src.ImageUnavailable):
        src.archive_image(**args)
    outside = tmp_path/'other.jsonl'
    outside.write_bytes(raw)
    for changed in (replace(source, path=str(outside)), replace(source, path='../other.jsonl'), replace(source, sha256='0'*64)):
        with pytest.raises(src.ImageUnavailable):
            src.archive_image(**{**args,'source':changed})


def test_a_fork_cannot_replay_parent_or_agent_image_bytes(tmp_path):
    from evolvmem.history_pg import history_image_sources as src
    parts = sample()
    example = json.loads(native(parts).splitlines()[1])
    own = sample([text('new question'), item('image/gif', GIF)])
    own_row = {**example, 'payload':{**example['payload'], 'content':own}}
    head = {'type':'session_meta', 'payload':{'id':'fork', 'forked_from_id':'parent'}}
    parent = {'type':'session_meta','payload':{'id':'parent'}}
    resume = {'type':'event_msg','payload':{'type':'thread_settings_applied','thread_id':'fork'}}
    def setup(header):
        raw = b''.join((json.dumps(r)+'\n').encode() for r in [header,parent,example,resume,own_row])
        source, data, cas, _ = archive_at(tmp_path, raw)
        return dict(source=source,data_dir=data,cas_root=cas,namespace='owner',session_id='fork',
                    recorded_at=example['timestamp'],index=0,descriptor={'status':'archived'})
    args = setup(head)
    assert src.archive_image(**args,content='new question') == ('image/gif',GIF)
    with pytest.raises(src.ImageUnavailable):
        src.archive_image(**args,content='\n'.join(p['text'] for p in parts if 'text' in p))
    args = setup({'type':'session_meta','payload':{**head['payload'],'parent_thread_id':'parent'}})
    with pytest.raises(src.ImageUnavailable):
        src.archive_image(**args,content='new question')


def test_older_message_snapshot_is_scoped_to_visible_library_block_revision_and_inspection(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import contextmanager
    from evolvmem.history_pg.history_images import public_attachments
    from evolvmem.web_v2.api_history_images import handle_history_image
    from evolvmem.web_v2.common import V2ApiError

    parts = sample()
    source, data_dir, cas, _ = archive_at(tmp_path, native(parts))
    db = sqlite3.connect(':memory:')
    db.executescript("""
        ATTACH ':memory:' AS em_history; ATTACH ':memory:' AS em_runtime;
        CREATE TABLE em_history.blocks(block_id,block_sha256,source_archive_ids,native_session_id,
            native_device_id,device_id,kind,adapter);
        CREATE TABLE em_history.messages(block_id,ordinal,role,content,recorded_at,attachments,archive_id);
        CREATE TABLE em_history.management_trash(kind,project,key);
        CREATE TABLE em_history.block_projects(block_id,project);
        CREATE TABLE em_history.candidate_meta(key,value);
        CREATE TABLE em_history.sources(archive_id,block_id,native_session_id,native_device_id);
        CREATE TABLE em_runtime.session_archives(id,payload_path,payload_sha256,adapter,state,device_id);
        CREATE TABLE em_runtime.session_archive_storage(archive_id,manifest_sha256,content_sha256,logical_bytes);
        CREATE TABLE em_runtime.lan_session_uploads(archive_id,device_id,session_id,sha256,attribution_reason);
        CREATE TABLE em_runtime.archive_source_exclusions(archive_id);
        INSERT INTO em_history.blocks VALUES ('b','rev','[9]','native-a','win','win','live_session','codex');
        INSERT INTO em_history.block_projects VALUES ('b','project');
        INSERT INTO em_history.candidate_meta VALUES ('workspace_projection:v1:folder:b','workspace-a');
    """)
    row = dict(ordinal=1, role='user', recorded_at='2026-11-17T05:00:00Z', archive_id=3,
               content='\n'.join(p['text'] for p in parts if 'text' in p), attachments=[])
    db.execute("INSERT INTO em_history.messages VALUES ('b',1,'user',?,'2026-11-17T05:00:00Z','[]',3)", (row['content'],))
    db.execute("INSERT INTO em_runtime.session_archives VALUES (3,?,?,'codex','available','win')", (source.path,source.sha256))
    db.execute("INSERT INTO em_runtime.session_archive_storage VALUES (3,?,?,?)", (source.sha256,source.sha256,source.logical_bytes))
    db.execute("INSERT INTO em_runtime.lan_session_uploads VALUES (3,'win','native-a',?,'')", (source.sha256,))

    class Connection:
        def execute(self, sql, args=()):
            return db.execute(sql.replace('%s','?'), args)

    class Config:
        cas_root = cas
        def resolve_user_history_db(self, owner_id):
            assert owner_id == 'a'
            return 'history_a'
        @contextmanager
        def connect(self, dbname, *, role_kind):
            assert (dbname, role_kind) == ('history_a', 'reader')
            yield Connection()

    class Console:
        grant = True
        def dispatch(self, method, path, params, session):
            assert (method, path, session) == ('GET','/me','reader-session')
            return 200, 'application/json', {'current_user':{'id':'reader'},'libraries':[
                {'id':'a', 'can_read_history':self.grant and params.get('inspect') == '1'}]}

    console = Console()
    visible = public_attachments(row, owner_id='a', block_id='b', revision='rev', archives=[9], inspect=True)
    query = {k:v[0] for k,v in parse_qs(urlsplit(visible[1]['url']).query).items()}
    def read(changes=None):
        return handle_history_image(console, 'reader-session', {**query, **(changes or {})}, pg_config=Config(), data_dir=data_dir)
    assert read() == ('image/gif', GIF)
    # Exercise the actual binary HTTP path as well as its database service.
    from threading import RLock
    from types import SimpleNamespace
    from urllib.parse import urlparse
    from evolvmem.web_v2 import api_history_images, http_router
    class Handler:
        command = 'GET'
        def __init__(self):
            self.wfile, self.headers = io.BytesIO(), {}
        def send_response(self, status):
            self.status = status
        def send_header(self, key, value):
            self.headers[key] = value
        def end_headers(self):
            pass
        def _send_json(self, payload, status):
            self.status = status
            self.wfile.write(json.dumps(payload).encode())
    monkeypatch.setattr(api_history_images, 'load_pg_history_config', Config)
    monkeypatch.setenv('EVOLVMEM_DATA_DIR', str(data_dir))
    def http(sess):
        h = Handler()
        assert http_router.handle_web_v2_request(h, parsed=urlparse(visible[1]['url']),
            policy=SimpleNamespace(console_enabled=True), auth=SimpleNamespace(enabled=True, session=lambda _:sess),
            auth_lock=RLock(), ensure_control_plane_ready=lambda:console)
        return h
    assert http(None).status == 401
    h = http('reader-session')
    assert (h.status, h.wfile.getvalue()) == (200, GIF)
    assert h.headers['Content-Type'] == 'image/gif' and h.headers['Cache-Control'] == 'no-store'
    assert h.headers['Cross-Origin-Resource-Policy'] == 'same-origin'
    assert h.headers['X-Content-Type-Options'] == 'nosniff'
    for change in ({'inspect':'0'},{'owner_id':'z'},{'revision':'0'*64},{'ordinal':'88'},{'index':'8'},{'path':str(data_dir)}):
        with pytest.raises(V2ApiError):
            read(change)
    for k, p, identifier in [('block','','b'), ('project','project','project'), ('project_block','project','b'),
                             ('workspace','workspace-a','workspace-a')]:
        db.execute('INSERT INTO em_history.management_trash VALUES (?,?,?)', (k,p,identifier))
        with pytest.raises(V2ApiError):
            read()
        db.execute('DELETE FROM em_history.management_trash')
    db.execute("UPDATE em_history.blocks SET block_sha256='new'")
    with pytest.raises(V2ApiError):
        read()
    db.execute("UPDATE em_history.blocks SET block_sha256='rev'")
    db.execute("UPDATE em_runtime.lan_session_uploads SET session_id='foreign'")
    with pytest.raises(V2ApiError):
        read()
    db.execute("UPDATE em_runtime.lan_session_uploads SET session_id='native-a'")
    db.execute("UPDATE em_runtime.session_archives SET state='purged'")
    with pytest.raises(V2ApiError):
        read()
    console.grant = False
    with pytest.raises(V2ApiError) as err:
        read()
    assert err.value.status == 403
    db.close()
