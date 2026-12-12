import json
import hashlib

import pytest

from evolvmem.history_pg.live_history_sync import _extract_timed_messages
from evolvmem.history_pg.workspace_index import extract_workspace_metadata


def record(kind, **payload):
    return {'type': kind, 'timestamp': '2026-11-18T10:00:01Z', 'payload': payload}


def header(sid, cwd='/work/current', **extra):
    return record('session_meta', id=sid, cwd=cwd, **extra)


def request(text):
    return record('response_item', type='message', role='user', content=[{'type': 'input_text', 'text': text}])


def transcript(*rows):
    return ('\n'.join(map(json.dumps, rows)) + '\n').encode()


def test_paginated_fork_uses_own_messages_even_when_parent_ordinal_exceeds_file_length():
    raw = transcript(header('child', source='vscode', forked_from_id='parent',
                            forked_from_ordinal_exclusive=7190,
                            history_base={'thread_id': 'parent', 'end_ordinal_exclusive': 7190}),
                     record('event_msg', type='thread_settings_applied', thread_id='child'), request('local request'))
    meta = extract_workspace_metadata(raw, 'codex', 'child')
    assert (meta.get('thread_kind'), meta.get('parent_session_id'), meta.get('fork_parent_ordinal_exclusive')) == ('fork', 'parent', 7190)
    assert meta['reason'] == 'verified'
    messages, details = _extract_timed_messages(raw, 'child', 'codex-jsonl')
    assert [m['content'] for m in messages] == ['local request']
    assert details.get('thread_kind') == 'fork'


def test_embedded_parent_metadata_and_dialogue_are_only_lineage():
    raw = transcript(header('child', forked_from_id='parent'), header('parent', '/work/parent'),
                     request('parent-only needle'),
                     record('turn_context', cwd='/work/parent'),
                     record('event_msg', type='thread_settings_applied', thread_id='child'),
                     record('turn_context', cwd='/work/current'), request('first child turn'))
    meta = extract_workspace_metadata(raw, 'codex', 'child')
    assert (meta['workspace_path'], meta['reason'], meta['native_ids']) == ('/work/current', 'verified', ['child'])
    messages, _ = _extract_timed_messages(raw, 'child', 'codex-jsonl')
    assert [m['content'] for m in messages] == ['first child turn']
    assert extract_workspace_metadata(raw, 'codex', 'parent')['reason'] == 'session_mismatch'


@pytest.mark.parametrize('source', [{'subagent': {'other': 'guardian'}}, {'subagent': {'thread_spawn': {'parent_thread_id': 'parent'}}}])
def test_agents_with_or_without_fork_reference_do_not_become_user_branches(source):
    raw = transcript(header('agent', source=source, forked_from_id='parent', parent_thread_id='parent'),
                     header('parent'), request('copied personal request'))
    meta = extract_workspace_metadata(raw, 'codex', 'agent')
    assert (meta.get('thread_kind'), meta['reason'], meta['native_ids']) == ('subagent', 'subagent_session', ['agent'])
    assert _extract_timed_messages(raw, 'agent', 'codex-jsonl')[0] == []


def test_unrelated_header_and_envelope_cannot_rebind_child():
    raw = transcript(header('child', forked_from_id='parent'), header('unrelated'))
    assert extract_workspace_metadata(raw, 'codex', 'child')['reason'] == 'session_mismatch'
    good = transcript(header('child', forked_from_id='parent'), header('parent'))
    wrong = json.dumps({'session_id': 'parent', 'source': {'session_id': 'child'}, 'transcript': good.decode()})
    assert extract_workspace_metadata(wrong.encode(), 'codex')['reason'] == 'session_mismatch'


def test_large_plain_cas_validates_bytes_while_skipping_large_nonmetadata(tmp_path, monkeypatch):
    from evolvmem.history_pg import workspace_index
    raw = transcript(header('child', forked_from_id='parent'), request('x' * (3 * 1024 * 1024)))
    path = tmp_path / 'source.jsonl'
    path.write_bytes(raw)
    archive = dict(id=1, path=str(path), adapter='codex', state='available', sha256=hashlib.sha256(raw).hexdigest())
    monkeypatch.setattr(workspace_index, 'MAX_METADATA_BYTES', 1000)
    meta = workspace_index._archive_metadata(archive, tmp_path, tmp_path, 'owner', 'child')
    assert (meta['reason'], meta.get('parent_session_id')) == ('verified','parent')
    archive['sha256'] = '0' * 64
    assert workspace_index._archive_metadata(archive, tmp_path, tmp_path, 'owner', 'child')['reason'] == 'archive_hash_mismatch'


def test_image_only_branch_message_carries_physical_line_after_embedded_parent():
    picture = {'type': 'input_image', 'image_url': 'data:image/png;base64,iVBORw0KGgo='}
    raw = transcript(header('child', forked_from_id='parent'), header('parent'), request('old question'),
                     record('event_msg', type='thread_settings_applied', thread_id='child'))
    raw += b'\n' + transcript(record('response_item', type='message', role='user', content=[picture]))
    messages, _ = _extract_timed_messages(raw, 'child', 'codex-jsonl')
    assert len(messages) == 1
    assert messages[0].get('attachments', [{}])[0].get('source_line') == 6


def test_legacy_image_event_and_its_response_mirror_keep_the_bitmap_record_time():
    image = 'data:image/png;base64,iVBORw0KGgo='
    event = record('event_msg', type='user_message', message='check', images=[image])
    reply = record('response_item', type='message', role='user', content=[
        {'type': 'input_text', 'text': 'check'}, {'type': 'input_image', 'image_url': image}])
    reply['timestamp'] = '2026-11-18T10:00:02Z'
    for rows, source_line, time in (([event],2,event['timestamp']), ([event,reply],3,reply['timestamp']),
                                    ([reply,event],2,reply['timestamp'])):
        msgs, _ = _extract_timed_messages(transcript(header('p'), *rows), 'p', 'codex-jsonl')
        assert len(msgs) == 1 and msgs[0]['recorded_at'] == time
        assert msgs[0].get('attachments', [{}])[0].get('source_line') == source_line
