"""Owner-approved, version-bound drafts shared only through current experience grants."""
import re

from evolvmem.experience_v2.workflow_drafts import drafts
from evolvmem.web_v2.common import V2ApiError, open_exp_pg, resolve_actor_and_library


def _set_share(db, owner, params, audience, items):
    viewer, draft = params.get('viewer_id'), params.get('draft_id')
    revision, grant = params.get('revision'), params.get('grant_revision')
    if (params.get('confirmed') is not True or type(params.get('active')) is not bool
            or type(revision) is not int or not 0 <= revision < 2**63-1
            or type(grant) is not int or grant <= 0 or not isinstance(viewer, str)
            or not isinstance(draft, str) or not re.fullmatch('[0-9a-f]{64}', draft)):
        raise V2ApiError('workflow_invalid_confirmation')
    if not any(user['id'] == viewer and user['revision'] == grant for user in audience):
        raise V2ApiError('workflow_grant_changed', 403)
    if params['active'] and not any(item['id'] == draft for item in items):
        raise V2ApiError('workflow_preview_changed', 409)
    if revision == 0:
        if not params['active']:
            raise V2ApiError('workflow_share_changed', 409)
        row = db.execute("""INSERT INTO workflow_shares(owner_id,draft_id,viewer_id,grant_revision,revision,active)
            VALUES (%s,%s,%s,%s,1,true) ON CONFLICT DO NOTHING RETURNING revision""",
            (owner, draft, viewer, grant)).fetchone()
    else:
        row = db.execute("""UPDATE workflow_shares
            SET revision=revision+1, grant_revision=%s, active=%s, updated_at=clock_timestamp()
            WHERE owner_id=%s AND draft_id=%s AND viewer_id=%s AND revision=%s RETURNING revision""",
            (grant, params['active'], owner, draft, viewer, revision)).fetchone()
    if row is None:
        raise V2ApiError('workflow_share_changed', 409)
    return {'ok': True, 'revision': row[0], 'active': params['active']}


def workflows_request(console, session, params, *, change=False):
    allowed = {'owner_id', 'inspect'}
    if change:
        allowed.update(('confirmed', 'active', 'revision', 'grant_revision', 'viewer_id', 'draft_id'))
    if set(params) - allowed:
        raise V2ApiError('workflow_invalid_parameters')
    if params.get('inspect') not in (None, '', '0', 0):
        raise V2ApiError('workflow_inspection_forbidden', 403)
    actor, owner, mine, _, _ = resolve_actor_and_library(
        console, session, params.get('owner_id'), need_experience=True, require_write=change)
    status, _, rights = console.dispatch('GET', '/workflow-audience', {}, session)
    if (status != 200 or not isinstance(rights, dict) or owner in ('public', 'shared_public')
            or (not mine and owner not in rights.get('incoming', {}))):
        raise V2ApiError('workflow_access_denied', 403)
    with open_exp_pg() as (_, db):
        if not mine:
            # Never disclose sources, session counts, other grants, or even
            # the existence of a draft without the owner's current approval.
            ids = {row[0] for row in db.execute("""SELECT draft_id FROM workflow_shares
                    WHERE owner_id=%s AND viewer_id=%s AND grant_revision=%s AND active""",
                    (owner, actor['id'], rights['incoming'][owner])).fetchall()}
            items = drafts(db, owner)[0] if ids else []
            shared = [{k: d[k] for k in ('id', 'project', 'steps', 'skill')} for d in items if d['id'] in ids]
            return {'ok': True, 'owner_id': owner, 'is_owner': False, 'drafts': shared}
        items, limited = drafts(db, owner)
        audience = rights['audience']
        if change:
            return _set_share(db, owner, params, audience, items)
        grants = {u['id']: u['revision'] for u in audience}
        by_id = {item['id']: item for item in items}
        for item in items:
            item['shares'] = {}
        if items and grants:
            rows = db.execute("""SELECT draft_id,viewer_id,grant_revision,revision,active FROM workflow_shares
                WHERE owner_id=%s AND draft_id=ANY(%s) AND viewer_id=ANY(%s)""",
                (owner, list(by_id), list(grants))).fetchall()
            for uid, viewer, grant, revision, active in rows:
                by_id[uid]['shares'][viewer] = dict(revision=revision, active=active and grant == grants[viewer])
        return {'ok': True, 'owner_id': owner, 'is_owner': True, 'drafts': items, 'limited': limited,
                'audience': audience}
