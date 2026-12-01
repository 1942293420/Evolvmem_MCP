"""Stage 5 HTTP + PG test: POST /review-inbox/decide returns revealed AI gate chain in place."""
from __future__ import annotations

import json

from tests.stage5.test_web_console_v2_full_chain import OWNER_CSRF, _http_req, v2_live_server  # noqa: F401


def test_post_review_decide_returns_revealed_gate_chain_and_counts(v2_live_server: dict) -> None:
    port = v2_live_server['port']
    seeds = v2_live_server['seeds']
    uid = seeds['prop_live_pending']

    # Before deciding, pending inbox item remains strictly blinded
    st, _, raw = _http_req(
        port, 'GET', '/api/console-v2/review-inbox?source_track=live',
        cookie='tok-owner-v2',
    )
    assert st == 200
    before_payload = json.loads(raw)
    assert before_payload['shadow_mode'] is True
    pending_before = next(x for x in before_payload['items'] if x['uid'] == uid)
    assert pending_before['gate_verdict'] is None
    assert pending_before['gate_chain'] is None
    live_count_before = before_payload['counts']['live']

    # Submitting a single decision returns the full AI reveal payload in place
    st, _, raw = _http_req(
        port, 'POST', '/api/console-v2/review-inbox/decide',
        cookie='tok-owner-v2', csrf=OWNER_CSRF,
        body={'proposal_uid': uid, 'user_verdict': 'accept', 'note': 'inline reveal verify'},
    )
    assert st == 200
    decided = json.loads(raw)
    assert decided['ok'] is True
    assert decided['proposal_uid'] == uid
    assert decided['state'] == 'accepted'
    assert decided['gate_agreement'] is True
    assert decided['gate_verdict'] == 'pass'
    assert decided['gate_confidence'] == 0.91
    assert decided['gate_reason'] == 'novel_high_value'
    assert isinstance(decided['gate_chain'], list)
    assert [s['layer'] for s in decided['gate_chain']] == ['L2b', 'L4']
    assert decided['gate_chain'][0]['meta']['blind_prompt'] == 'blind live q'
    assert decided['review']['user_verdict'] == 'accept'
    assert decided['review']['note'] == 'inline reveal verify'
    assert decided['counts']['live'] == live_count_before - 1
    assert decided['track_agreement']['live']['evaluable_total'] >= 2


def test_post_review_decide_divergent_reject_still_returns_gate_chain(v2_live_server: dict) -> None:
    port = v2_live_server['port']
    seeds = v2_live_server['seeds']
    uid = seeds['prop_back_pending']

    st, _, raw = _http_req(
        port, 'POST', '/api/console-v2/review-inbox/decide',
        cookie='tok-owner-v2', csrf=OWNER_CSRF,
        body={'proposal_uid': uid, 'user_verdict': 'reject', 'user_reason': 'wrong_scope', 'note': 'too narrow'},
    )
    assert st == 200
    decided = json.loads(raw)
    assert decided['ok'] is True
    assert decided['proposal_uid'] == uid
    assert decided['state'] == 'rejected'
    assert decided['gate_agreement'] is False
    assert decided['gate_verdict'] == 'pass'
    assert decided['gate_confidence'] == 0.91
    assert [s['layer'] for s in decided['gate_chain']] == ['L2b']
    assert decided['gate_chain'][0]['meta']['blind_prompt'] == 'blind back q'
    assert decided['review']['user_verdict'] == 'reject'
    assert decided['review']['user_reason'] == 'wrong_scope'
    assert decided['counts']['backfill'] == 0
    assert decided['track_agreement']['backfill']['evaluable_total'] == 1
    assert decided['track_agreement']['backfill']['agreed_total'] == 0
