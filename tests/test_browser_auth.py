import inspect
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

import pytest

import checkin as checkin_module
import utils.browser as browser_module
from utils.browser import (
	AuthCapture,
	AuthenticatedBrowserSession,
	CheckinResponseCollector,
	click_checkin_button,
	find_checkin_button,
	launch_login_context,
	load_browser_login_settings,
	open_checkin_page,
)
from utils.config import AppConfig


class FakeResponse:
	def __init__(self, url, status, payload, *, method='GET', headers=None, parse_error=False):
		self.url = url
		self.status = status
		self.request = SimpleNamespace(method=method, headers=headers or {})
		self._payload = payload
		self._parse_error = parse_error

	async def json(self):
		if self._parse_error:
			raise ValueError('not json')
		return self._payload


class FakeRequest:
	def __init__(self, url, headers=None):
		self.url = url
		self.headers = headers or {}


class FakePage:
	def __init__(self):
		self.listeners: dict[str, list[Any]] = {'response': [], 'request': []}
		self.goto_calls: list[str] = []

	def on(self, event, handler):
		self.listeners[event].append(handler)

	def remove_listener(self, event, handler):
		self.listeners[event] = [existing for existing in self.listeners[event] if existing != handler]

	async def _emit(self, event, value):
		for handler in list(self.listeners[event]):
			result = handler(value)
			if inspect.isawaitable(result):
				await result

	async def emit_response(self, response):
		await self._emit('response', response)

	async def emit_request(self, request):
		await self._emit('request', request)

	async def goto(self, url, *, wait_until=None, timeout=None):
		self.goto_calls.append(url)
		return None


class FakeButton:
	def __init__(self, label, *, visible=True, enabled=True, aria_disabled=None):
		self.label = label
		self.visible = visible
		self.enabled = enabled
		self.aria_disabled = aria_disabled
		self.clicked = False
		self.scrolled = False

	async def is_visible(self):
		return self.visible

	async def is_enabled(self):
		return self.enabled

	async def inner_text(self):
		return self.label

	async def get_attribute(self, name):
		return self.aria_disabled if name == 'aria-disabled' else None

	async def scroll_into_view_if_needed(self, *, timeout=None):
		self.scrolled = True

	async def click(self, *, timeout=None):
		self.clicked = True


class FakeButtons:
	def __init__(self, buttons):
		self.buttons = buttons

	async def count(self):
		return len(self.buttons)

	def nth(self, index):
		return self.buttons[index]


class FakeRolePage(FakePage):
	def __init__(self, buttons):
		super().__init__()
		self.buttons = FakeButtons(buttons)

	def get_by_role(self, role):
		assert role == 'button'
		return self.buttons


class FakeContext:
	def __init__(self):
		self.closed = False

	async def close(self):
		self.closed = True


def _auth_payload():
	return {
		'success': True,
		'data': {
			'access_token': 'dummy-token',
			'token_type': 'Bearer',
			'access_expires_at': 1_800_000_000,
			'session': {'sid': 'sid-value'},
			'user': {'id': 42, 'username': 'tester'},
		},
	}


@pytest.mark.asyncio
async def test_auth_capture_extracts_login_bundle_without_exposing_secrets():
	capture = AuthCapture()
	page = FakePage()
	capture.attach(page)

	await page.emit_response(
		FakeResponse(
			'https://example.test/api/user/login',
			200,
			_auth_payload(),
			method='POST',
			headers={'user-agent': 'UA', 'origin': 'https://example.test'},
		)
	)

	assert capture.has_auth is True
	assert capture.access_token == 'dummy-token'
	assert capture.auth_session_id == 'sid-value'
	assert capture.api_user == '42'
	assert capture.user_agent == 'UA'
	assert capture.origin == 'https://example.test'
	assert await capture.wait_for_auth(10) is True
	assert 'dummy-token' not in repr(capture)
	capture.detach(page)
	assert page.listeners['response'] == []


@pytest.mark.asyncio
async def test_auth_capture_extracts_refresh_bundle():
	capture = AuthCapture()
	page = FakePage()
	capture.attach(page)

	await page.emit_response(
		FakeResponse('https://example.test/api/user/auth/refresh', 200, _auth_payload(), method='POST')
	)

	assert capture.access_token == 'dummy-token'
	assert capture.has_auth is True


@pytest.mark.asyncio
async def test_auth_capture_falls_back_to_self_request_authorization_header():
	capture = AuthCapture()
	page = FakePage()
	capture.attach(page)

	await page.emit_request(
		FakeRequest(
			'https://example.test/api/user/self',
			{'authorization': 'Bearer header-token', 'user-agent': 'UA'},
		)
	)
	await page.emit_response(
		FakeResponse(
			'https://example.test/api/user/self',
			200,
			{'success': True, 'data': {'id': 7, 'username': 'tester'}},
		)
	)

	assert capture.access_token == 'header-token'
	assert capture.has_auth is True
	assert capture.api_user == '7'


@pytest.mark.asyncio
async def test_auth_capture_rejects_challenge_without_token():
	capture = AuthCapture()
	page = FakePage()
	capture.attach(page)

	await page.emit_response(
		FakeResponse(
			'https://example.test/api/user/login',
			200,
			{'success': True, 'data': {'challenge': {'type': 'totp'}}},
			method='POST',
		)
	)

	assert capture.access_token is None
	assert capture.has_auth is False


