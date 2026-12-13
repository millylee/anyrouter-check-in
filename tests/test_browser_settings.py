import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from utils.browser import (
	BrowserAuthCapture,
	has_session_cookie,
	is_logged_in,
	launch_login_context,
	load_browser_login_settings,
	verify_browser_login,
)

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

	capture = BrowserAuthCapture(page)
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
	capture = BrowserAuthCapture(page)  # type: ignore[arg-type]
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
