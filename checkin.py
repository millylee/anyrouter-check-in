#!/usr/bin/env python3
"""
AnyRouter.top 自动签到脚本
"""

import asyncio
import hashlib
import json
import os
import sys
import time
from dataclasses import replace
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

if hasattr(sys.stdout, 'reconfigure'):
	sys.stdout.reconfigure(line_buffering=True)
if hasattr(sys.stderr, 'reconfigure'):
	sys.stderr.reconfigure(line_buffering=True)

import httpx
from cloakbrowser import launch_async
from dotenv import load_dotenv

from utils.browser import (
	AuthCapture,
	AuthenticatedBrowserSession,
	BrowserLoginResult,
	CheckinResponseCollector,
	click_checkin_button,
	get_page_metadata,
	has_session_cookie,
	is_logged_in,
	is_same_origin,
	launch_login_context,
	load_browser_login_settings,
	login_with_email_form,
	navigate_login_page,
	open_checkin_page,
	prepare_browser_page,
	save_login_screenshot,
	take_pending_screenshots,
	verify_browser_login,
	wait_for_waf_ready,
)
from utils.config import AccountConfig, AppConfig, load_accounts_config
from utils.debug import debug_print, is_debug_enabled
from utils.newapi import (
	AuthBundle,
	CheckinOutcome,
	CheckinStatus,
	SiteStatus,
	build_auth_headers,
	build_refresh_headers,
	classify_checkin_response,
	parse_auth_bundle,
	parse_checkin_status,
	parse_site_status,
	parse_user_info,
	redact_text,
	safe_error_text,
)
from utils.notify import notify
from utils.proxy import get_playwright_proxy, get_proxy_server

load_dotenv()

BALANCE_HASH_FILE = 'balance_hash.txt'


def load_balance_hash():
	"""加载余额hash"""
	try:
		if os.path.exists(BALANCE_HASH_FILE):
			with open(BALANCE_HASH_FILE, 'r', encoding='utf-8') as f:
				return f.read().strip()
	except Exception:  # nosec B110
		pass
	return None


def save_balance_hash(balance_hash):
	"""保存余额hash"""
	try:
		with open(BALANCE_HASH_FILE, 'w', encoding='utf-8') as f:
			f.write(balance_hash)
	except Exception as e:
		print(f'Warning: Failed to save balance hash: {safe_error_text(e)}')


def generate_balance_hash(balances):
	"""生成余额数据的hash"""
	simple_balances = (
		{k: {'quota': v.get('quota'), 'used': v.get('used')} for k, v in balances.items()} if balances else {}
	)
	balance_json = json.dumps(simple_balances, sort_keys=True, separators=(',', ':'))
	return hashlib.sha256(balance_json.encode('utf-8')).hexdigest()[:16]


def parse_cookies(cookies_data):
	"""解析 cookies 数据"""
	if isinstance(cookies_data, dict):
		return cookies_data

	if isinstance(cookies_data, str):
		cookies_dict = {}
		for cookie in cookies_data.split(';'):
			if '=' in cookie:
				key, value = cookie.strip().split('=', 1)
				cookies_dict[key] = value
		return cookies_dict
	return {}


async def get_waf_cookies_with_browser(
	account_name: str,
	login_url: str,
	required_cookies: list[str],
	*,
	use_proxy: bool = False,
):
	"""使用浏览器获取 WAF cookies"""
	print(f'[PROCESSING] {account_name}: Starting browser to get WAF cookies...')

	launch_kwargs: dict = {'headless': True}
	proxy = get_playwright_proxy(use_proxy=use_proxy)
	if proxy:
		launch_kwargs['proxy'] = proxy
	browser = await launch_async(**launch_kwargs)

	try:
		page = await browser.new_page()
		await prepare_browser_page(page)
		print(f'[PROCESSING] {account_name}: Access login page to get initial cookies...')

		await page.goto(login_url, wait_until='domcontentloaded')
		await wait_for_waf_ready(page)

		cookies = await page.context.cookies()

		waf_cookies = {}
		for cookie in cookies:
			cookie_name = cookie.get('name')
			cookie_value = cookie.get('value')
			if cookie_name in required_cookies and cookie_value is not None:
				waf_cookies[cookie_name] = cookie_value

		print(f'[INFO] {account_name}: Got {len(waf_cookies)} WAF cookies')

		missing_cookies = [c for c in required_cookies if c not in waf_cookies]

		if missing_cookies:
			print(f'[FAILED] {account_name}: Missing WAF cookies: {missing_cookies}')
			await browser.close()
			return None

		print(f'[SUCCESS] {account_name}: Successfully got all WAF cookies')
		await browser.close()
		return waf_cookies

	except Exception as e:
		print(f'[FAILED] {account_name}: Error occurred while getting WAF cookies: {safe_error_text(e)}')
		await browser.close()
		return None


def _provider_domain(provider_config) -> str:
	return str(provider_config.domain).rstrip('/')


def _login_urls(provider_config) -> tuple[str, ...]:
	paths = provider_config.login_paths or (provider_config.login_path,)
	return tuple(f'{_provider_domain(provider_config)}{path}' for path in paths)


