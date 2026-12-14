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

	assert config.providers['anyrouter'].login_path == '/sign-in'
	assert config.providers['anyrouter'].console_path == '/dashboard'
	assert config.providers['anyrouter'].sign_in_path == '/api/user/checkin'


def test_refresh_cookie_account_does_not_require_api_user(monkeypatch):
	monkeypatch.setenv(
		'ANYROUTER_ACCOUNTS',
		json.dumps(
			[
				{'name': 'refresh-dict', 'cookies': {'new_api_refresh': 'sid.secret'}},
				{'name': 'refresh-str', 'cookies': 'new_api_refresh=sid.secret'},
			]
		),
	)

	accounts = load_accounts_config()

	assert accounts is not None
	assert len(accounts) == 2
	assert accounts[0].api_user is None
	assert accounts[1].api_user is None


@pytest.mark.parametrize('cookies', ['new_api_refresh=', 'other_new_api_refresh=value', {'new_api_refresh': ' '}])
def test_missing_refresh_cookie_still_requires_api_user(monkeypatch, cookies):
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', json.dumps([{'cookies': cookies}]))
	assert load_accounts_config() is None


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
	('scenario', 'state', 'requests_expected'),
	[
		('award', 'awarded', ['profile', 'status', 'submit', 'profile']),
		('already', 'already_checked', ['profile', 'status']),
		('preflight_html', 'failed', ['profile', 'status']),
		('disabled', 'failed', ['profile', 'status']),
		('scope_denied', 'failed', ['profile', 'status']),
		('login_redirect', 'failed', ['profile', 'status']),
		('profile_denied', 'failed', ['profile']),
		('read_timeout', 'confirmed', ['profile', 'status', 'submit', 'status', 'profile']),
		('concurrent_checkin', 'confirmed', ['profile', 'status', 'submit', 'status', 'profile']),
		('submit_html', 'failed', ['profile', 'status', 'submit', 'status']),
		('invalid_award', 'failed', ['profile', 'status', 'submit', 'status']),
		('human_verification', 'failed', ['profile', 'status', 'submit']),
	],
)
def test_new_api_pat_via_account_entry_point(monkeypatch, scenario, state, requests_expected):
	monkeypatch.delenv('CHECKIN_PROXY_URL', raising=False)
	monkeypatch.delenv('PROVIDERS', raising=False)
	account = AccountConfig(cookies=None, provider='anyrouter', api_user='old-user-id', token='pat_test')
	requests: list[str] = []

	async def fake_waf_cookies(*args, **kwargs):
		# ESA/Tengine WAF 会拦截无 WAF cookie 的请求，PAT 路径同样要先过 WAF。
		return {'acw_tc': 'waf', 'cdn_sec_tc': 'waf', 'acw_sc__v2': 'waf'}

	def respond(request: httpx.Request):
		assert request.url.host == 'anyrouter.top'
		assert request.headers['Authorization'] == 'Bearer pat_test'
		assert request.headers['Accept'] == 'application/json'
		assert 'acw_sc__v2=waf' in request.headers.get('Cookie', '')
		assert 'New-Api-User' not in request.headers
		if request.url.path == '/api/user/self':
			requests.append('profile')
			if scenario == 'profile_denied':
				return httpx.Response(401)
			return httpx.Response(200, json={'success': True, 'data': {'quota': 0, 'used_quota': 0}})

		assert request.url.path == '/api/user/checkin'
		if request.method == 'POST':
			requests.append('submit')
			if scenario == 'submit_html':
				return httpx.Response(200, headers={'Content-Type': 'text/html'}, text='<html>success</html>')
			if scenario == 'read_timeout':
				raise httpx.ReadTimeout('lost response', request=request)
			if scenario == 'concurrent_checkin':
				return httpx.Response(200, json={'success': False, 'message': 'Already checked in today'})
			if scenario == 'invalid_award':
				return httpx.Response(200, json={'success': True, 'data': {'quota_awarded': True}})
			if scenario == 'human_verification':
				return httpx.Response(200, json={'success': False, 'message': 'Turnstile token is empty'})
			return httpx.Response(
				200, json={'success': True, 'data': {'checkin_date': '2026-12-08', 'quota_awarded': 500000}}
			)

		requests.append('status')
		if scenario == 'preflight_html':
			return httpx.Response(200, headers={'Content-Type': 'text/html'}, text='<html>secret body</html>')
		if scenario == 'disabled':
			return httpx.Response(200, json={'success': False, 'message': 'Check-in feature is not enabled'})
		if scenario == 'scope_denied':
			return httpx.Response(403, json={'success': False, 'code': 'ACCESS_TOKEN_SCOPE_DENIED'})
		if scenario == 'login_redirect':
			return httpx.Response(302, headers={'Location': '/login'})
		checked = scenario == 'already' or (scenario in ('read_timeout', 'concurrent_checkin') and 'submit' in requests)
		return httpx.Response(
			200, json={'success': True, 'data': {'enabled': True, 'stats': {'checked_in_today': checked}}}
		)

	client = httpx.Client(transport=httpx.MockTransport(respond))
	monkeypatch.setattr(checkin.httpx, 'Client', lambda **kwargs: client)
	monkeypatch.setattr(checkin, 'prepare_cookies', fake_waf_cookies)

	success, _, after = asyncio.run(checkin.check_in_account(account, 0, AppConfig.load_from_env()))

	assert success is (state != 'failed')
	assert after['new_api_checkin'].state == state
	assert 'secret body' not in after['new_api_checkin'].message
	assert requests == requests_expected


