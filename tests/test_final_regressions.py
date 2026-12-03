# mypy: disable-error-code="arg-type,var-annotated,attr-defined"

import asyncio
import json
import sys
import time
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))
sys.path.insert(0, str(Path(__file__).parent))

import pytest
import test_browser_auth as auth_tests
import test_checkin_flow as flow

import checkin as checkin_module
import utils.browser as browser_module
from utils.browser import AuthCapture, is_same_origin, verify_browser_login
from utils.config import AppConfig
from utils.newapi import AuthBundle, parse_checkin_status, redact_text


def _refresh_payload(token: str = 'refreshed-token', expires_at: int = 2_000_000_000):
	return {
		'success': True,
		'data': {
			'access_token': token,
			'token_type': 'Bearer',
			'access_expires_at': expires_at,
			'session': {'sid': 'sid'},
			'user': {'id': 42},
		},
	}


@pytest.mark.asyncio
async def test_expired_token_is_never_used_for_awarding_post():
	routes = {
		('POST', '/api/user/auth/refresh'): [
			flow.APIResponse(409, {'success': False, 'message': 'refresh race'}),
			flow.APIResponse(409, {'success': False, 'message': 'refresh race'}),
		],
		('POST', '/api/user/checkin'): [flow._checkin_success()],
	}
	session = flow.FakeSession(routes)
	capture = session.capture
	capture.access_token = 'stale-token'
	capture.access_expires_at = int(time.time()) - 10
	capture.token_generation = 1
	capture.token_captured_monotonic = time.monotonic()
	client = checkin_module.NewApiClient(session, 'Account 1', flow._provider())

	async def delayed_bundle():
		await asyncio.sleep(1.4)
		capture.update_from_bundle(
			AuthBundle(
				access_token='fresh-token',
				access_expires_at=int(time.time()) + 3600,
				user_profile={'id': 42},
			)
		)

	task = asyncio.create_task(delayed_bundle())
	assert await client.ensure_auth() is True
	await task
	outcome = await client.post_checkin()
	auth_values = [
		headers.get('Authorization', '')
		for _, _, headers in session.context.request.calls
		if headers.get('Authorization')
	]

	assert outcome.success is True
	assert any(
		method == 'POST' and path == '/api/user/auth/refresh' for method, path, _ in session.context.request.calls
	)
	assert auth_values and all('Bearer fresh-token' == value for value in auth_values)
	assert not any('stale-token' in value for value in auth_values)


def test_expiry_less_bundle_cannot_overwrite_known_token():
	capture = AuthCapture(user_profile={'id': 42})
	capture.update_from_bundle(AuthBundle(access_token='fresh', access_expires_at=2_000_000_000))
	generation = capture.token_generation

	capture.update_from_bundle(AuthBundle(access_token='old-no-expiry'))

	assert capture.access_token == 'fresh'
	assert capture.access_expires_at == 2_000_000_000
	assert capture.token_generation == generation
	assert capture.token_is_valid() is True


@pytest.mark.asyncio
async def test_refresh_has_no_redirects_and_foreign_capture_origin_is_ignored():
	routes = {
		('GET', '/api/user/self'): [
			flow.APIResponse(401, {'success': False, 'message': 'Unauthorized'}),
			flow._user_info(500_000),
		],
		('POST', '/api/user/auth/refresh'): [flow.APIResponse(200, _refresh_payload())],
	}
	session = flow.FakeSession(routes)
	session.capture.origin = 'https://third-party.test'
	client = checkin_module.NewApiClient(session, 'Account 1', flow._provider())

	info = await client.user_info()

	assert info['success'] is True
	assert client._origin == 'https://anyrouter.top'
	assert all(setting == 0 for setting in session.context.request.redirect_settings)
	assert any(headers.get('Origin') == 'https://anyrouter.top' for _, _, headers in session.context.request.calls)


def test_same_origin_canonicalizes_host_and_default_port():
	assert is_same_origin('https://Provider.test:443/api/user/self', 'https://provider.test')
	assert is_same_origin('https://provider.test/wallet', 'https://provider.test/')
	assert not is_same_origin('https://attacker.test/api/user/self', 'https://provider.test')


