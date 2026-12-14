import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, Mock

import pytest

import checkin
from utils.browser import (
	BrowserAuthCapture,
	has_session_cookie,
	is_logged_in,
	launch_login_context,
	load_browser_login_settings,
	verify_browser_login,
	wait_for_logged_in,
)
from utils.config import ProviderConfig

if TYPE_CHECKING:
	from playwright.async_api import Page


def test_browser_login_settings_records_profile_persistence(monkeypatch, tmp_path):
	monkeypatch.setenv('CHECKIN_BROWSER_PROFILE_DIR', str(tmp_path))

	settings = load_browser_login_settings('Account 1', 'agentrouter', persist_profile=False)

	assert settings.persist_profile is False
	assert settings.profile_dir == tmp_path / 'agentrouter' / 'Account 1'


@pytest.mark.asyncio
async def test_launch_login_context_uses_persistent_context_when_enabled(monkeypatch, tmp_path):
	calls = {}
	context = SimpleNamespace()

	async def fake_launch_persistent_context_async(profile_dir, **kwargs):
		calls['profile_dir'] = profile_dir
		calls['kwargs'] = kwargs
		return context

	monkeypatch.setitem(
		sys.modules,
		'cloakbrowser',
		SimpleNamespace(launch_persistent_context_async=fake_launch_persistent_context_async),
	)

	settings = load_browser_login_settings('Account 1', 'anyrouter', persist_profile=True)
	settings = settings.__class__(
		headless=settings.headless,
		humanize=False,
		wait_timeout_ms=settings.wait_timeout_ms,
		profile_dir=tmp_path / 'profiles' / 'anyrouter' / 'Account 1',
		cloakbrowser_binary_path=settings.cloakbrowser_binary_path,
		persist_profile=settings.persist_profile,
	)

	result = await launch_login_context(settings)

	assert result is context
	assert calls['profile_dir'] == str(settings.profile_dir)


@pytest.mark.asyncio
async def test_launch_login_context_closes_browser_for_ephemeral_context(monkeypatch, tmp_path):
	class FakeContext:
		def __init__(self):
			self.closed = False

		async def close(self):
			self.closed = True

	class FakeBrowser:
		def __init__(self):
			self.context = FakeContext()
			self.closed = False
			self.context_kwargs = {}
			self.launch_kwargs = {}

		async def new_context(self, **kwargs):
			self.context_kwargs = kwargs
			return self.context

		async def close(self):
			self.closed = True

	browser = FakeBrowser()

	async def fake_launch_async(**kwargs):
		browser.launch_kwargs = kwargs
		return browser

	monkeypatch.setitem(
		sys.modules,
		'cloakbrowser',
		SimpleNamespace(launch_async=fake_launch_async),
	)

	settings = load_browser_login_settings('Account 1', 'agentrouter', persist_profile=False)
	settings = settings.__class__(
		headless=settings.headless,
		humanize=False,
		wait_timeout_ms=settings.wait_timeout_ms,
		profile_dir=tmp_path / 'profiles' / 'agentrouter' / 'Account 1',
		cloakbrowser_binary_path=settings.cloakbrowser_binary_path,
		persist_profile=settings.persist_profile,
	)

	context = await launch_login_context(settings)
	await context.close()

	assert context.closed is True
	assert browser.closed is True
	assert not settings.profile_dir.exists()


@pytest.mark.asyncio
async def test_browser_auth_capture_handles_new_api_v1_login_and_dashboard():
	class FakePage:
		def __init__(self, url: str, cookies: list[dict]):
			self.url = url
			self.listeners: list = []
			self.goto_calls: list[str] = []
			self.context = SimpleNamespace(cookies=self._get_cookies)
			self._cookies = cookies

		async def _get_cookies(self):
			return self._cookies

		def on(self, event, cb):
			if event == 'response':
				self.listeners.append(cb)

		def remove_listener(self, event, cb):
			if event == 'response' and cb in self.listeners:
				self.listeners.remove(cb)

		async def goto(self, url, **kwargs):
			self.goto_calls.append(url)

	class FakeResponse:
		def __init__(self, url: str, status: int, payload: dict):
			self.url = url
			self.status = status
			self._payload = payload
			self.request = SimpleNamespace(headers={})

		async def json(self):
			return self._payload

	fake_page = FakePage('https://anyrouter.top/dashboard', [{'name': 'new_api_refresh', 'value': 'sid.secret'}])
	page = cast('Page', fake_page)
	assert await is_logged_in(page) is True
	assert await has_session_cookie(page) is True

	capture = BrowserAuthCapture(page, 'https://anyrouter.top/dashboard')
	resp = FakeResponse(
		'https://anyrouter.top/api/user/login?turnstile=',
		200,
		{
			'success': True,
			'data': {'access_token': 'jwt_login', 'user': {'id': 99, 'username': 'bob'}},
		},
	)
	for listener in list(fake_page.listeners):
		await listener(resp)

	profile = await verify_browser_login(page, 'https://anyrouter.top/dashboard', 5000, capture=capture)
	capture.detach()

	assert profile == {'id': 99, 'username': 'bob'}
	assert capture.access_token == 'jwt_login'
	assert fake_page.goto_calls == []