async def _prepare_login_context(account_name: str, provider_config, provider_name: str):
	"""启动登录浏览器上下文，并在任何导航前创建页面。"""
	settings = load_browser_login_settings(
		account_name,
		provider_name,
		persist_profile=provider_config.persist_profile,
	)
	timeout_ms = settings.wait_timeout_ms

	debug_print(
		f'[INFO] {account_name}: Browser profile={settings.profile_dir}, '
		f'persist={settings.persist_profile}, headless={settings.headless}, '
		f'humanize={settings.humanize}, timeout={timeout_ms}ms'
	)
	print(
		f'[INFO] {account_name}: Provider proxy={"enabled" if provider_config.use_proxy else "disabled"} '
		f'({provider_name})'
	)

	context = await launch_login_context(settings, use_proxy=provider_config.use_proxy)
	try:
		page = await context.new_page()
		await prepare_browser_page(page)
	except Exception:
		try:
			await context.close()
		except Exception:  # nosec B110
			pass
		raise
	return context, page, settings, timeout_ms


async def _navigate_login_candidates(
	page,
	provider_config,
	provider_name: str,
	account_name: str,
	timeout_ms: int,
) -> None:
	"""新版 NewAPI 用 /sign-in，旧版用 /login；逐个尝试配置中的候选路径。"""
	for login_url in _login_urls(provider_config):
		path = urlparse(login_url).path
		try:
			await navigate_login_page(
				page,
				login_url,
				timeout_ms,
				provider=provider_name,
				account_name=account_name,
			)
			return
		except Exception as exc:  # nosec B112
			debug_print(f'[INFO] Login route unavailable ({path}): {safe_error_text(exc)}')
			await save_login_screenshot(page, provider_name, account_name, f'login-shell-{path.strip("/") or "root"}')
	raise TimeoutError(f'Login page never rendered for provider "{provider_name}"')


async def login_with_credentials(
	account_name: str,
	provider_config,
	provider_name: str,
	login_identifier: str,
	password: str,
) -> BrowserLoginResult | None:
	"""旧版 provider：使用邮箱/用户名密码通过浏览器登录，返回 session cookies 与用户 ID。"""
	print(f'[PROCESSING] {account_name}: Logging in with account/password...')

	context = None
	page = None
	try:
		context, page, _, timeout_ms = await _prepare_login_context(account_name, provider_config, provider_name)
		await _navigate_login_candidates(page, provider_config, provider_name, account_name, timeout_ms)

		if not await is_logged_in(page):
			if await has_session_cookie(page):
				print(f'[WARN] {account_name}: Stale session cookie on login page, forcing account login')
			await save_login_screenshot(page, provider_name, account_name, 'before-account-login')
			await login_with_email_form(
				page,
				login_identifier,
				password,
				timeout_ms,
				provider=provider_name,
				account_name=account_name,
			)
		else:
			print(f'[INFO] {account_name}: Browser profile already logged in')

		domain = _provider_domain(provider_config)
		console_url = f'{domain}/console'
		user_profile = await verify_browser_login(
			page,
			console_url,
			timeout_ms,
			expected_origin=domain,
			user_info_paths=(provider_config.user_info_path or '/api/user/self',),
		)
		if not user_profile:
			cookies = await context.cookies()
			cookie_names = [c.get('name') for c in cookies if c.get('name')]
			print(f'[FAILED] {account_name}: Login failed - /api/user/self not verified')
			debug_print(f'[INFO] {account_name}: Current path: {urlparse(page.url).path}')
			debug_print(f'[INFO] {account_name}: Got cookies: {cookie_names}')
			await save_login_screenshot(page, provider_name, account_name, 'not-authenticated')
			await context.close()
			return None

		cookies = await context.cookies()
		all_cookies = {
			cookie.get('name'): cookie.get('value') for cookie in cookies if cookie.get('name') and cookie.get('value')
		}
		api_user = str(user_profile['id']) if user_profile.get('id') is not None else None

		success_msg = f'[SUCCESS] {account_name}: Login successful, got {len(all_cookies)} cookies'
		if is_debug_enabled() and api_user:
			success_msg += f', api_user={api_user}'
		print(success_msg)
		await context.close()
		return BrowserLoginResult(cookies=all_cookies, api_user=api_user)

	except Exception as e:
		print(f'[FAILED] {account_name}: Error during login: {safe_error_text(e)}')
		if page is not None:
			await save_login_screenshot(page, provider_name, account_name, 'login-error')
		if context is not None:
			try:
				await context.close()
			except Exception:  # nosec B110
				pass
		return None


