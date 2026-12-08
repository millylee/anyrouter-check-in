import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

import checkin
from utils.config import AccountConfig, AppConfig, ProviderConfig, load_accounts_config


def test_builtin_anyrouter_uses_checkin_endpoint(monkeypatch):
	monkeypatch.delenv('PROVIDERS', raising=False)

	config = AppConfig.load_from_env()

	assert config.providers['anyrouter'].sign_in_path == '/api/user/checkin'


def test_access_token_account_does_not_require_api_user(monkeypatch):
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', json.dumps([{'name': 'token-account', 'token': 'pat_test'}]))

	accounts = load_accounts_config()

	assert accounts is not None
	assert accounts[0].has_access_token() is True
	assert accounts[0].api_user is None


def test_run_check_in_requests_sends_bearer_token(monkeypatch):
	monkeypatch.delenv('CHECKIN_PROXY_URL', raising=False)
	seen_headers: list[dict] = []

	class FakeClient:
		def __init__(self, **kwargs):
			self.cookies = type('Cookies', (), {'update': lambda _self, cookies: None})()

		def __enter__(self):
			return self

		def __exit__(self, *exc_info):
			return False

		def get(self, url, headers=None, timeout=None):
			seen_headers.append(dict(headers or {}))
			return httpx.Response(200, json={'success': True, 'data': {'quota': 0, 'used_quota': 0}})

		def post(self, url, headers=None, timeout=None):
			seen_headers.append(dict(headers or {}))
			return httpx.Response(200, json={'success': True})

	monkeypatch.setattr(checkin.httpx, 'Client', FakeClient)

	provider = ProviderConfig(name='custom', domain='https://custom.example.com')
	account = AccountConfig(cookies=None, token='pat_test')

	success, _, _ = checkin.run_check_in_requests({}, account, 'token-account', provider, token=account.token)

	assert success is True
	assert seen_headers[0]['Authorization'] == 'Bearer pat_test'
	assert seen_headers[-1]['Authorization'] == 'Bearer pat_test'


def test_provider_defaults_keep_legacy_custom_and_explicit_paths(monkeypatch):
	monkeypatch.setenv(
		'PROVIDERS',
		json.dumps(
			{
				'legacy': {'domain': 'https://legacy.example.com'},
				'explicit': {'domain': 'https://explicit.example.com', 'sign_in_path': '/custom'},
				'manual_disabled': {'domain': 'https://automatic.example.com', 'sign_in_path': None},
			}
		),
	)
	providers = AppConfig.load_from_env().providers
	assert providers['legacy'].sign_in_path == '/api/user/sign_in'
	assert providers['explicit'].sign_in_path == '/custom'
	assert providers['manual_disabled'].sign_in_path is None
	assert providers['anyrouter'].sign_in_path == '/api/user/checkin'
	assert providers['agentrouter'].sign_in_path is None
	assert ProviderConfig(name='legacy', domain='https://legacy.example.com').sign_in_path == '/api/user/sign_in'


@pytest.mark.parametrize(
	('status', 'body', 'expected'),
	[
		(200, {'success': True, 'data': {'quota_awarded': 500000}}, True),
		(200, {'success': False, 'message': 'Already checked in today'}, True),
		(401, {}, False),
	],
)
def test_custom_token_without_cookies_reaches_http(monkeypatch, status, body, expected):
	monkeypatch.delenv('CHECKIN_PROXY_URL', raising=False)
	provider = ProviderConfig(name='test', domain='https://test.example.com', sign_in_path='/api/user/checkin')
	account = AccountConfig(cookies=None, provider='test', token='pat_test')
	requests: list[httpx.Request] = []

	def respond(request: httpx.Request):
		requests.append(request)
		if request.method == 'POST':
			return httpx.Response(status, json=body)
		return httpx.Response(200, json={'success': True, 'data': {'quota': 0, 'used_quota': 0}})

	client = httpx.Client(transport=httpx.MockTransport(respond))
	monkeypatch.setattr(checkin.httpx, 'Client', lambda **kwargs: client)

	success, _, _ = asyncio.run(checkin.check_in_account(account, 0, AppConfig(providers={'test': provider})))

	assert success is expected
	assert [(request.method, request.url.path) for request in requests] == [
		('GET', '/api/user/self'),
		('POST', '/api/user/checkin'),
		('GET', '/api/user/self'),
	]
	assert all(request.headers['Authorization'] == 'Bearer pat_test' for request in requests)
	assert all('Cookie' not in request.headers for request in requests)
