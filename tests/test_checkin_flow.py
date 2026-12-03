import inspect
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

import pytest

import checkin as checkin_module
from checkin import check_in_account, run_check_in_requests, run_newapi_check_in
from utils.browser import AuthCapture
from utils.config import AccountConfig, AppConfig


class APIResponse:
	def __init__(self, status, payload, *, parse_error=False):
		self.status = status
		self._payload = payload
		self._parse_error = parse_error

	async def json(self):
		if self._parse_error:
			raise ValueError('not json')
		return self._payload


class RequestContext:
	def __init__(self, routes):
		self.routes = routes
		self.calls = []
		self.redirect_settings = []

	def _resolve(self, method, url):
		path = urlparse(url).path
		queue = self.routes.get((method, path))
		if not queue:
			raise AssertionError(f'Unexpected API request: {method} {path}')
		return queue.pop(0) if len(queue) > 1 else queue[0]

	async def get(self, url, *, headers=None, timeout=None, max_redirects=None):
		self.calls.append(('GET', urlparse(url).path, dict(headers or {})))
		self.redirect_settings.append(max_redirects)
		return self._resolve('GET', url)

	async def post(self, url, *, headers=None, timeout=None, max_redirects=None):
		self.calls.append(('POST', urlparse(url).path, dict(headers or {})))
		self.redirect_settings.append(max_redirects)
		return self._resolve('POST', url)


class FakeContext:
	def __init__(self, routes):
		self.request = RequestContext(routes)
		self.closed = False

	async def close(self):
		self.closed = True


class PageResponse:
	def __init__(self, url, status, payload, *, method='POST'):
		self.url = url
		self.status = status
		self.request = type('Request', (), {'method': method})()
		self._payload = payload

	async def json(self):
		return self._payload


class FakePage:
	def __init__(self):
		self.listeners: dict[str, list[Any]] = {'response': [], 'request': []}

	def on(self, event, handler):
		self.listeners[event].append(handler)

	def remove_listener(self, event, handler):
		self.listeners[event] = [existing for existing in self.listeners[event] if existing != handler]

	async def emit_response(self, response):
		for handler in list(self.listeners['response']):
			result = handler(response)
			if inspect.isawaitable(result):
				await result


class FakeSession:
	def __init__(self, routes, *, page=None):
		self.context = FakeContext(routes)
		self.page = page or FakePage()
		self.capture = AuthCapture(
			access_token='dummy-token',
			user_profile={'id': 42, 'username': 'tester'},
			user_agent='UA',
			origin='https://anyrouter.top',
		)

	async def close(self):
		await self.context.close()


class FakeHttpxResponse:
	def __init__(self, payload):
		self.status_code = 200
		self.text = ''
		self._payload = payload

	def json(self):
		return self._payload


class FakeCookies:
	def __init__(self):
		self.updated = {}

	def update(self, values):
		self.updated.update(values)


class FakeHttpxClient:
	def __init__(self, **kwargs):
		self.kwargs = kwargs
		self.cookies = FakeCookies()
		self.calls = []

	def __enter__(self):
		return self

	def __exit__(self, exc_type, exc, tb):
		return False

	def get(self, url, *, headers=None, timeout=None):
		self.calls.append(('GET', urlparse(url).path, dict(headers or {})))
		return FakeHttpxResponse({'success': True, 'data': {'id': 1, 'quota': 10_000_000, 'used_quota': 500_000}})

	def post(self, url, *, headers=None, timeout=None):
		self.calls.append(('POST', urlparse(url).path, dict(headers or {})))
		return FakeHttpxResponse({'success': True})


def _provider(name='anyrouter', **overrides):
	config = AppConfig.load_from_env().providers[name]
	return replace(config, **overrides)


def _site_status(*, turnstile_check=False, site_key=''):
	return APIResponse(
		200,
		{
			'success': True,
			'data': {
				'checkin_enabled': True,
				'turnstile_check': turnstile_check,
				'turnstile_site_key': site_key,
				'password_login_encryption_enabled': False,
				'quota_per_unit': 500_000,
			},
		},
	)


def _user_info(quota):
	return APIResponse(200, {'success': True, 'data': {'id': 42, 'quota': quota, 'used_quota': 500_000}})


def _checkin_status(checked):
	return APIResponse(
		200,
		{'success': True, 'data': {'enabled': True, 'stats': {'checked_in_today': checked}}},
	)


def _checkin_success():
	return APIResponse(
		200,
		{'success': True, 'data': {'quota_awarded': 12_500_000, 'checkin_date': '2026-12-03'}},
	)


