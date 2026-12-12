"""Opt-in browser fixture, launched explicitly on the isolated Stage 5 test PG.

Run python -m pytest -q -s tests/browser/workflow_drafts_fixture.py and leave
stdin open. In the browser runner set EVOLVMEM_TEST_URL to the printed loopback URL,
EVOLVMEM_SYNTHETIC_FIXTURE=1 and EVOLVMEM_SCREENSHOTS to a private scratch
directory. Run node tests/browser/workflow_drafts.e2e.cjs and send "done" on
the fixture's stdin. Never use a deployed service or real cookies.
"""
import sys

from tests.experience_v2.test_workflow_drafts_http import session, site, v2_live_server, views


def test_show_workflow(site):
    db, port = site
    for sid in ('workflow-browser-1', 'workflow-browser-2'):
        session(db, sid)
    assert len(views(port)) == 1 and views(port, peer=True) == []
    print(f'QA_READY http://127.0.0.1:{port}', flush=True)
    assert sys.stdin.readline().strip() == 'done'
    assert views(port, peer=True) == []
    assert db.execute('SELECT revision, active FROM workflow_shares').fetchall() == [(2, False)]