async def login_with_newapi_session(
	account_name: str,
	provider_config,
	provider_name: str,
	login_identifier: str,
	password: str,
) -> AuthenticatedBrowserSession | None:
	"""新版 NewAPI：浏览器登录后保持上下文打开，并捕获短期 Bearer 与 refresh cookie。"""
	print(f'[PROCESSING] {account_name}: Logging in for NewAPI check-in...')
	domain = _provider_domain(provider_config)
	auth_paths = tuple(
		path
		for path in (provider_config.login_api_path, provider_config.refresh_path)
		if isinstance(path, str) and path
	)
	user_info_paths = (provider_config.user_info_path or '/api/user/self',)
	capture = AuthCapture(
		provider_origin=domain,
		auth_paths=auth_paths,
		user_info_paths=user_info_paths,
	)
	context = None
	page = None
	session: AuthenticatedBrowserSession | None = None

	try:
		context, page, _, timeout_ms = await _prepare_login_context(account_name, provider_config, provider_name)
		# 必须在首次预热/登录导航前安装，否则会漏掉登录或 refresh 响应。
		capture.attach(page)
		await _navigate_login_candidates(page, provider_config, provider_name, account_name, timeout_ms)
		# 持久 profile 已登录时，给前端 refresh / self 响应一点时间，避免误判为登录页。
		await capture.wait_for_auth(min(timeout_ms, 3_000))

		if not (await is_logged_in(page) or capture.user_profile):
			await save_login_screenshot(page, provider_name, account_name, 'before-newapi-login')
			await login_with_email_form(
				page,
				login_identifier,
				password,
				timeout_ms,
				provider=provider_name,
				account_name=account_name,
			)
		else:
			print(f'[INFO] {account_name}: Browser profile already logged in')

		domain = _provider_domain(provider_config)
		console_url = f'{domain}/console'
		page_urls = tuple(f'{domain}{path}' for path in provider_config.checkin_page_paths)
		user_profile = await verify_browser_login(
			page,
			console_url,
			timeout_ms,
			page_urls=page_urls,
			capture=capture,
			expected_origin=domain,
			user_info_paths=user_info_paths,
		)
		if not user_profile:
			await save_login_screenshot(page, provider_name, account_name, 'newapi-not-authenticated')
			raise RuntimeError('Login verification failed for NewAPI session')

		user_agent, origin = await get_page_metadata(page)
		capture.user_agent = capture.user_agent or user_agent
		if not capture.origin or not is_same_origin(capture.origin, domain):
			capture.origin = origin if origin and is_same_origin(origin, domain) else domain
		# API 阶段只信任登录/refresh 响应与显式 refresh_auth 调用，避免 SPA 旧 Authorization 头回滚新 token。
		capture.detach(page)
		session = AuthenticatedBrowserSession(context=context, page=page, capture=capture)
		token_present = 'true' if capture.access_token else 'false'
		print(f'[SUCCESS] {account_name}: NewAPI login verified, token_present={token_present}')
		return session

	except Exception as e:
		print(f'[FAILED] {account_name}: Error during NewAPI login: {safe_error_text(e)}')
		if page is not None:
			await save_login_screenshot(page, provider_name, account_name, 'newapi-login-error')
		if session is not None:
			await session.close()
		elif context is not None:
			if page is not None:
				try:
					capture.detach(page)
				except Exception:  # nosec B110
					pass
			try:
				await context.close()
			except Exception:  # nosec B110
				pass
		return None


def get_user_info(client, headers, user_info_url: str, quota_per_unit: int = 500_000):
	"""获取用户信息（兼容旧版 /api/user/self 响应）。"""
	try:
		response = client.get(user_info_url, headers=headers, timeout=30)
		if response.status_code == 200:
			return parse_user_info(response.json(), quota_per_unit)
		return {'success': False, 'error': f'Failed to get user info: HTTP {response.status_code}'}
	except Exception as e:
		return {'success': False, 'error': f'Failed to get user info: {safe_error_text(e)}'}


async def prepare_cookies(account_name: str, provider_config, user_cookies: dict) -> dict | None:
	"""准备请求所需的 cookies（可能包含 WAF cookies）"""
	waf_cookies = {}

	if provider_config.needs_waf_cookies():
		login_url = f'{provider_config.domain}{provider_config.login_path}'
		waf_cookies = await get_waf_cookies_with_browser(
			account_name,
			login_url,
			provider_config.waf_cookie_names,
			use_proxy=provider_config.use_proxy,
		)
		if not waf_cookies:
			print(f'[FAILED] {account_name}: Unable to get WAF cookies')
			return None
	else:
		print(f'[INFO] {account_name}: Bypass WAF not required, using user cookies directly')

	return {**waf_cookies, **user_cookies}


def execute_check_in(client, account_name: str, provider_config, headers: dict):
	"""执行签到请求"""
	print(f'[NETWORK] {account_name}: Executing check-in')
	if not provider_config.sign_in_path:
		print(f'[FAILED] {account_name}: Legacy check-in path is not configured')
		return False

	checkin_headers = headers.copy()
	checkin_headers.update({'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest'})

	sign_in_url = f'{provider_config.domain}{provider_config.sign_in_path}'
	response = client.post(sign_in_url, headers=checkin_headers, timeout=30)

	print(f'[RESPONSE] {account_name}: Response status code {response.status_code}')

	if response.status_code == 200:
		try:
			result = response.json()
			if not isinstance(result, dict):
				print(f'[FAILED] {account_name}: Check-in failed - Invalid response format')
				return False
			if result.get('ret') == 1 or result.get('code') == 0 or result.get('success'):
				print(f'[SUCCESS] {account_name}: Check-in successful!')
				return True
			error_msg = result.get('msg', result.get('message', result.get('message_key', 'Unknown error')))
			error_msg = safe_error_text(error_msg)
			already_checked_keywords = ['已经签到', '已签到', '重复签到', 'already checked', 'already signed']
			if any(keyword in error_msg.lower() for keyword in already_checked_keywords):
				print(f'[SUCCESS] {account_name}: Already checked in today')
				return True
			print(f'[FAILED] {account_name}: Check-in failed - {error_msg}')
			return False
		except json.JSONDecodeError:
			if 'success' in response.text.lower():
				print(f'[SUCCESS] {account_name}: Check-in successful!')
				return True
			print(f'[FAILED] {account_name}: Check-in failed - Invalid response format')
			return False
	else:
		print(f'[FAILED] {account_name}: Check-in failed - HTTP {response.status_code}')
		return False