def _base_routes(*, checked=False, post_response=None, site_status=None):
	routes = {
		('GET', '/api/status'): [site_status or _site_status()],
		('GET', '/api/user/self'): [_user_info(10_000_000), _user_info(22_500_000)],
		('GET', '/api/user/checkin'): [_checkin_status(checked)],
	}
	if post_response is not None:
		routes[('POST', '/api/user/checkin')] = [post_response]
	return routes


@pytest.mark.asyncio
async def test_newapi_api_first_success_has_one_post_and_keeps_balance_contract(monkeypatch, capsys):
	provider = _provider(ui_checkin_enabled=False, checkin_page_paths=())
	session = FakeSession(_base_routes(post_response=_checkin_success()))

	async def no_click(*args, **kwargs):
		raise AssertionError('API-first check-in must not click a UI button')

	monkeypatch.setattr(checkin_module, 'click_checkin_button', no_click)
	success, before, after = await run_newapi_check_in(session, 'Account 1', provider)
	output = capsys.readouterr().out

	assert success is True
	assert before is not None and before['quota'] == 20.0
	assert after is not None and after['quota'] == 45.0
	assert session.context.closed is True
	assert (
		sum(1 for method, path, _ in session.context.request.calls if method == 'POST' and path == '/api/user/checkin')
		== 1
	)
	assert all('new-api-user' not in headers for _, _, headers in session.context.request.calls)
	assert any(headers.get('Authorization') == 'Bearer dummy-token' for _, _, headers in session.context.request.calls)
	assert all(setting == 0 for setting in session.context.request.redirect_settings)
	assert 'dummy-token' not in output


@pytest.mark.asyncio
async def test_newapi_already_checked_in_makes_zero_post(monkeypatch):
	provider = _provider(ui_checkin_enabled=False, checkin_page_paths=())
	session = FakeSession(_base_routes(checked=True))

	async def no_click(*args, **kwargs):
		raise AssertionError('Already checked in must not use UI fallback')

	monkeypatch.setattr(checkin_module, 'click_checkin_button', no_click)
	success, before, after = await run_newapi_check_in(session, 'Account 1', provider)

	assert success is True
	assert before is not None and after is not None
	assert not any(method == 'POST' for method, _, _ in session.context.request.calls)
	assert (
		sum(1 for method, path, _ in session.context.request.calls if method == 'GET' and path == '/api/user/self') == 2
	)


@pytest.mark.asyncio
async def test_newapi_duplicate_post_is_success_without_second_attempt(monkeypatch):
	provider = _provider(ui_checkin_enabled=False, checkin_page_paths=())
	duplicate = APIResponse(
		200,
		{'success': False, 'message_key': 'Already checked in today', 'message': 'Already checked in today'},
	)
	session = FakeSession(_base_routes(post_response=duplicate))

	success, _, _ = await run_newapi_check_in(session, 'Account 1', provider)

	assert success is True
	assert (
		sum(1 for method, path, _ in session.context.request.calls if method == 'POST' and path == '/api/user/checkin')
		== 1
	)


@pytest.mark.asyncio
async def test_newapi_turnstile_uses_wallet_button_and_no_direct_post(monkeypatch):
	provider = _provider(ui_checkin_enabled=True, checkin_page_paths=('/wallet', '/profile'))
	routes = _base_routes(site_status=_site_status(turnstile_check=True, site_key='site-key'))
	page = FakePage()
	session = FakeSession(routes, page=page)
	clicks = []

	async def fake_open(page_arg, urls, timeout_ms):
		return '/wallet'

	async def fake_click(page_arg, timeout_ms=8_000):
		clicks.append(True)
		await page_arg.emit_response(
			PageResponse(
				'https://anyrouter.top/api/user/checkin?turnstile=widget-token',
				200,
				{'success': True, 'data': {'quota_awarded': 12_500_000, 'checkin_date': '2026-12-03'}},
			)
		)
		return True

	monkeypatch.setattr(checkin_module, 'open_checkin_page', fake_open)
	monkeypatch.setattr(checkin_module, 'click_checkin_button', fake_click)
	success, _, _ = await run_newapi_check_in(session, 'Account 1', provider)

	assert success is True
	assert len(clicks) == 1
	assert not any(method == 'POST' for method, _, _ in session.context.request.calls)