@pytest.mark.asyncio
async def test_checkin_response_collector_only_captures_post_checkin():
	collector = CheckinResponseCollector()
	page = FakePage()
	collector.attach(page)

	await page.emit_response(FakeResponse('https://example.test/api/user/checkin?month=2026-12', 200, {}, method='GET'))
	assert collector.responses == []

	await page.emit_response(
		FakeResponse(
			'https://example.test/api/user/checkin?turnstile=widget-token',
			200,
			{'success': True, 'data': {'quota_awarded': 100, 'checkin_date': '2026-12-03'}},
			method='POST',
		)
	)
	await page.emit_response(
		FakeResponse('https://example.test/api/user/checkin', 200, None, method='POST', parse_error=True)
	)

	assert len(collector.responses) == 2
	assert collector.responses[0][0] == 200
	assert collector.responses[1][2] == 'not json'
	collector.detach(page)
	assert page.listeners['response'] == []


@pytest.mark.asyncio
async def test_authenticated_browser_session_closes_context_and_detaches():
	capture = AuthCapture()
	page = FakePage()
	capture.attach(page)
	context = FakeContext()
	session = AuthenticatedBrowserSession(context=context, page=page, capture=capture)

	await session.close()

	assert context.closed is True
	assert page.listeners['response'] == []
	assert page.listeners['request'] == []


@pytest.mark.asyncio
async def test_checkin_button_matching_skips_headers_terminal_and_disabled_buttons():
	collapse = FakeButton('每日签到')
	checked = FakeButton('已签到')
	disabled = FakeButton('立即签到', enabled=False)
	aria_disabled = FakeButton('Check in now', aria_disabled='true')
	action = FakeButton('Check in now')
	page = FakeRolePage([collapse, checked, disabled, aria_disabled, action])

	button = await find_checkin_button(page, timeout_ms=1)

	assert button is action
	assert action.clicked is False
	assert await click_checkin_button(page, timeout_ms=1) is True
	assert action.scrolled is True
	assert action.clicked is True
	assert collapse.clicked is False
	assert checked.clicked is False
	assert disabled.clicked is False
	assert aria_disabled.clicked is False


@pytest.mark.asyncio
async def test_open_checkin_page_tries_wallet_first(monkeypatch):
	async def no_wait(*args, **kwargs):
		return None

	monkeypatch.setattr(browser_module, 'wait_for_site_ready', no_wait)
	page = FakePage()

	path = await open_checkin_page(
		page,
		('https://example.test/wallet', 'https://example.test/profile'),
		1_000,
	)

	assert path == '/wallet'
	assert page.goto_calls == ['https://example.test/wallet']


@pytest.mark.asyncio
async def test_auth_capture_and_collector_reject_foreign_origin_and_use_custom_paths():
	capture = AuthCapture(
		provider_origin='https://provider.test',
		auth_paths=('/api/v1/auth/login', '/api/v1/auth/refresh'),
		user_info_paths=('/api/me',),
	)
	page = FakePage()
	capture.attach(page)

	await page.emit_response(
		FakeResponse('https://third-party.test/api/v1/auth/login', 200, _auth_payload(), method='POST')
	)
	await page.emit_request(
		FakeRequest(
			'https://third-party.test/api/me',
			{'origin': 'https://third-party.test', 'authorization': 'Bearer foreign-token'},
		)
	)
	assert capture.access_token is None
	assert capture.origin is None

	await page.emit_response(
		FakeResponse(
			'https://provider.test/api/v1/auth/login',
			200,
			_auth_payload(),
			method='POST',
			headers={'user-agent': 'UA', 'origin': 'https://provider.test'},
		)
	)
	await page.emit_response(
		FakeResponse(
			'https://provider.test/api/me',
			200,
			{'success': True, 'data': {'id': 42, 'username': 'tester'}},
		)
	)
	assert capture.has_auth is True
	assert capture.access_token == 'dummy-token'
	assert capture.origin == 'https://provider.test'
	assert capture.user_agent == 'UA'
	capture.detach(page)

	collector = CheckinResponseCollector(
		provider_origin='https://provider.test',
		checkin_path='/api/v1/checkin',
	)
	collector.attach(page)
	await page.emit_response(
		FakeResponse('https://third-party.test/api/v1/checkin', 200, {'success': True}, method='POST')
	)
	assert collector.responses == []
	await page.emit_response(
		FakeResponse(
			'https://provider.test/api/v1/checkin?turnstile=widget-token',
			200,
			{'success': True, 'data': {'quota_awarded': 100, 'checkin_date': '2026-12-03'}},
			method='POST',
		)
	)
	assert len(collector.responses) == 1
	collector.detach(page)


@pytest.mark.asyncio
async def test_prepare_login_context_closes_context_when_page_setup_fails(monkeypatch):
	class FailingContext:
		def __init__(self):
			self.closed = False

		async def new_page(self):
			raise RuntimeError('page failed')

		async def close(self):
			self.closed = True

	context = FailingContext()

	async def fake_launch(settings, *, use_proxy=False):
		return context

	monkeypatch.setattr(checkin_module, 'launch_login_context', fake_launch)
	provider = AppConfig.load_from_env().providers['anyrouter_legacy']

	with pytest.raises(RuntimeError, match='page failed'):
		await checkin_module._prepare_login_context('Account 1', provider, 'anyrouter_legacy')

	assert context.closed is True


@pytest.mark.asyncio
async def test_launch_login_context_closes_browser_when_new_context_fails(monkeypatch):
	class FailingBrowser:
		def __init__(self):
			self.closed = False

		async def new_context(self, **kwargs):
			raise RuntimeError('context failed')

		async def close(self):
			self.closed = True

	browser = FailingBrowser()

	async def fake_launch_async(**kwargs):
		return browser

	monkeypatch.setitem(sys.modules, 'cloakbrowser', SimpleNamespace(launch_async=fake_launch_async))
	settings = load_browser_login_settings('Account 1', 'agentrouter', persist_profile=False)
	settings = replace(settings, humanize=False, persist_profile=False)

	with pytest.raises(RuntimeError, match='context failed'):
		await launch_login_context(settings)

	assert browser.closed is True
