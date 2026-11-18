from types import SimpleNamespace

import pytest

from evolvmem.web_v2.common import V2ApiError
from evolvmem.web_v2.http_router import _dispatch_api


class Console:
    def dispatch(self, method, path, params, session):
        return 200, None, {
            'current_user': {'id': 'alice', 'is_admin': True},
            'libraries': [{'id': uid, 'can_read_experience': True} for uid in ('alice', 'bob')],
        }


@pytest.mark.parametrize('method,path', [('GET', '/evolution/metrics'), ('POST', '/evolution/gate-control')])
@pytest.mark.parametrize('scope', [{'owner_id': 'bob'}, {'inspect': '1'}, {'inspect': True}])
def test_even_admin_has_no_personal_effects_or_gate_writes_in_read_only_views(method, path, scope):
    with pytest.raises(V2ApiError) as error:
        _dispatch_api(Console(), SimpleNamespace(), method, path, scope, 'session')
    assert error.value.status == 403


@pytest.mark.parametrize('body', [
    {'action':'resume', 'expected_revision':1},
    {'action':'force_review', 'expected_revision':True},
    {'action':'force_review', 'expected_revision':-1},
    {'action':'toggle', 'expected_revision':0},
])
def test_control_requires_revision_and_explicit_resume_before_opening_pg(body):
    with pytest.raises(V2ApiError) as error:
        _dispatch_api(Console(), SimpleNamespace(), 'POST', '/evolution/gate-control', body, 'session')
    assert error.value.status == 400


def test_pg_unavailable_is_an_error_and_does_not_return_public_metrics(monkeypatch):
    for key in ('EVOLVMEM_EXPERIENCE_PG_DSN', 'EVOLVMEM_EXPERIENCE_PG_CONFIG', 'EVOLVMEM_CONSOLE_PG_CONFIG'):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(V2ApiError) as error:
        _dispatch_api(Console(), SimpleNamespace(), 'GET', '/evolution/metrics', {}, 'session')
    assert error.value.status == 503