def test_provider_rejects_foreign_paths_and_canonicalizes_domain(monkeypatch, capsys):
	monkeypatch.setenv(
		'PROVIDERS',
		json.dumps({'anyrouter': {'domain': 'https://anyrouter.top@attacker.example/login'}}),
	)
	assert 'anyrouter' not in AppConfig.load_from_env().providers

	monkeypatch.setenv(
		'PROVIDERS',
		json.dumps({'anyrouter': {'checkin_path': 'https://attacker.example/steal'}}),
	)
	assert 'anyrouter' not in AppConfig.load_from_env().providers

	monkeypatch.setenv('PROVIDERS', json.dumps({'anyrouter': {'domain': None}}))
	assert 'anyrouter' not in AppConfig.load_from_env().providers

	monkeypatch.setenv('PROVIDERS', json.dumps({'anyrouter': {'domain': ''}}))
	assert 'anyrouter' not in AppConfig.load_from_env().providers

	monkeypatch.setenv(
		'PROVIDERS',
		json.dumps(
			{
				'custom': {
					'domain': 'https://Provider.test:443/',
					'checkin_path': '/api/user/checkin',
					'checkin_page_paths': ['/wallet', '/profile'],
				}
			}
		),
	)
	provider = AppConfig.load_from_env().providers['custom']
	assert provider.domain == 'https://provider.test'
	assert provider.checkin_path == '/api/user/checkin'
	assert provider.checkin_page_paths == ('/wallet', '/profile')
	assert 'Failed to parse provider' in capsys.readouterr().out


def test_explicit_null_paths_preserve_inherited_candidates_and_disable_login_api(monkeypatch):
	monkeypatch.setenv(
		'PROVIDERS',
		json.dumps({'anyrouter': {'login_path': None, 'login_api_path': None}}),
	)
	provider = AppConfig.load_from_env().providers['anyrouter']

	assert provider.login_paths == ('/sign-in', '/login')
	assert provider.login_api_path is None


@pytest.mark.asyncio
async def test_prepare_login_context_closes_when_prepare_browser_page_fails(monkeypatch):
	class FakeContext:
		def __init__(self):
			self.closed = False

		async def new_page(self):
			return object()

		async def close(self):
			self.closed = True

	context = FakeContext()

	async def fake_launch(settings, *, use_proxy=False):
		return context

	async def fake_prepare(page):
		raise RuntimeError('prepare failed')

	monkeypatch.setattr(checkin_module, 'launch_login_context', fake_launch)
	monkeypatch.setattr(checkin_module, 'prepare_browser_page', fake_prepare)
	provider = AppConfig.load_from_env().providers['anyrouter_legacy']

	with pytest.raises(RuntimeError, match='prepare failed'):
		await checkin_module._prepare_login_context('Account 1', provider, 'anyrouter_legacy')

	assert context.closed is True


@pytest.mark.asyncio
async def test_verify_browser_login_capture_requires_valid_bearer(monkeypatch):
	async def no_wait(*args, **kwargs):
		return None

	monkeypatch.setattr(browser_module, 'wait_for_site_ready', no_wait)
	page = auth_tests.FakePage()
	page.url = 'https://provider.test/wallet'
	capture = AuthCapture(
		provider_origin='https://provider.test',
		user_profile={'id': 42},
	)

	result = await verify_browser_login(
		page,
		'https://provider.test/console',
		10,
		capture=capture,
		expected_origin='https://provider.test',
	)
	assert result is None

	capture.access_token = 'expired-token'
	capture.access_expires_at = int(time.time()) - 10
	capture.token_captured_monotonic = time.monotonic()
	capture.token_generation = 1
	result = await verify_browser_login(
		page,
		'https://provider.test/console',
		10,
		capture=capture,
		expected_origin='https://provider.test',
	)
	assert result is None

	capture.access_token = 'dummy-token'
	capture.access_expires_at = 2_000_000_000
	result = await verify_browser_login(
		page,
		'https://provider.test/console',
		10,
		capture=capture,
		expected_origin='https://provider.test',
	)
	assert result == {'id': 42}


