"""Observed failures, delivery state and explicit owner-scoped links to existing pitfalls."""
import json

from evolvmem.experience_v2.pitfall_trigger import BINDABLE_NOTE_FILTER, has_bound_project, project_requirements
from evolvmem.pitfall_hook import EVENT_KEY_RE
from .common import V2ApiError, iso, open_exp_pg, resolve_actor_and_library


def latest_events(conn, owner):
    rows = conn.execute("""
        SELECT e.observed_at,e.project,e.session_id,split_part(e.signature,'-',2),
               i.delivery_state,n.id,n.problem,e.event_key,right(e.signature,12)
        FROM experience_pitfall_events e
        LEFT JOIN retrieval_impressions i ON i.delivery_id=e.delivery_id
            AND i.recipient_id=e.owner_id AND i.session_id=e.session_id AND i.channel='instant-trigger'
        LEFT JOIN experience_notes n ON n.id=i.item_uid AND n.owner_id=e.owner_id
            AND n.owner_id=i.owner_id AND n.deleted_at IS NULL
        WHERE e.owner_id=%s ORDER BY e.observed_at DESC,e.event_key DESC LIMIT 30
        """, (owner,)).fetchall()
    return [dict(time=iso(stamp), project=project, session=session, kind=kind,
                 state=state or 'silent', note_id=note_id, problem=problem,
                 event_key=event_key, fingerprint=fingerprint)
            for stamp, project, session, kind, state, note_id, problem, event_key, fingerprint in rows]


def _save_binding(db, group, evidence, saved, params):
    owner, project, _ = group
    target, version, expected = (params[k] for k in ('note_id', 'note_revision', 'expected_revision'))
    if params['confirmed'] is not True or type(expected) is not int or expected < 0:
        raise V2ApiError('pitfall_binding_invalid')
    if target is None:
        if version is not None:
            raise V2ApiError('pitfall_binding_invalid')
    else:
        if not isinstance(target, str) or not 1 <= len(target) <= 256 or type(version) is not int or version < 1:
            raise V2ApiError('pitfall_binding_invalid')
        eligible = db.execute(f'''SELECT scope FROM experience_notes WHERE id=%s AND revision=%s
            AND {BINDABLE_NOTE_FILTER} FOR SHARE''', (target, version, [owner], project, project)).fetchone()
        if not eligible or project_requirements(eligible[0], project) is None:
            raise V2ApiError('pitfall_note_changed', 409)

    current_id, current_version, revision, old_session, old_key = saved
    same = (target, version) == (current_id, current_version)
    replay = same and expected == revision - 1 and evidence == (old_session, old_key)
    if expected != revision and not replay:
        raise V2ApiError('pitfall_binding_changed', 409)
    if same:
        return current_id, current_version, revision
    revision += 1
    db.execute('''INSERT INTO experience_pitfall_bindings
        (owner_id,project,signature,note_id,note_revision,session_id,event_key,revision)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (owner_id,project,signature)
        DO UPDATE SET note_id=excluded.note_id,note_revision=excluded.note_revision,
        session_id=excluded.session_id,event_key=excluded.event_key,revision=excluded.revision,
        updated_at=clock_timestamp()''', (*group, target, version, *evidence, revision))
    return target, version, revision


def binding_request(console, session, params, *, update=False):
    _, owner, _, _, _ = resolve_actor_and_library(console, session, params.get('owner_id'),
        need_experience=True, require_write=True, inspect=params.get('inspect') == '1')
    allowed = {'owner_id', 'session_id', 'event_key', 'inspect'}
    if update:
        required = {'confirmed', 'expected_revision', 'note_id', 'note_revision'}
        if not required.issubset(params):
            raise V2ApiError('pitfall_binding_invalid')
        allowed |= required
    session_id, key = params.get('session_id'), params.get('event_key')
    if (params.keys() - allowed or not isinstance(key, str) or not EVENT_KEY_RE.fullmatch(key)
            or not isinstance(session_id, str) or not 1 <= len(session_id) <= 128):
        raise V2ApiError('pitfall_binding_invalid')
    with open_exp_pg() as (_, db), db.transaction():
        event = db.execute('''SELECT project, signature FROM experience_pitfall_events
            WHERE owner_id=%s AND session_id=%s AND event_key=%s FOR SHARE''',
            (owner, session_id, key)).fetchone()
        if not event:
            raise V2ApiError('pitfall_event_not_found', 404)
        project, signature = event
        if not has_bound_project(project):
            raise V2ApiError('pitfall_project_required', 409)
        group = (owner, project, signature)
        if update:
            db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                       ('pitfall-binding:' + json.dumps(group, ensure_ascii=False),))
        saved = db.execute('''SELECT note_id,note_revision,revision,session_id,event_key
            FROM experience_pitfall_bindings WHERE owner_id=%s AND project=%s AND signature=%s''',
            group).fetchone() or (None, None, 0, None, None)
        if update:
            current_id, current_version, revision = _save_binding(db, group, (session_id, key), saved, params)
        else:
            current_id, current_version, revision = saved[:3]
        rows = db.execute(f'''SELECT id,revision,problem,solution,reusable_experience,origin='manual',scope
            FROM experience_notes WHERE {BINDABLE_NOTE_FILTER} ORDER BY problem,id''',
            ([owner], project, project)).fetchall()
        fields = ('id', 'revision', 'problem', 'solution', 'reusable_experience', 'manual')
        choices = []
        for row in rows:
            requirements = project_requirements(row[-1], project)
            if requirements is not None:
                choice = dict(zip(fields, row[:-1]))
                choice['requirements'] = [dict(key=k, value=v) for k, v in requirements]
                choices.append(choice)
        return {'ok': True, 'binding': dict(
            project=project, session_id=session_id, event_key=key, fingerprint=signature[-12:],
            note_id=current_id, note_revision=current_version, revision=revision,
            choices=choices)}
