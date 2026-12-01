import io
import json

from evolvmem.experience_v2.llm_meter import default_http_transport, LlmEndpoint


def test_reported_zero_tokens_stay_zero_even_with_nonempty_content(monkeypatch):
    body = json.dumps({'choices':[{'message':{'content':'local test'}}],
                       'usage':{'prompt_tokens':0,'completion_tokens':0}})
    monkeypatch.setattr('urllib.request.urlopen',lambda *_args, **_kwargs: io.BytesIO(body.encode()))
    send = default_http_transport(LlmEndpoint('test','test','https://example.invalid/'))
    sample = send('test',[{'role':'user','content':'test'}],10)
    assert (sample['input_tokens'],sample['output_tokens']) == (0,0)
    assert sample['usage_reported'] is True


def test_missing_provider_usage_does_not_become_measured_cost(monkeypatch):
    body = json.dumps({'choices':[{'message':{'content':'local test'}}], 'usage':{'prompt_tokens':9}})
    monkeypatch.setattr('urllib.request.urlopen', lambda *_args, **_kwargs: io.BytesIO(body.encode()))
    sample = default_http_transport(LlmEndpoint('test','test','https://example.invalid/'))('test',[],10)
    assert sample['usage_reported'] is False
    assert sample['output_tokens'] > 0  # Internal budget estimator still has its normal inputs.