def test_delayed_login_bundle_cannot_replace_newer_valid_token():
	future = int(time.time()) + 3600
	capture = AuthCapture(user_profile={'id': 42})
	capture.update_from_bundle(
		AuthBundle(access_token='refresh-token', access_expires_at=future),
		from_refresh=True,
	)
	refresh_event = capture.token_event_generation

	capture.update_from_bundle(
		AuthBundle(access_token='stale-equal-expiry', access_expires_at=future),
		arrival_generation=refresh_event - 1,
	)
	assert capture.access_token == 'refresh-token'

	capture.update_from_bundle(
		AuthBundle(access_token='expired', access_expires_at=int(time.time()) - 10),
		arrival_generation=capture._next_event_generation(),
	)
	assert capture.access_token == 'refresh-token'

	capture.update_from_bundle(
		AuthBundle(access_token='new-refresh-token', access_expires_at=future),
		from_refresh=True,
	)
	assert capture.access_token == 'new-refresh-token'
	assert capture.token_is_valid() is True


def test_disabled_feature_marker_short_circuits_checkin_status():
	status = parse_checkin_status({'success': False, 'message': '签到未开启'})
	assert status.enabled is False
	assert status.checked_in_today is None


def test_invalid_provider_overrides_fail_closed(monkeypatch):
	overrides = (
		{'login_paths': 123},
		{'checkin_page_paths': True},
		{'use_proxy': 'false'},
		{'persist_profile': 'false'},
		{'ui_checkin_enabled': 'false'},
		{'quota_per_unit': -1},
		{'quota_per_unit': True},
		{'api_user_key': 'new-api-user\n'},
		{'bypass_method': 'bogus'},
		{'waf_cookie_names': [123]},
	)
	for override in overrides:
		monkeypatch.setenv('PROVIDERS', json.dumps({'anyrouter': override}))
		config = AppConfig.load_from_env()
		assert 'anyrouter' not in config.providers, override


def test_redaction_masks_webhook_query_path_device_key_and_dict_secrets():
	text = (
		'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=DUMMY_WECOM_KEY '
		'https://open.feishu.cn/open-apis/bot/v2/hook/DUMMY_FEISHU_HOOK_TOKEN '
		'device_key=DUMMY_DEVICE_KEY '
		"{'Cookie': 'session=AAA; refresh_token=BBB; acw_tc=CCC'} "
		"'token': 'comma,secret,value'"
	)
	redacted = redact_text(text)

	for marker in (
		'DUMMY_WECOM_KEY',
		'DUMMY_FEISHU_HOOK_TOKEN',
		'DUMMY_DEVICE_KEY',
		'AAA',
		'BBB',
		'CCC',
		'comma,secret,value',
	):
		assert marker not in redacted


def test_header_token_cannot_overwrite_valid_refreshed_bearer():
	capture = AuthCapture(
		provider_origin='https://provider.test',
		user_info_paths=('/api/user/self',),
		user_profile={'id': 42},
	)
	future = int(time.time()) + 3600
	capture.update_from_bundle(
		AuthBundle(access_token='refreshed-token', access_expires_at=future),
		from_refresh=True,
	)

	capture.on_request(
		auth_tests.FakeRequest(
			'https://provider.test/api/user/self',
			{'authorization': 'Bearer old-page-token'},
		)
	)
	assert capture.access_token == 'refreshed-token'
	assert capture.access_expires_at == future

	# 当前 token 确实过期时，仍允许用较新的页面请求头作为兜底。
	capture.access_expires_at = int(time.time()) - 10
	capture.on_request(
		auth_tests.FakeRequest(
			'https://provider.test/api/user/self',
			{'authorization': 'Bearer header-token'},
		)
	)
	assert capture.access_token == 'header-token'
	assert capture.access_expires_at is None


def test_auth_capture_detach_is_idempotent():
	capture = AuthCapture()
	page = auth_tests.FakePage()
	capture.attach(page)
	capture.detach(page)
	capture.detach(page)
	assert page.listeners['response'] == []
	assert page.listeners['request'] == []