@pytest.mark.asyncio
async def test_newapi_turnstile_without_ui_support_fails_cleanly(monkeypatch):
	provider = _provider(ui_checkin_enabled=False, checkin_page_paths=())
	routes = _base_routes(site_status=_site_status(turnstile_check=True, site_key='site-key'))
	session = FakeSession(routes)

	success, before, after = await run_newapi_check_in(session, 'Account 1', provider)

	assert success is False
	assert before is not None and after is not None
	assert not any(method == 'POST' for method, _, _ in session.context.request.calls)


@pytest.mark.asyncio
async def test_cookie_only_anyrouter_account_gets_migration_error(monkeypatch, capsys):
	account = AccountConfig(cookies={'session': 'dummy'}, api_user='12345')

	async def no_login(*args, **kwargs):
		raise AssertionError('Cookie-only AnyRouter must not start a NewAPI browser login')

	monkeypatch.setattr(checkin_module, 'login_with_newapi_session', no_login)
	result = await check_in_account(account, 0, AppConfig.load_from_env())
	output = capsys.readouterr().out

	assert result == (False, None, None)
	assert 'username/email + password' in output
	assert 'anyrouter_legacy' in output


@pytest.mark.asyncio
async def test_legacy_cookie_provider_uses_old_endpoint_and_header(monkeypatch):
	clients = []

	def fake_client_factory(**kwargs):
		client = FakeHttpxClient(**kwargs)
		clients.append(client)
		return client

	monkeypatch.setattr(checkin_module.httpx, 'Client', fake_client_factory)

	async def fake_prepare_cookies(account_name, provider_config, user_cookies):
		return user_cookies

	monkeypatch.setattr(checkin_module, 'prepare_cookies', fake_prepare_cookies)
	account = AccountConfig(cookies={'session': 'dummy'}, api_user='12345', provider='anyrouter_legacy')
	app_config = AppConfig.load_from_env()

	success, before, after = await check_in_account(account, 0, app_config)

	assert success is True
	assert before is not None and after is not None
	assert len(clients) == 1
	client = clients[0]
	assert client.cookies.updated == {'session': 'dummy'}
	assert any(method == 'POST' and path == '/api/user/sign_in' for method, path, _ in client.calls)
	assert all(headers.get('new-api-user') == '12345' for _, _, headers in client.calls)


def test_agentrouter_automatic_checkin_has_two_self_requests_and_no_post(monkeypatch):
	clients = []

	def fake_client_factory(**kwargs):
		client = FakeHttpxClient(**kwargs)
		clients.append(client)
		return client

	monkeypatch.setattr(checkin_module.httpx, 'Client', fake_client_factory)
	account = AccountConfig(cookies={'session': 'dummy'}, api_user='12345', provider='agentrouter')
	provider = _provider('agentrouter')

	success, before, after = run_check_in_requests(
		{'session': 'dummy'},
		account,
		'Account 1',
		provider,
		use_proxy=False,
	)

	assert success is True
	assert before is not None and after is not None
	assert len(clients) == 1
	client = clients[0]
	assert sum(1 for method, path, _ in client.calls if method == 'GET' and path == '/api/user/self') == 2
	assert not any(method == 'POST' for method, _, _ in client.calls)


@pytest.mark.asyncio
async def test_newapi_401_post_is_not_retried_and_status_reread_can_succeed():
	provider = _provider(ui_checkin_enabled=False, checkin_page_paths=())
	routes = {
		('GET', '/api/status'): [_site_status()],
		('GET', '/api/user/self'): [_user_info(10_000_000), _user_info(10_000_000)],
		('GET', '/api/user/checkin'): [_checkin_status(False), _checkin_status(True)],
		('POST', '/api/user/checkin'): [
			APIResponse(401, {'success': False, 'message': 'Unauthorized'}),
			_checkin_success(),
		],
		('POST', '/api/user/auth/refresh'): [
			APIResponse(
				200,
				{
					'success': True,
					'data': {
						'access_token': 'refreshed-token',
						'token_type': 'Bearer',
						'access_expires_at': 2_000_000_000,
						'session': {'sid': 'sid'},
						'user': {'id': 42},
					},
				},
			)
		],
	}
	session = FakeSession(routes)

	success, before, after = await run_newapi_check_in(session, 'Account 1', provider)

	assert success is True
	assert before is not None and after is not None
	assert (
		sum(1 for method, path, _ in session.context.request.calls if method == 'POST' and path == '/api/user/checkin')
		== 1
	)
	assert all(setting == 0 for setting in session.context.request.redirect_settings)


