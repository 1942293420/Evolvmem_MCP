"""Owner-only handbook preview and manual confirmation behind the v2 SSO/CSRF router."""
from evolvmem.experience_v2 import handbook
from evolvmem.web_v2.common import V2ApiError, open_exp_pg, resolve_actor_and_library


def handbook_request(console, session, params, *, publish=False):
    _, owner, _, _, _ = resolve_actor_and_library(
        console, session, params.get('owner_id'), need_experience=True, require_write=True,
        inspect=params.get('inspect') == '1',
    )
    # Never take a path or a client-supplied draft as input.
    allowed = {'owner_id', 'project', 'filename', 'inspect'}
    if publish:
        allowed.update(('confirmed', 'preview_id'))
    if params.keys() - allowed:
        raise V2ApiError('handbook_invalid_parameters')
    try:
        with open_exp_pg() as (_, db):
            args = (db, owner, params.get('project'), params.get('filename'))
            if publish:
                return {'ok': True, 'publication': handbook.publish(
                    *args, params.get('preview_id'), params.get('confirmed'))}
            return {'ok': True, 'preview': handbook.preview(*args)}
    except handbook.HandbookError as exc:
        raise V2ApiError(exc.code, exc.status) from None
    except OSError:
        raise V2ApiError('handbook_filesystem_unavailable', 503) from None
