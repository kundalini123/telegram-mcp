import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from telegram_mcp.oauth import OAuth, CALLBACK


@pytest.fixture
def setup(tmp_path):
    oauth = OAuth('https://example.test', tmp_path / 'auth.sqlite', {'static': ['https://client.test/callback']})
    app = FastAPI()
    app.include_router(oauth.router)
    return oauth, TestClient(app, base_url='https://example.test')


def authorize(oauth, client, scope='telegram:read telegram:send'):
    verifier = 'a' * 43
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    p = {'client_id': 'static', 'redirect_uri': 'https://client.test/callback', 'response_type': 'code', 'code_challenge_method': 'S256', 'code_challenge': challenge, 'resource': oauth.resource, 'scope': scope, 'state': 'hello'}
    res = client.get('/oauth/authorize', params=p, follow_redirects=False)
    assert res.status_code == 303
    flow = oauth.pending_flows()[0]['id']
    approval = oauth.create_owner_code(flow)
    page = client.get('/oauth/consent')
    send_checkbox = 'name="scope_telegram:send" value="yes" checked'
    assert (send_checkbox in page.text) == ('telegram:send' in scope)
    assert page.headers['Referrer-Policy'] == 'same-origin'
    assert "form-action 'self' https://client.test;" in page.headers['Content-Security-Policy']
    denied = client.post('/oauth/consent', data={'decision': 'allow', 'owner_code': approval},
                         headers={'origin': 'https://unrelated.test'}, follow_redirects=False)
    assert denied.status_code == 403
    res = client.post('/oauth/consent', data={'decision': 'allow', 'owner_code': approval}, headers={'origin': oauth.base}, follow_redirects=False)
    assert res.status_code == 303
    code = parse_qs(urlsplit(res.headers['location']).query)['code'][0]
    return {'grant_type': 'authorization_code', 'client_id': 'static', 'redirect_uri': p['redirect_uri'], 'code': code, 'code_verifier': verifier, 'resource': oauth.resource}


def test_full_rotation_and_replay(setup):
    oauth, client = setup
    params = authorize(oauth, client)
    assert client.post('/oauth/token', data={**params, 'code_verifier': 'b' * 43}).status_code == 400
    result = client.post('/oauth/token', data=params).json()
    assert result['scope'] == 'telegram:read telegram:send'
    assert oauth.authenticate(result['access_token'])['scope'] == result['scope']
    assert client.post('/oauth/token', data=params).status_code == 400
    refresh = {'grant_type': 'refresh_token', 'refresh_token': result['refresh_token'], 'client_id': 'static', 'resource': oauth.resource}
    rotated = client.post('/oauth/token', data=refresh).json()
    assert rotated['refresh_token'] != result['refresh_token']
    assert client.post('/oauth/token', data=refresh).status_code == 400
    assert oauth.authenticate(rotated['access_token']) is None
    assert oauth.list_grants()[0]['revoked'] == 1


def test_scopes_and_owner_revoke(setup):
    oauth, client = setup
    params = authorize(oauth, client, 'telegram:read')
    tokens = client.post('/oauth/token', data=params).json()
    grant = oauth.authenticate(tokens['access_token'])
    assert grant['scope'] == 'telegram:read'
    assert oauth.revoke_grant(grant['id']) is True
    assert oauth.authenticate(tokens['access_token']) is None
    assert oauth.revoke_grant(grant['id']) is False


def test_registration_and_flow_bound_code(setup):
    oauth, client = setup
    assert client.post('/oauth/register', json={'redirect_uris': [CALLBACK]}).status_code == 201
    assert client.post('/oauth/register', json={'redirect_uris': [CALLBACK + '/evil']}).status_code == 400
    with pytest.raises(ValueError): oauth.create_owner_code('missing')
    assert client.post('/oauth/consent', data={'decision': 'allow', 'owner_code': 'bad'}, headers={'origin': oauth.base}).status_code == 400