def format_check_in_notification(detail: dict) -> str:
	"""格式化签到通知消息"""
	lines = [
		f'[CHECK-IN] {detail["name"]}',
		'  ━━━━━━━━━━━━━━━━━━━━',
		'  签到前',
		f'     余额: ${detail["before_quota"]:.2f}  |  累计消耗: ${detail["before_used"]:.2f}',
		'  签到后',
		f'     余额: ${detail["after_quota"]:.2f}  |  累计消耗: ${detail["after_used"]:.2f}',
	]

	has_reward = detail['check_in_reward'] != 0
	has_usage = detail['usage_increase'] != 0

	if has_reward or has_usage:
		lines.append('  ━━━━━━━━━━━━━━━━━━━━')

		if not has_reward and has_usage:
			lines.append('  今日已签到（期间有使用）')

		if has_reward:
			lines.append(f'  签到获得: +${detail["check_in_reward"]:.2f}')

		if has_usage:
			lines.append(f'  期间消耗: ${detail["usage_increase"]:.2f}')

		if detail['balance_change'] != 0:
			change_symbol = '+' if detail['balance_change'] > 0 else ''
			lines.append(f'  余额变化: {change_symbol}${detail["balance_change"]:.2f}')
	else:
		lines.extend(['  ━━━━━━━━━━━━━━━━━━━━', '  今日已签到，无变化'])

	return '\n'.join(lines)


async def check_in_account(account: AccountConfig, account_index: int, app_config: AppConfig):
	"""为单个账号执行签到操作，按 provider 策略分发到新版/旧版/自动签到流程。"""
	account_name = account.get_display_name(account_index)
	print(f'\n[PROCESSING] Starting to process {account_name}')

	provider_config = app_config.get_provider(account.provider)
	if not provider_config:
		print(f'[FAILED] {account_name}: Provider "{account.provider}" not found in configuration')
		return False, None, None

	strategy = provider_config.get_check_in_strategy()
	print(
		f'[INFO] {account_name}: Using provider "{account.provider}" '
		f'({redact_text(provider_config.domain)}), strategy={strategy}'
	)

	if strategy == 'newapi':
		if not provider_config.checkin_path:
			print(f'[FAILED] {account_name}: NewAPI check-in path is not configured')
			return False, None, None
		if not account.has_login_credentials():
			print(
				f'[FAILED] {account_name}: AnyRouter 新版需要 username/email + password 登录；'
				'旧 session cookie 已失效。若目标仍是旧版站点，请设置 provider="anyrouter_legacy"'
			)
			return False, None, None
		login_identifier = account.login_identifier()
		assert login_identifier is not None and account.password is not None
		session = await login_with_newapi_session(
			account_name,
			provider_config,
			account.provider,
			login_identifier,
			account.password,
		)
		if session is None:
			return False, None, None
		print(f'[AUTH] {account_name}: Using auth method -> NewAPI browser session + Bearer')
		return await run_newapi_check_in(session, account_name, provider_config)

	if strategy == 'legacy' and not provider_config.sign_in_path:
		print(f'[FAILED] {account_name}: Legacy check-in mode requires a non-null sign_in_path')
		return False, None, None

	# legacy / automatic：保持 session cookies、WAF、new-api-user 与自动签到语义。
	all_cookies = None
	resolved_api_user: str | None = None
	auth_method = None
	if account.has_login_credentials():
		print(f'[INFO] {account_name}: Attempting account/password login (priority)...')
		login_identifier = account.login_identifier()
		assert login_identifier is not None and account.password is not None
		login_result = await login_with_credentials(
			account_name,
			provider_config,
			account.provider,
			login_identifier,
			account.password,
		)
		if login_result:
			all_cookies = login_result.cookies
			resolved_api_user = login_result.api_user
			auth_method = 'account/password'
		else:
			print(f'[FAILED] {account_name}: Account/password login failed, will not use stale session cookies')
			return False, None, None
	else:
		user_cookies = parse_cookies(account.cookies)
		if not user_cookies:
			print(f'[FAILED] {account_name}: Invalid configuration format')
			return False, None, None
		all_cookies = await prepare_cookies(account_name, provider_config, user_cookies)
		auth_method = 'session cookies'

	if not all_cookies:
		return False, None, None

	print(f'[AUTH] {account_name}: Using auth method -> {auth_method}')

	return await asyncio.to_thread(
		run_check_in_requests,
		all_cookies,
		account,
		account_name,
		provider_config,
		api_user_override=resolved_api_user,
		use_proxy=provider_config.use_proxy,
	)


