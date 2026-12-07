import json
import sys
from pathlib import Path

import httpx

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
