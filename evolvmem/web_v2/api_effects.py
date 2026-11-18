"""Authenticated owner-only metrics and persistent admission controls."""
from evolvmem.experience_v2 import effect_metrics
from evolvmem.experience_v2.gate import category_policy
from evolvmem.web_v2.common import V2ApiError, open_exp_pg, parse_bool_flag, resolve_actor_and_library


def _personal_owner(console, session, params):
    _, owner, _, _, _ = resolve_actor_and_library(console, session, params.get('owner_id'), need_experience=True,
        require_write=True, inspect=parse_bool_flag(params.get('inspect')))
    return owner


def get_effects(console, session, params):
    owner = _personal_owner(console, session, params)
    with open_exp_pg() as (_, conn):
        return {'ok': True, 'owner_id': owner, 'effects': effect_metrics.dashboard(conn, owner)}


def post_gate_control(console, session, params):
    owner = _personal_owner(console, session, params)
    action, revision = params.get('action'), params.get('expected_revision')
    if (action not in ('force_review', 'resume') or type(revision) is not int or revision < 0
            or (action == 'resume' and params.get('confirm_resume') is not True)):
        raise V2ApiError('invalid_gate_control', 400)
    with open_exp_pg() as (_, conn):
        try:
            control = category_policy.set_owner_control(conn, owner, force_review=action == 'force_review',
                                                        expected_revision=revision)
        except category_policy.ControlConflict:
            raise V2ApiError('gate_control_changed', 409) from None
    return {'ok': True, 'owner_id': owner, 'gate_control': control}