def test_new_api_refresh_cookie_exchanges_for_bearer_token(monkeypatch):
	monkeypatch.delenv('CHECKIN_PROXY_URL', raising=False)
	monkeypatch.delenv('PROVIDERS', raising=False)
	account = AccountConfig(cookies={'new_api_refresh': 'sid.secret'}, provider='anyrouter')
	calls: list[str] = []

	async def fake_waf_cookies(_name, _provider, user_cookies):
		return {'acw_tc': 'waf', 'cdn_sec_tc': 'waf', 'acw_sc__v2': 'waf', **user_cookies}

	def respond(request: httpx.Request):
		if request.url.path == '/api/user/auth/refresh':
			calls.append('refresh')
			assert request.method == 'POST'
			assert request.headers['Origin'] == 'https://anyrouter.top'
			assert request.headers['Referer'] == 'https://anyrouter.top/'
			assert 'new_api_refresh=sid.secret' in request.headers.get('Cookie', '')
			return httpx.Response(
				200,
				json={
					'success': True,
					'data': {'access_token': 'jwt_refreshed', 'user': {'id': 42, 'username': 'alice'}},
				},
			)
		assert request.headers['Authorization'] == 'Bearer jwt_refreshed'
		assert 'New-Api-User' not in request.headers
		if request.url.path == '/api/user/self':
			calls.append('profile')
			return httpx.Response(200, json={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})
		assert request.url.path == '/api/user/checkin'
		if request.method == 'GET':
			calls.append('status')
			return httpx.Response(
				200, json={'success': True, 'data': {'enabled': True, 'stats': {'checked_in_today': True}}}
			)
		raise AssertionError(f'Unexpected {request.method} {request.url.path}')

	client = httpx.Client(transport=httpx.MockTransport(respond))
	monkeypatch.setattr(checkin.httpx, 'Client', lambda **kwargs: client)
	monkeypatch.setattr(checkin, 'prepare_cookies', fake_waf_cookies)

	success, _, after = asyncio.run(checkin.check_in_account(account, 0, AppConfig.load_from_env()))

	assert success is True
	assert after['new_api_checkin'].state == 'already_checked'
	assert calls == ['refresh', 'profile', 'status']


@pytest.mark.parametrize('cookies', [{}, {'acw_tc': 'waf', 'new_api_refresh': 'sid.rotated'}])
def test_new_api_browser_login_passes_captured_access_token(monkeypatch, cookies):
	monkeypatch.delenv('CHECKIN_PROXY_URL', raising=False)
	monkeypatch.delenv('PROVIDERS', raising=False)
	account = AccountConfig(cookies=None, provider='anyrouter', email='a@example.com', password='pw')
	seen_auth: list[str] = []

	async def fake_login(*args, **kwargs):
		return checkin.BrowserLoginResult(
			cookies=cookies,
			api_user='7',
			access_token='jwt_from_login',
		)

	def respond(request: httpx.Request):
		seen_auth.append(request.headers.get('Authorization', ''))
		assert 'New-Api-User' not in request.headers
		if request.url.path == '/api/user/self':
			return httpx.Response(200, json={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})
		return httpx.Response(
			200, json={'success': True, 'data': {'enabled': True, 'stats': {'checked_in_today': True}}}
		)

	client = httpx.Client(transport=httpx.MockTransport(respond))
	monkeypatch.setattr(checkin.httpx, 'Client', lambda **kwargs: client)
	monkeypatch.setattr(checkin, 'login_with_credentials', fake_login)

	success, _, after = asyncio.run(checkin.check_in_account(account, 0, AppConfig.load_from_env()))

	assert success is True
	assert after['new_api_checkin'].state == 'already_checked'
	assert seen_auth == ['Bearer jwt_from_login', 'Bearer jwt_from_login']


@pytest.mark.parametrize('status, payload', [(401, {'success': False}), (200, {'success': True, 'data': {}})])
def test_refresh_failure_stops_before_checkin(monkeypatch, status, payload):
	calls = []

	def respond(request):
		calls.append((request.method, request.url.path))
		return httpx.Response(status, json=payload)

	client = httpx.Client(transport=httpx.MockTransport(respond))
	monkeypatch.setattr(checkin.httpx, 'Client', lambda **kwargs: client)
	provider = ProviderConfig(name='custom', domain='https://site.example', sign_in_path='/api/user/checkin')
	cookies = {'new_api_refresh': 'expired'}
	success, _, after = checkin.run_check_in_requests(cookies, AccountConfig(cookies=cookies), 'test', provider)

	assert not success
	assert after is not None and after['new_api_checkin'].state == 'failed'
	assert calls == [('POST', '/api/user/auth/refresh')]