def run_check_in_requests(
	all_cookies: dict,
	account: AccountConfig,
	account_name: str,
	provider_config,
	*,
	api_user_override: str | None = None,
	use_proxy: bool = False,
) -> tuple[bool, dict | None, dict | None]:
	"""执行 HTTP 签到请求（同步，避免在 async 上下文中使用阻塞 httpx）。"""
	try:
		client_kwargs: dict = {'http2': True, 'timeout': 30.0}
		proxy_url = get_proxy_server(use_proxy=use_proxy)
		if proxy_url:
			client_kwargs['proxy'] = proxy_url
			print(f'[INFO] {account_name}: HTTP client proxy enabled')
		elif use_proxy:
			print(f'[WARN] {account_name}: Provider requires proxy but CHECKIN_PROXY_URL is not set')

		with httpx.Client(**client_kwargs) as client:
			client.cookies.update(all_cookies)

			headers = {
				'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36',
				'Accept': 'application/json, text/plain, */*',
				'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
				'Accept-Encoding': 'gzip, deflate, br, zstd',
				'Referer': provider_config.domain,
				'Origin': provider_config.domain,
				'Connection': 'keep-alive',
				'Sec-Fetch-Dest': 'empty',
				'Sec-Fetch-Mode': 'cors',
				'Sec-Fetch-Site': 'same-origin',
			}

			api_user = api_user_override or account.api_user
			if api_user:
				headers[provider_config.api_user_key] = api_user

			user_info_url = f'{provider_config.domain}{provider_config.user_info_path}'
			user_info_before = get_user_info(client, headers, user_info_url, provider_config.quota_per_unit)
			if user_info_before and user_info_before.get('success'):
				print(user_info_before['display'])
			elif user_info_before:
				print(user_info_before.get('error', 'Unknown error'))

			if provider_config.needs_manual_check_in():
				success = execute_check_in(client, account_name, provider_config, headers)
				user_info_after = get_user_info(client, headers, user_info_url, provider_config.quota_per_unit)
				return success, user_info_before, user_info_after

			user_info_after = get_user_info(client, headers, user_info_url, provider_config.quota_per_unit)
			if user_info_after and user_info_after.get('success'):
				print(f'[INFO] {account_name}: Check-in completed automatically (triggered by user info request)')
				return True, user_info_before, user_info_after
			error = user_info_after.get('error', 'Unknown error') if user_info_after else 'Unknown error'
			print(f'[FAILED] {account_name}: Auto check-in failed - {error}')
			return False, user_info_before, user_info_after

	except Exception as e:
		print(f'[FAILED] {account_name}: Error occurred during check-in process - {safe_error_text(e)}')
		return False, None, None