@pytest.mark.asyncio
async def test_newapi_non_200_turnstile_response_uses_ui_fallback(monkeypatch):
	provider = _provider(ui_checkin_enabled=True, checkin_page_paths=('/wallet',))
	routes = _base_routes(post_response=APIResponse(403, {'success': False, 'message': 'Turnstile token is empty'}))
	page = FakePage()
	session = FakeSession(routes, page=page)
	clicks = []

	async def fake_open(page_arg, urls, timeout_ms):
		return '/wallet'

	async def fake_click(page_arg, timeout_ms=8_000):
		clicks.append(True)
		await page_arg.emit_response(
			PageResponse(
				'https://anyrouter.top/api/user/checkin?turnstile=widget-token',
				200,
				{'success': True, 'data': {'quota_awarded': 1, 'checkin_date': '2026-12-03'}},
			)
		)
		return True

	monkeypatch.setattr(checkin_module, 'open_checkin_page', fake_open)
	monkeypatch.setattr(checkin_module, 'click_checkin_button', fake_click)
	success, _, _ = await run_newapi_check_in(session, 'Account 1', provider)

	assert success is True
	assert len(clicks) == 1
	assert (
		sum(1 for method, path, _ in session.context.request.calls if method == 'POST' and path == '/api/user/checkin')
		== 1
	)


@pytest.mark.asyncio
async def test_newapi_turnstile_without_site_key_still_tries_ui_fallback(monkeypatch):
	provider = _provider(ui_checkin_enabled=True, checkin_page_paths=('/wallet',))
	routes = _base_routes(site_status=_site_status(turnstile_check=True, site_key=''))
	page = FakePage()
	session = FakeSession(routes, page=page)

	async def fake_open(page_arg, urls, timeout_ms):
		return '/wallet'

	async def fake_click(page_arg, timeout_ms=8_000):
		await page_arg.emit_response(
			PageResponse(
				'https://anyrouter.top/api/user/checkin',
				200,
				{'success': True, 'data': {'quota_awarded': 1, 'checkin_date': '2026-12-03'}},
			)
		)
		return True

	monkeypatch.setattr(checkin_module, 'open_checkin_page', fake_open)
	monkeypatch.setattr(checkin_module, 'click_checkin_button', fake_click)
	success, _, _ = await run_newapi_check_in(session, 'Account 1', provider)

	assert success is True
	assert not any(method == 'POST' for method, _, _ in session.context.request.calls)


def test_legacy_automatic_provider_tolerates_truthy_success_without_id(monkeypatch):
	clients = []

	class TolerantClient(FakeHttpxClient):
		def get(self, url, *, headers=None, timeout=None):
			self.calls.append(('GET', urlparse(url).path, dict(headers or {})))
			return FakeHttpxResponse({'success': 1, 'data': {'quota': 500_000, 'used_quota': 250_000}})

	def fake_client_factory(**kwargs):
		client = TolerantClient(**kwargs)
		clients.append(client)
		return client

	monkeypatch.setattr(checkin_module.httpx, 'Client', fake_client_factory)
	account = AccountConfig(cookies={'session': 'dummy'}, api_user='12345', provider='agentrouter')
	provider = _provider('agentrouter')

	success, before, after = run_check_in_requests(
		{'session': 'dummy'},
		account,
		'Account 1',
		provider,
		use_proxy=False,
	)

	assert success is True
	assert before is not None and after is not None
	assert before['quota'] == 1.0
	assert not any(method == 'POST' for method, _, _ in clients[0].calls)


@pytest.mark.asyncio
async def test_explicit_newapi_with_null_sign_in_path_does_not_fall_into_automatic(monkeypatch, capsys):
	provider = replace(_provider('anyrouter'), sign_in_path=None)
	app_config = AppConfig(providers={'anyrouter': provider})
	account = AccountConfig(cookies={'session': 'dummy'}, api_user='12345')

	async def no_legacy_requests(*args, **kwargs):
		raise AssertionError('Explicit NewAPI provider must not use legacy automatic requests')

	monkeypatch.setattr(checkin_module, 'run_check_in_requests', no_legacy_requests)
	result = await check_in_account(account, 0, app_config)
	output = capsys.readouterr().out

	assert result == (False, None, None)
	assert 'username/email + password' in output
	assert 'strategy=newapi' in output


@pytest.mark.asyncio
async def test_explicit_legacy_with_null_sign_in_path_fails_safely(capsys):
	provider = replace(_provider('anyrouter_legacy'), sign_in_path=None)
	app_config = AppConfig(providers={'legacy': provider})
	account = AccountConfig(cookies={'session': 'dummy'}, api_user='12345', provider='legacy')

	result = await check_in_account(account, 0, app_config)
	output = capsys.readouterr().out

	assert result == (False, None, None)
	assert 'requires a non-null sign_in_path' in output