@pytest.mark.asyncio
async def test_is_logged_in_ignores_dashboard_in_redirect_query():
	page = SimpleNamespace(url='https://anyrouter.top/sign-in?redirect=%2Fdashboard')
	assert await is_logged_in(page) is False  # type: ignore[arg-type]

	page2 = SimpleNamespace(url='https://anyrouter.top/sign-in?redirect=/dashboard')
	assert await is_logged_in(page2) is False  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_legacy_login_without_access_token_still_verifies_user_self():
	class FakePage:
		def __init__(self):
			self.url = 'https://agentrouter.org/login'
			self.listeners: list = []
			self.goto_calls: list[str] = []

		def on(self, event, cb):
			if event == 'response':
				self.listeners.append(cb)

		def remove_listener(self, event, cb):
			if event == 'response' and cb in self.listeners:
				self.listeners.remove(cb)

		async def goto(self, url, **kwargs):
			self.goto_calls.append(url)
			self.url = url
			for listener in list(self.listeners):
				await listener(
					SimpleNamespace(
						url='https://agentrouter.org/api/user/self',
						status=200,
						request=SimpleNamespace(headers={}),
						json=self._self_json,
					)
				)

		async def wait_for_load_state(self, state, **kwargs):
			return None

		async def _self_json(self):
			return {'success': True, 'data': {'id': 7, 'username': 'legacy'}}

	async def _legacy_login_json():
		return {'success': True, 'data': {'id': 7, 'username': 'legacy'}}

	page = FakePage()
	capture = BrowserAuthCapture(cast('Page', page), 'https://agentrouter.org/console')
	for listener in list(page.listeners):
		await listener(
			SimpleNamespace(
				url='https://agentrouter.org/api/user/login',
				status=200,
				request=SimpleNamespace(headers={}),
				json=_legacy_login_json,
			)
		)
	assert capture.user_profile is None
	assert capture.access_token is None

	profile = await verify_browser_login(page, 'https://agentrouter.org/console', 5000, capture=capture)  # type: ignore[arg-type]
	capture.detach()
	assert profile == {'id': 7, 'username': 'legacy'}
	assert page.goto_calls == ['https://agentrouter.org/console']


@pytest.mark.asyncio
@pytest.mark.parametrize('origin', ['https://other.example', 'http://site.example', 'https://site.example:8443'])
async def test_browser_auth_ignores_other_origins(origin):
	page = Mock(url='https://site.example/dashboard')
	capture = BrowserAuthCapture(page, page.url)
	response = Mock(status=200, url=f'{origin}/api/user/login', json=AsyncMock())
	await page.on.call_args.args[1](response)
	response.json.assert_not_awaited()
	assert not capture.verified.is_set()


@pytest.mark.asyncio
async def test_failed_login_does_not_reuse_background_refresh():
	page = Mock(url='https://site.example/sign-in')
	console_url = 'https://site.example/dashboard'
	capture = BrowserAuthCapture(page, console_url)
	emit = page.on.call_args.args[1]
	bundle = {'success': True, 'data': {'user': {'id': 7}, 'access_token': 'old'}}
	refresh = Mock(status=200, url='https://site.example/api/user/auth/refresh', json=AsyncMock(return_value=bundle))
	await emit(refresh)
	assert not capture.verified.is_set()
	rejected = Mock(
		status=200, url='https://site.example/api/user/login', json=AsyncMock(return_value={'success': False})
	)
	await emit(rejected)
	page.url = console_url
	await emit(refresh)
	assert not await wait_for_logged_in(page, 100, capture=capture)
	assert await verify_browser_login(page, console_url, 100, capture=capture) is None
	assert capture.access_token is None
	page.goto.assert_not_called()


@pytest.mark.asyncio
async def test_custom_console_and_profile_require_consistent_identity():
	console_url = 'https://site.example:443/panel'
	page = Mock(url='https://site.example/sign-in?next=/panel')
	assert not await is_logged_in(page, console_url)
	page.url = 'https://site.example/panel/settings'
	assert await is_logged_in(page, console_url)
	capture = BrowserAuthCapture(page, console_url, '/api/profile')
	emit = page.on.call_args.args[1]

	async def profile(payload, token):
		response = Mock(status=200, url='https://site.example/api/profile', json=AsyncMock(return_value=payload))
		response.request.headers = {'Authorization': f'Bearer {token}'}
		await emit(response)

	await profile({'success': True, 'data': {'id': 7}}, 'current')
	await profile({'success': False, 'id': 7}, 'expired')
	assert capture.access_token == 'current'
	assert capture.user_profile == {'id': 7}
	await profile({'success': True, 'data': {'id': 8}}, 'other')
	assert capture.login_rejected
	assert capture.access_token is None
	assert capture.user_profile is None


@pytest.mark.asyncio
async def test_saved_browser_profile_must_match_requested_email(monkeypatch):
	provider = ProviderConfig(name='test', domain='https://site.example', persist_profile=True)
	page = Mock(url='https://site.example/console')
	context = Mock(new_page=AsyncMock(return_value=page), close=AsyncMock(), cookies=AsyncMock())
	monkeypatch.setattr(checkin, 'launch_login_context', AsyncMock(return_value=context))
	monkeypatch.setattr(checkin, 'prepare_browser_page', AsyncMock())
	monkeypatch.setattr(checkin, 'navigate_login_page', AsyncMock())
	monkeypatch.setattr(
		checkin, 'verify_browser_login', AsyncMock(return_value={'id': 7, 'email': 'previous@example.test'})
	)

	result = await checkin.login_with_credentials('test', provider, 'test', 'current@example.test', 'sample')

	assert result is None
	context.cookies.assert_not_awaited()
	page.remove_listener.assert_called_once()
	context.close.assert_awaited_once()