class NewApiClient:
	"""在同一浏览器上下文中调用新版 NewAPI 的状态、余额与签到接口。"""

	def __init__(self, session: Any, account_name: str, provider_config):
		self.session = session
		self.account_name = account_name
		self.provider_config = provider_config
		self.quota_per_unit = provider_config.quota_per_unit
		self.refreshed = False
		self.refresh_attempts = 0
		self.awarding_attempted = False

	@property
	def _domain(self) -> str:
		return _provider_domain(self.provider_config)

	@property
	def _origin(self) -> str:
		origin = self.session.capture.origin
		return origin if origin and is_same_origin(origin, self._domain) else self._domain

	@property
	def _referer(self) -> str:
		return f'{self._origin}/'

	def _bundle(self) -> AuthBundle | None:
		capture = self.session.capture
		if not capture.access_token:
			return None
		return AuthBundle(
			access_token=capture.access_token,
			token_type=capture.token_type or 'Bearer',
			access_expires_at=capture.access_expires_at,
			auth_session_id=capture.auth_session_id,
			user_id=capture.api_user,
			user_profile=capture.user_profile,
		)

	def _base_headers(self) -> dict[str, str]:
		headers = {'Accept': 'application/json, text/plain, */*', 'Cache-Control': 'no-cache, no-store'}
		if self.session.capture.user_agent:
			headers['User-Agent'] = self.session.capture.user_agent
		headers['Origin'] = self._origin
		headers['Referer'] = self._referer
		return headers

	def _auth_headers(self) -> dict[str, str]:
		bundle = self._bundle()
		if bundle is None:
			return self._base_headers()
		return build_auth_headers(
			bundle,
			user_agent=self.session.capture.user_agent,
			origin=self._origin,
			referer=self._referer,
		)

	async def _response_json(self, response) -> tuple[int, object | None, str | None]:
		status = int(getattr(response, 'status', getattr(response, 'status_code', 0)))
		try:
			return status, await response.json(), None
		except Exception as exc:  # nosec B110
			return status, None, safe_error_text(exc)

	async def _request_json(
		self, method: str, path: str, *, auth: bool = True, retry_on_401: bool = True
	) -> tuple[int, object | None, str | None]:
		url = f'{self._domain}{path}'
		for _ in range(2):
			headers = self._auth_headers() if auth else self._base_headers()
			try:
				if method == 'GET':
					response = await self.session.context.request.get(
						url, headers=headers, timeout=30_000, max_redirects=0
					)
				else:
					response = await self.session.context.request.post(
						url, headers=headers, timeout=30_000, max_redirects=0
					)
				status = int(getattr(response, 'status', getattr(response, 'status_code', 0)))
				if status == 401 and auth and retry_on_401 and self.refresh_attempts < 2 and await self.refresh_auth():
					continue
				return await self._response_json(response)
			except Exception as exc:
				return 0, None, safe_error_text(exc)
		return 0, None, 'Authentication refresh loop exhausted'

	async def refresh_auth(self) -> bool:
		"""用 HttpOnly refresh cookie 轮换短期 Bearer；一次运行最多尝试两轮。"""
		if self.refresh_attempts >= 2 or not self.provider_config.refresh_path:
			return False
		self.refresh_attempts += 1
		url = f'{self._domain}{self.provider_config.refresh_path}'
		headers = build_refresh_headers(
			auth_session_id=self.session.capture.auth_session_id,
			user_agent=self.session.capture.user_agent,
			origin=self._origin,
			referer=self._referer,
		)
		for attempt in range(2):
			try:
				response = await self.session.context.request.post(
					url, headers=headers, timeout=30_000, max_redirects=0
				)
				status = int(getattr(response, 'status', getattr(response, 'status_code', 0)))
				if status == 409 and attempt == 0:
					await asyncio.sleep(0.2)
					continue
				if status != 200:
					debug_print(f'[INFO] {self.account_name}: NewAPI token refresh returned HTTP {status}')
					return False
				bundle = parse_auth_bundle(await response.json())
				if bundle is None:
					debug_print(f'[INFO] {self.account_name}: NewAPI token refresh returned no access token')
					return False
				capture = self.session.capture
				generation_before = capture.token_generation
				capture.update_from_bundle(bundle, from_refresh=True)
				if capture.token_generation <= generation_before or not bool(capture.token_is_valid()):
					debug_print(f'[INFO] {self.account_name}: NewAPI token refresh returned a stale token')
					return False
				self.refreshed = True
				print(f'[INFO] {self.account_name}: Refreshed NewAPI access token')
				return True
			except Exception as exc:
				debug_print(f'[INFO] {self.account_name}: NewAPI token refresh failed: {safe_error_text(exc)}')
				return False
		return False

	async def ensure_auth(self) -> bool:
		capture = self.session.capture
		stale_generation = capture.token_generation
		if bool(await capture.wait_for_auth(1_000)):
			return True
		if await self.refresh_auth() and bool(capture.token_is_valid()):
			return True

		# refresh 与仍在处理的 login/self 响应可能并发；等待一个严格更新的有效 token。
		deadline = time.monotonic() + 1.0
		while time.monotonic() < deadline:
			if capture.token_generation > stale_generation and bool(capture.token_is_valid()):
				return True
			await asyncio.sleep(0.05)
		if self.refresh_attempts < 2 and await self.refresh_auth() and bool(capture.token_is_valid()):
			return True
		return False

	async def fetch_site_status(self) -> SiteStatus:
		default = SiteStatus(quota_per_unit=self.quota_per_unit)
		if not self.provider_config.status_path:
			return default
		status, payload, parse_error = await self._request_json('GET', self.provider_config.status_path, auth=False)
		if parse_error or status != 200:
			print(f'[WARN] {self.account_name}: Unable to read /api/status (HTTP {status}), using safe defaults')
			return default
		site_status = parse_site_status(payload, self.quota_per_unit)
		self.quota_per_unit = site_status.quota_per_unit
		return site_status

	async def user_info(self) -> dict:
		status, payload, parse_error = await self._request_json('GET', self.provider_config.user_info_path)
		if parse_error:
			return {'success': False, 'error': f'Failed to get user info: HTTP {status} ({parse_error})'}
		if status != 200:
			return {'success': False, 'error': f'Failed to get user info: HTTP {status}'}
		return parse_user_info(payload, self.quota_per_unit)

	async def checkin_status(self) -> CheckinStatus:
		path = self.provider_config.checkin_status_path or self.provider_config.checkin_path
		if not path:
			return CheckinStatus(None, error='Check-in status path is not configured')
		status, payload, parse_error = await self._request_json('GET', path)
		if parse_error:
			return CheckinStatus(None, error=f'HTTP {status} ({parse_error})')
		if status != 200:
			return CheckinStatus(None, error=f'HTTP {status}')
		return parse_checkin_status(payload)

	async def post_checkin(self) -> CheckinOutcome:
		"""直接提交一次签到；响应丢失时由状态机重读 GET 状态，绝不重复 POST。"""
		if self.awarding_attempted:
			return CheckinOutcome(False, error='Check-in has already been attempted')
		if not self.provider_config.checkin_path:
			return CheckinOutcome(False, error='Check-in path is not configured')
		self.awarding_attempted = True
		if not await self.ensure_auth():
			return CheckinOutcome(False, error='Unable to obtain a valid NewAPI access token')
		status, payload, parse_error = await self._request_json(
			'POST', self.provider_config.checkin_path, retry_on_401=False
		)
		return classify_checkin_response(status, payload, parse_error=parse_error)

	def mark_ui_attempt(self) -> None:
		self.awarding_attempted = True


async def run_ui_checkin_fallback(
	session: Any,
	client: NewApiClient,
	account_name: str,
	provider_config,
	timeout_ms: int = 20_000,
) -> CheckinOutcome:
	"""Turnstile 开启或 API 响应要求人机验证时，先试钱包、再试个人资料页按钮。"""
	if not provider_config.ui_checkin_enabled:
		return CheckinOutcome(False, error='Turnstile requires UI check-in but ui_checkin_enabled=false')
	page_urls = tuple(f'{_provider_domain(provider_config)}{path}' for path in provider_config.checkin_page_paths)
	if not page_urls:
		return CheckinOutcome(False, error='No wallet/profile check-in pages configured')

	collector = CheckinResponseCollector(
		provider_origin=_provider_domain(provider_config),
		checkin_path=provider_config.checkin_path or '/api/user/checkin',
	)
	collector.attach(session.page)
	clicked = False
	try:
		client.mark_ui_attempt()
		for url in page_urls:
			path = await open_checkin_page(session.page, (url,), timeout_ms)
			if path is None:
				continue
			print(f'[INFO] {account_name}: Trying UI check-in on {path}')
			if not await click_checkin_button(session.page, min(timeout_ms, 8_000)):
				continue
			clicked = True
			deadline = time.monotonic() + max(1, timeout_ms) / 1000
			while time.monotonic() < deadline:
				for response_status, payload, parse_error in list(collector.responses):
					outcome = classify_checkin_response(response_status, payload, parse_error=parse_error)
					if outcome.success:
						return outcome
				await asyncio.sleep(0.5)
			# 已经点过按钮就不再换页重复点击，交给状态机重读服务端状态。
			break

		if collector.responses:
			response_status, payload, parse_error = collector.responses[-1]
			outcome = classify_checkin_response(response_status, payload, parse_error=parse_error)
			return replace(outcome, retryable=clicked or outcome.retryable)
		return CheckinOutcome(
			False,
			error='Check-in button or Turnstile response not found',
			retryable=clicked,
		)
	finally:
		collector.detach(session.page)


async def run_newapi_check_in(
	session: Any,
	account_name: str,
	provider_config,
) -> tuple[bool, dict | None, dict | None]:
	"""新版 NewAPI 签到状态机：状态优先、最多一次提交、余额前后对比不变。"""
	client = NewApiClient(session, account_name, provider_config)
	user_info_before: dict | None = None
	user_info_after: dict | None = None

	try:
		if not await client.ensure_auth():
			print(f'[FAILED] {account_name}: Unable to obtain a NewAPI access token; please log in again')
			return False, None, None

		site_status = await client.fetch_site_status()
		print(
			f'[INFO] {account_name}: checkin_enabled={site_status.checkin_enabled}, '
			f'turnstile_check={site_status.turnstile_check}'
		)
		user_info_before = await client.user_info()
		if user_info_before.get('success'):
			print(user_info_before['display'])
		else:
			print(user_info_before.get('error', 'Unknown error'))

		if not site_status.checkin_enabled:
			print(f'[FAILED] {account_name}: Check-in feature is not enabled')
			user_info_after = await client.user_info()
			return False, user_info_before, user_info_after

		status = await client.checkin_status()
		outcome: CheckinOutcome | None = None
		if status.checked_in_today is True:
			outcome = CheckinOutcome(True, already_checked_in=True, error='Already checked in today')
		elif not status.enabled:
			outcome = CheckinOutcome(False, error='Check-in feature is not enabled')
		elif status.error:
			print(f'[WARN] {account_name}: Check-in status unknown ({safe_error_text(status.error)})')

		if outcome is None:
			if site_status.turnstile_check:
				if not site_status.turnstile_site_key:
					print(f'[WARN] {account_name}: Turnstile enabled without a site key; trying configured UI fallback')
				outcome = await run_ui_checkin_fallback(session, client, account_name, provider_config)
			else:
				outcome = await client.post_checkin()
				if not outcome.success and outcome.turnstile_required:
					outcome = await run_ui_checkin_fallback(session, client, account_name, provider_config)

		if not outcome.success and client.awarding_attempted:
			# 超时、401、409、WAF HTML 或 UI 响应丢失：只读状态，不二次提交。
			fresh_status = await client.checkin_status()
			if fresh_status.checked_in_today is True:
				outcome = CheckinOutcome(True, already_checked_in=True, error='Already checked in today')

		user_info_after = await client.user_info()
		if user_info_after.get('success'):
			print(user_info_after['display'])

		if outcome.success:
			if outcome.already_checked_in:
				print(f'[SUCCESS] {account_name}: Already checked in today')
			else:
				print(
					f'[SUCCESS] {account_name}: Check-in successful '
					f'(quota_awarded={int(outcome.quota_awarded)}, checkin_date={outcome.checkin_date})'
				)
			return True, user_info_before, user_info_after
		print(f'[FAILED] {account_name}: Check-in failed - {safe_error_text(outcome.error)}')
		return False, user_info_before, user_info_after

	except Exception as e:
		print(f'[FAILED] {account_name}: Error during NewAPI check-in - {safe_error_text(e)}')
		return False, user_info_before, user_info_after
	finally:
		await session.close()


async def main():
	"""主函数"""
	if is_debug_enabled():
		print('[INFO] DEBUG_MODE enabled')
		proxy_server = os.getenv('CHECKIN_PROXY_URL', '').strip()
		if proxy_server:
			print('[INFO] Proxy endpoint available (enabled per provider use_proxy)')
		else:
			print('[INFO] CHECKIN_PROXY_URL not set; providers with use_proxy=true will run without proxy')
	else:
		print('[INFO] Debug mode disabled (set DEBUG_MODE=true to enable screenshots and verbose logs)')

	print('[SYSTEM] AnyRouter.top multi-account auto check-in script started')
	print(f'[TIME] Execution time: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}')

	app_config = AppConfig.load_from_env()
	print(f'[INFO] Loaded {len(app_config.providers)} provider configuration(s)')
	if is_debug_enabled():
		for provider_name, provider in sorted(app_config.providers.items()):
			print(f'[INFO] Provider "{provider_name}": use_proxy={provider.use_proxy}')

	accounts = load_accounts_config()
	if not accounts:
		error_msg = '[FAILED] Unable to load account configuration, program exits'
		print(error_msg)
		notify.push_message('AnyRouter Check-in Alert', error_msg, msg_type='text')
		sys.exit(1)

	print(f'[INFO] Found {len(accounts)} account configurations')

	last_balance_hash = load_balance_hash()

	success_count = 0
	total_count = len(accounts)
	notification_content = []
	current_balances = {}
	account_check_in_details = {}
	need_notify = False
	balance_changed = False

	for i, account in enumerate(accounts):
		account_key = f'account_{i + 1}'
		try:
			success, user_info_before, user_info_after = await check_in_account(account, i, app_config)
			if success:
				success_count += 1

			should_notify_this_account = False

			if not success:
				should_notify_this_account = True
				need_notify = True
				account_name = account.get_display_name(i)
				print(f'[NOTIFY] {account_name} failed, will send notification')

			if user_info_after and user_info_after.get('success'):
				current_quota = user_info_after['quota']
				current_used = user_info_after['used_quota']
				current_balances[account_key] = {'quota': current_quota, 'used': current_used}

				if user_info_before and user_info_before.get('success'):
					before_quota = user_info_before['quota']
					before_used = user_info_before['used_quota']
					after_quota = user_info_after['quota']
					after_used = user_info_after['used_quota']

					total_before = before_quota + before_used
					total_after = after_quota + after_used

					check_in_reward = total_after - total_before
					usage_increase = after_used - before_used
					balance_change = after_quota - before_quota

					account_check_in_details[account_key] = {
						'name': account.get_display_name(i),
						'before_quota': before_quota,
						'before_used': before_used,
						'after_quota': after_quota,
						'after_used': after_used,
						'check_in_reward': check_in_reward,
						'usage_increase': usage_increase,
						'balance_change': balance_change,
						'success': success,
					}

			if should_notify_this_account:
				account_name = account.get_display_name(i)
				status = '[SUCCESS]' if success else '[FAIL]'
				account_result = f'{status} {account_name}'
				if user_info_after and user_info_after.get('success'):
					account_result += f'\n{user_info_after["display"]}'
				elif user_info_after:
					account_result += f'\n{user_info_after.get("error", "Unknown error")}'
				notification_content.append(account_result)

		except Exception as e:
			account_name = account.get_display_name(i)
			error = safe_error_text(e)
			print(f'[FAILED] {account_name} processing exception: {error}')
			need_notify = True
			notification_content.append(f'[FAIL] {account_name} exception: {error}')

	current_balance_hash = generate_balance_hash(current_balances) if current_balances else None
	if current_balance_hash:
		if last_balance_hash is None:
			balance_changed = True
			need_notify = True
			print('[NOTIFY] First run detected, will send notification with current balances')
		elif current_balance_hash != last_balance_hash:
			balance_changed = True
			need_notify = True
			print('[NOTIFY] Balance changes detected, will send notification')
		else:
			print('[INFO] No balance changes detected')

	if balance_changed:
		for i, account in enumerate(accounts):
			account_key = f'account_{i + 1}'
			if account_key in account_check_in_details:
				detail = account_check_in_details[account_key]
				account_name = detail['name']
				account_result = format_check_in_notification(detail)
				if not any(account_name in item for item in notification_content):
					notification_content.append(account_result)

	if current_balance_hash:
		save_balance_hash(current_balance_hash)

	if need_notify and notification_content:
		summary = [
			'[STATS] Check-in result statistics:',
			f'[SUCCESS] Success: {success_count}/{total_count}',
			f'[FAIL] Failed: {total_count - success_count}/{total_count}',
		]

		if success_count == total_count:
			summary.append('[SUCCESS] All accounts check-in successful!')
		elif success_count > 0:
			summary.append('[WARN] Some accounts check-in successful')
		else:
			summary.append('[ERROR] All accounts check-in failed')

		time_info = f'[TIME] Execution time: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}'

		notify_content = '\n\n'.join([time_info, '\n'.join(notification_content), '\n'.join(summary)])
		screenshot_paths = take_pending_screenshots() if is_debug_enabled() else []
		if screenshot_paths:
			github_run_id = os.getenv('GITHUB_RUN_ID', '').strip()
			github_repo = os.getenv('GITHUB_REPOSITORY', '').strip()
			screenshot_hint = f'[SCREENSHOT] {len(screenshot_paths)} debug screenshot(s) saved'
			if github_run_id and github_repo:
				run_url = f'https://github.com/{github_repo}/actions/runs/{github_run_id}'
				screenshot_hint += f'. Download artifact `checkin-screenshots-{github_run_id}` from: {run_url}'
			else:
				screenshot_hint += ' to `checkin_screenshots/`'
			notify_content += f'\n\n{screenshot_hint}'

		notify_content = redact_text(notify_content)
		print(notify_content)
		notify.push_message('AnyRouter Check-in Alert', notify_content, msg_type='text')
		print('[NOTIFY] Notification sent due to failures or balance changes')
	else:
		print('[INFO] All accounts successful and no balance changes detected, notification skipped')

	sys.exit(0 if success_count > 0 else 1)


def run_main():
	"""运行主函数的包装函数"""
	try:
		asyncio.run(main())
	except KeyboardInterrupt:
		print('\n[WARNING] Program interrupted by user')
		sys.exit(1)
	except Exception as e:
		print(f'\n[FAILED] Error occurred during program execution: {safe_error_text(e)}')
		sys.exit(1)


if __name__ == '__main__':
	run_main()
