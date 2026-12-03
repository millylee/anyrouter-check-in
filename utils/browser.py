"""浏览器登录辅助函数"""

from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlparse

from utils.debug import debug_print, is_debug_enabled
from utils.newapi import AuthBundle, parse_auth_bundle, parse_user_self_profile, redact_text, safe_error_text
from utils.popups import dismiss_popups, setup_popup_guard
from utils.proxy import get_playwright_proxy

if TYPE_CHECKING:
	from playwright.async_api import BrowserContext, Locator, Page

EMAIL_LOGIN_BUTTON_NAMES = (
	re.compile(r'邮箱或用户名'),
	re.compile(r'使用.*邮箱'),
	re.compile(r'Email or Username', re.I),
	re.compile(r'Sign in with Email', re.I),
	re.compile(r'Sign in with Email or Username', re.I),
)
EMAIL_LOGIN_ENTRY_SELECTORS = (
	'.semi-card button:has(.semi-icon-mail):not(form.semi-form button)',
	'.semi-card button:has([aria-label="mail"]):not(form.semi-form button)',
	'.semi-card button.semi-button-primary:has(.semi-icon-mail)',
	'button:has(.semi-icon-mail):not(form.semi-form button)',
)
LOGIN_PAGE_READY_SELECTORS = (
	'form input[name="username"]',
	'form input[type="password"]',
	'.semi-card button:has(.semi-icon-mail)',
	'.semi-card',
	'button:has(.semi-icon-mail)',
	'form button[type="submit"]',
)
LOGIN_FORM_SELECTOR = 'form.semi-form'
USERNAME_SELECTORS = (
	'#username',
	'input[name="username"]',
	'input[name="email"]',
	'input[type="email"]',
	'input[autocomplete="username"]',
	'form input:not([type="password"]):not([type="hidden"]):not([type="submit"])',
)
PASSWORD_SELECTORS = (
	'#password',
	'input[name="password"]',
	'input[type="password"]',
	'input[autocomplete="current-password"]',
)  # nosec B105
SUBMIT_SELECTORS = (
	f'{LOGIN_FORM_SELECTOR} button[type="submit"]',
	'form button[type="submit"]',
	'button[type="submit"]',
)
SESSION_COOKIE_NAME = 'session'
USER_SELF_API_SUFFIX = '/api/user/self'
AUTH_RESPONSE_PATHS = frozenset({'/api/user/login', '/api/user/auth/refresh'})
CHECKIN_RESPONSE_PATH = '/api/user/checkin'
CONSOLE_PATH = '/console'
LOGGED_IN_PATHS = ('/console', '/wallet', '/profile', '/dashboard')
SIGN_IN_PATH_MARKERS = ('/login', '/signin', '/sign-in')
# 精确匹配可点击标签；"每日签到 / Daily Check-in" 是卡片折叠按钮，不能当签到动作。
CHECKIN_ACTION_LABELS = frozenset({'check in now', 'check in', '立即签到', '签到'})
CHECKED_IN_LABELS = frozenset(
	{'checked in', 'loading...', '已签到', '今日已签到', '加载中...', '每日签到', 'daily check-in'}
)
DEFAULT_SCREENSHOT_DIR = 'checkin_screenshots'
DEFAULT_TIMEOUT_MS = 60_000
_pending_notify_screenshots: list[Path] = []
FORM_ACTION_TIMEOUT_MS = 15_000
EMAIL_TAB_TIMEOUT_MS = 8_000
WAF_READY_TIMEOUT_MS = 30_000
SESSION_WAIT_TIMEOUT_MS = 45_000
UNKNOWN_TOKEN_TTL_SECONDS = 300


def _origin_tuple(url: str) -> tuple[str, str, int] | None:
	try:
		parsed = urlparse(url)
		scheme = parsed.scheme.lower()
		if scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password:
			return None
		port = parsed.port
	except ValueError:
		return None
	except Exception:
		return None
	return scheme, parsed.hostname.lower(), port or (443 if scheme == 'https' else 80)


def is_same_origin(url: str, expected_origin: str | None) -> bool:
	"""未配置期望源时保持兼容；配置后比较规范化 scheme/host/有效端口。"""
	if not expected_origin:
		return True
	left = _origin_tuple(url)
	right = _origin_tuple(expected_origin)
	return left is not None and left == right


_VISIBLE_CHECK_JS = """
	const isVisible = (el) => {
		if (!el || !el.isConnected) return false;
		const style = window.getComputedStyle(el);
		if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity) === 0) {
			return false;
		}
		const rect = el.getBoundingClientRect();
		return rect.width > 0 && rect.height > 0;
	};
	const countVisible = (selector) => [...document.querySelectorAll(selector)].filter(isVisible).length;
"""

_SITE_READY_JS = f"""() => {{
{_VISIBLE_CHECK_JS}
	const text = document.body?.innerText || '';
	const blocked = /请进行验证|为了更好的访问体验|访问受限|Access denied|verify you are human/i.test(text);
	if (blocked) return false;
	const wafBlockers = document.querySelector(
		'iframe[src*="captcha"], iframe[src*="verify"], iframe[src*="slide"], .nc-container, #nocaptcha'
	);
	if (wafBlockers) {{
		const rect = wafBlockers.getBoundingClientRect?.();
		if (rect && rect.width > 0 && rect.height > 0) return false;
	}}
	if (/\\/login|\\/sign-in|\\/signin/.test(location.pathname)) {{
		return countVisible('.semi-card') > 0 || countVisible('#username') > 0 ||
			countVisible('input[name="username"]') > 0 || countVisible('input[type="password"]') > 0 ||
			countVisible('button') >= 2;
	}}
	return countVisible('a') > 0 || countVisible('button') > 0;
}}"""

_LOGIN_SHELL_READY_JS = f"""() => {{
{_VISIBLE_CHECK_JS}
	const text = document.body?.innerText || '';
	const blocked = /请进行验证|为了更好的访问体验|访问受限|Access denied|verify you are human/i.test(text);
	if (blocked) return false;
	return countVisible('.semi-card') > 0 || countVisible('#username') > 0 ||
		countVisible('input[name="username"]') > 0 || countVisible('input[type="password"]') > 0 ||
		countVisible('button') >= 2;
}}"""

_OPEN_EMAIL_FORM_JS = """() => {
	const isVisible = (el) => {
		if (!el || !el.isConnected) return false;
		const style = window.getComputedStyle(el);
		if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity) === 0) {
			return false;
		}
		const rect = el.getBoundingClientRect();
		return rect.width > 0 && rect.height > 0;
	};

	const inDialog = (el) => !!el?.closest('[role="dialog"][aria-modal="true"], .semi-modal-content[role="dialog"]');

	const usernameSelectors = [
		'#username', 'input[name="username"]', 'input[name="email"]', 'input[type="email"]',
		'input[autocomplete="username"]',
		'form input:not([type="password"]):not([type="hidden"]):not([type="submit"])'
	];
	const findUsername = () => {
		for (const selector of usernameSelectors) {
			const el = document.querySelector(selector);
			if (isVisible(el)) return el;
		}
		return null;
	};

	if (findUsername()) return true;

	const entrySelectors = [
		'.semi-card button:has(.semi-icon-mail)',
		'.semi-card button:has([aria-label="mail"])',
	];
	for (const selector of entrySelectors) {
		for (const btn of document.querySelectorAll(selector)) {
			if (!isVisible(btn) || inDialog(btn) || btn.closest('form.semi-form')) continue;
			btn.click();
			if (findUsername()) return true;
		}
	}

	for (const tab of document.querySelectorAll('.semi-card .semi-tabs-tab')) {
		if (!isVisible(tab) || inDialog(tab)) continue;
		tab.click();
		if (findUsername()) return true;
	}

	return !!findUsername();
}"""


@dataclass(frozen=True)
class BrowserLoginResult:
	cookies: dict[str, str] = field(repr=False)
	api_user: str | None = None
	access_token: str | None = field(default=None, repr=False)
	token_type: str = 'Bearer'
	access_expires_at: int | None = None
	auth_session_id: str | None = field(default=None, repr=False)
	user_agent: str | None = None
	origin: str | None = None


@dataclass
class AuthCapture:
	"""在浏览器登录、refresh 与用户信息响应中提取本次运行所需的认证信息。"""

	access_token: str | None = field(default=None, repr=False)
	token_type: str = 'Bearer'
	access_expires_at: int | None = None
	auth_session_id: str | None = field(default=None, repr=False)
	user_profile: dict | None = field(default=None, repr=False)
	api_user: str | None = None
	user_agent: str | None = None
	origin: str | None = None
	provider_origin: str | None = None
	auth_paths: tuple[str, ...] = tuple(AUTH_RESPONSE_PATHS)
	user_info_paths: tuple[str, ...] = (USER_SELF_API_SUFFIX,)
	token_generation: int = 0
	token_event_generation: int = 0
	event_generation: int = 0
	token_captured_monotonic: float = 0.0
	error: str | None = None
	ready: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
	_response_handler: Any = field(init=False, repr=False)
	_request_handler: Any = field(init=False, repr=False)
	_detached: bool = field(default=False, init=False, repr=False)

	def __post_init__(self):
		self._response_handler = self.on_response
		self._request_handler = self.on_request

	@property
	def has_auth(self) -> bool:
		return bool(self.access_token and self.user_profile)

	def token_is_valid(self, leeway_seconds: int = 60) -> bool:
		"""短期 JWT 必须未过期；缺少 expiry 时只允许本次捕获后的短窗口。"""
		if not self.has_auth:
			return False
		return self.token_is_current(leeway_seconds)

	def token_is_current(self, leeway_seconds: int = 60) -> bool:
		"""只看 token 是否可能仍有效，不要求 /api/user/self profile 已到达。"""
		if not self.access_token:
			return False
		if self.access_expires_at is not None:
			return self.access_expires_at > time.time() + leeway_seconds
		if self.token_captured_monotonic <= 0:
			return True
		return time.monotonic() - self.token_captured_monotonic < UNKNOWN_TOKEN_TTL_SECONDS

	def _next_event_generation(self) -> int:
		self.event_generation += 1
		return self.event_generation

	def _register_event(self, generation: int | None) -> int:
		if generation is None:
			return self._next_event_generation()
		self.event_generation = max(self.event_generation, generation)
		return generation

	def _mark_new_token(self, event_generation: int) -> None:
		self.token_generation += 1
		self.token_event_generation = event_generation
		self.token_captured_monotonic = time.monotonic()

	def _signal_if_ready(self) -> None:
		if self.has_auth:
			self.ready.set()

	def _merge_profile_only(self, bundle: AuthBundle) -> None:
		if bundle.user_profile and not self.user_profile:
			self.set_user_profile(bundle.user_profile)

	def update_from_bundle(
		self,
		bundle: AuthBundle,
		*,
		arrival_generation: int | None = None,
		from_refresh: bool = False,
	) -> None:
		"""只接受按网络事件顺序更新的、未过期且严格比当前更新的 token。"""
		event_generation = self._register_event(arrival_generation)
		if from_refresh:
			# 显式 refresh 是调用方主动发起的最新一轮，允许同等 expiry 的合法轮换。
			event_generation = self._next_event_generation()
		if event_generation < self.token_event_generation and not from_refresh:
			self._merge_profile_only(bundle)
			return
		if bundle.access_expires_at is not None and bundle.access_expires_at <= time.time() + 60:
			self._merge_profile_only(bundle)
			return
		if (
			self.access_expires_at is not None
			and not from_refresh
			and (bundle.access_expires_at is None or bundle.access_expires_at <= self.access_expires_at)
		):
			self._merge_profile_only(bundle)
			return
		if bundle.access_token == self.access_token and bundle.access_expires_at == self.access_expires_at:
			self._merge_profile_only(bundle)
			return

		self.access_token = bundle.access_token
		self.token_type = bundle.token_type
		self.access_expires_at = bundle.access_expires_at
		self.auth_session_id = bundle.auth_session_id
		self._mark_new_token(event_generation)
		if bundle.user_id and not self.api_user:
			self.api_user = bundle.user_id
		if bundle.user_profile and not self.user_profile:
			self.set_user_profile(bundle.user_profile)
		self._signal_if_ready()

	def set_user_profile(self, profile: dict) -> None:
		self.user_profile = profile
		user_id = profile.get('id')
		if user_id is not None:
			self.api_user = str(user_id)
		self._signal_if_ready()

	async def wait_for_auth(self, timeout_ms: int) -> bool:
		deadline = time.monotonic() + max(1, timeout_ms) / 1000
		while True:
			if self.token_is_valid():
				return True
			if time.monotonic() >= deadline:
				return False
			await asyncio.sleep(0.05)

	def _capture_request_headers(
		self,
		request,
		url: str,
		path: str,
		*,
		event_generation: int | None = None,
	) -> None:
		if not is_same_origin(url, self.provider_origin):
			return
		event_generation = self._register_event(event_generation)
		headers = getattr(request, 'headers', {}) or {}
		user_agent = headers.get('user-agent') or headers.get('User-Agent')
		origin = headers.get('origin') or headers.get('Origin')
		if isinstance(user_agent, str) and user_agent and not self.user_agent:
			self.user_agent = user_agent
		if isinstance(origin, str) and origin and is_same_origin(origin, self.provider_origin) and not self.origin:
			self.origin = origin
		if path in self.user_info_paths:
			authorization = headers.get('authorization') or headers.get('Authorization')
			if isinstance(authorization, str) and authorization.lower().startswith('bearer '):
				token = authorization[7:].strip()
				if token and event_generation > self.token_event_generation and not self.token_is_current():
					self.access_token = token
					self.token_type = 'Bearer'  # nosec B105
					self.access_expires_at = None
					self._mark_new_token(event_generation)
					self._signal_if_ready()

	async def on_response(self, response) -> None:
		try:
			url = response.url
			if not is_same_origin(url, self.provider_origin):
				return
			arrival_generation = self._next_event_generation()
			path = urlparse(url).path
			self._capture_request_headers(
				getattr(response, 'request', None), url, path, event_generation=arrival_generation
			)
			if path in self.auth_paths and response.status == 200:
				bundle = parse_auth_bundle(await response.json())
				if bundle:
					self.update_from_bundle(bundle, arrival_generation=arrival_generation)
			elif path in self.user_info_paths and response.status == 200:
				profile = parse_user_self_profile(await response.json())
				if profile:
					self.set_user_profile(profile)
		except Exception as exc:  # nosec B110
			self.error = safe_error_text(exc)

	def on_request(self, request) -> None:
		try:
			url = request.url
			if not is_same_origin(url, self.provider_origin):
				return
			event_generation = self._next_event_generation()
			self._capture_request_headers(request, url, urlparse(url).path, event_generation=event_generation)
		except Exception as exc:  # nosec B110
			self.error = safe_error_text(exc)

	def attach(self, page: Any) -> None:
		page.on('response', self._response_handler)
		page.on('request', self._request_handler)
		self._detached = False

	def detach(self, page: Any) -> None:
		if self._detached:
			return
		self._detached = True
		page.remove_listener('response', self._response_handler)
		page.remove_listener('request', self._request_handler)


@dataclass
class CheckinResponseCollector:
	"""收集钱包/个人资料页按钮触发的 POST 签到响应。"""

	responses: list[tuple[int, object | None, str | None]] = field(default_factory=list)
	provider_origin: str | None = None
	checkin_path: str = CHECKIN_RESPONSE_PATH
	error: str | None = None
	_handler: Any = field(init=False, repr=False)

	def __post_init__(self):
		self._handler = self.on_response

	async def on_response(self, response) -> None:
		try:
			url = response.url
			if not is_same_origin(url, self.provider_origin):
				return
			path = urlparse(url).path
			method = str(response.request.method).upper()
			if path != self.checkin_path or method != 'POST':
				return
			payload: object | None = None
			parse_error: str | None = None
			try:
				payload = await response.json()
			except Exception as exc:  # nosec B110
				parse_error = safe_error_text(exc)
			self.responses.append((response.status, payload, parse_error))
		except Exception as exc:  # nosec B110
			self.error = safe_error_text(exc)

	def attach(self, page: Any) -> None:
		page.on('response', self._handler)

	def detach(self, page: Any) -> None:
		page.remove_listener('response', self._handler)


@dataclass
class AuthenticatedBrowserSession:
	"""保持浏览器上下文打开，直到新版 NewAPI 签到与签到后余额查询完成。"""

	context: Any
	page: Any
	capture: AuthCapture

	async def close(self) -> None:
		try:
			self.capture.detach(self.page)
		except Exception:  # nosec B110
			pass
		try:
			await self.context.close()
		except Exception as exc:  # nosec B110
			debug_print(f'[INFO] Failed to close browser context: {safe_error_text(exc)}')


@dataclass(frozen=True)
class BrowserLoginSettings:
	headless: bool
	humanize: bool
	wait_timeout_ms: int
	profile_dir: Path
	cloakbrowser_binary_path: str | None
	persist_profile: bool


def _env_bool(name: str, default: bool) -> bool:
	raw = os.getenv(name)
	if raw is None:
		return default
	return raw.strip().lower() in {'1', 'true', 'yes', 'on'}


def load_browser_login_settings(
	account_name: str, provider: str, *, persist_profile: bool = True
) -> BrowserLoginSettings:
	profile_base = Path(os.getenv('CHECKIN_BROWSER_PROFILE_DIR', '.browser_profiles'))
	profile_dir = profile_base / provider / account_name
	humanize = _env_bool('CHECKIN_HUMANIZE', True)
	if provider == 'agentrouter':
		humanize = _env_bool('CHECKIN_HUMANIZE_AGENTROUTER', humanize)
	return BrowserLoginSettings(
		headless=_env_bool('CHECKIN_HEADLESS', True),
		humanize=humanize,
		wait_timeout_ms=int(os.getenv('CHECKIN_WAIT_TIMEOUT_MS', str(DEFAULT_TIMEOUT_MS))),
		profile_dir=profile_dir,
		cloakbrowser_binary_path=os.getenv('CLOAKBROWSER_BINARY_PATH', '').strip() or None,
		persist_profile=persist_profile,
	)


def _ensure_binary_path(settings: BrowserLoginSettings) -> None:
	if settings.cloakbrowser_binary_path:
		os.environ['CLOAKBROWSER_BINARY_PATH'] = settings.cloakbrowser_binary_path


class _EphemeralBrowserContext:
	def __init__(self, context: BrowserContext, browser) -> None:
		self._context = context
		self._browser = browser

	def __getattr__(self, name: str):
		return getattr(self._context, name)

	async def close(self, *args, **kwargs) -> None:
		try:
			await self._context.close(*args, **kwargs)
		finally:
			await self._browser.close()


async def launch_login_context(settings: BrowserLoginSettings, *, use_proxy: bool = False) -> Any:
	_ensure_binary_path(settings)

	launch_kwargs: dict = {
		'headless': settings.headless,
		'humanize': settings.humanize,
		'viewport': {'width': 1920, 'height': 1080},
	}
	if settings.humanize:
		launch_kwargs['human_preset'] = 'careful'

	proxy = get_playwright_proxy(use_proxy=use_proxy)
	if proxy:
		launch_kwargs['proxy'] = proxy
		print('[INFO] Browser proxy enabled')
	elif use_proxy:
		print('[WARN] Provider requires proxy but CHECKIN_PROXY_URL is not set')

	if settings.persist_profile:
		from cloakbrowser import launch_persistent_context_async

		settings.profile_dir.mkdir(parents=True, exist_ok=True)
		return await launch_persistent_context_async(str(settings.profile_dir), **launch_kwargs)

	from cloakbrowser import launch_async

	context_kwargs = {'viewport': launch_kwargs.pop('viewport')}
	browser = await launch_async(**launch_kwargs)
	try:
		context = await browser.new_context(**context_kwargs)
	except Exception:
		try:
			await browser.close()
		except Exception:  # nosec B110
			pass
		raise
	return _EphemeralBrowserContext(context, browser)


def get_screenshot_dir() -> Path:
	return Path(os.getenv('CHECKIN_SCREENSHOT_DIR', DEFAULT_SCREENSHOT_DIR))


def _sanitize_screenshot_part(value: str) -> str:
	cleaned = re.sub(r'[^\w.-]+', '_', value.strip())
	return cleaned or 'unknown'


async def save_login_screenshot(
	page: Page,
	provider: str,
	account_name: str,
	label: str,
) -> Path | None:
	if not is_debug_enabled():
		return None

	screenshot_dir = get_screenshot_dir()
	screenshot_dir.mkdir(parents=True, exist_ok=True)
	timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
	filename = (
		f'{_sanitize_screenshot_part(provider)}_{_sanitize_screenshot_part(account_name)}'
		f'_{timestamp}_{_sanitize_screenshot_part(label)}.png'
	)
	path = screenshot_dir / filename
	try:
		await page.screenshot(path=str(path), full_page=True, timeout=15_000)
		_pending_notify_screenshots.append(path)
		print(f'[INFO] Screenshot saved: {path}')
		return path
	except Exception as exc:
		print(f'[WARN] Failed to save screenshot ({label}): {safe_error_text(exc)}')
		return None


def take_pending_screenshots() -> list[Path]:
	"""取出待推送的登录截图列表并清空缓存。"""
	paths = list(_pending_notify_screenshots)
	_pending_notify_screenshots.clear()
	return paths


async def prepare_browser_page(page: Page) -> None:
	await setup_popup_guard(page)


async def wait_for_site_ready(page: Page, timeout_ms: int = WAF_READY_TIMEOUT_MS) -> None:
	"""等待 WAF 通过并关闭弹窗。"""
	waf_timeout = min(timeout_ms, WAF_READY_TIMEOUT_MS)
	await page.wait_for_load_state('domcontentloaded', timeout=waf_timeout)
	try:
		await page.wait_for_function(_SITE_READY_JS, timeout=waf_timeout)
	except Exception:
		await asyncio.sleep(3)
	closed = await dismiss_popups(page)
	if closed:
		print(f'[INFO] Dismissed {closed} popup dialog(s)')


async def _wait_for_optional_load_state(page: Page, state: str, timeout_ms: int) -> bool:
	try:
		await page.wait_for_load_state(cast(Any, state), timeout=timeout_ms)
		return True
	except Exception as exc:  # nosec B110
		debug_print(f'[INFO] Optional load state "{state}" not reached within {timeout_ms}ms: {safe_error_text(exc)}')
		return False


async def _settle_page(page: Page, delay_seconds: float, networkidle_timeout_ms: int) -> None:
	await asyncio.sleep(delay_seconds)
	await _wait_for_optional_load_state(page, 'networkidle', networkidle_timeout_ms)


async def _wait_for_login_shell(page: Page, timeout_ms: int) -> bool:
	shell_timeout = min(timeout_ms, 60_000)
	try:
		await page.wait_for_function(_LOGIN_SHELL_READY_JS, timeout=shell_timeout)
		return True
	except Exception:  # nosec B110
		return False


async def navigate_login_page(
	page: Page,
	login_url: str,
	timeout_ms: int,
	*,
	provider: str = '',
	account_name: str = '',
) -> None:
	"""预热站点、导航登录页并等待 SPA 渲染完成。"""
	from urllib.parse import urlparse

	parsed = urlparse(login_url)
	base_url = f'{parsed.scheme}://{parsed.netloc}/'
	attempt_timeout = min(timeout_ms, 60_000)

	try:
		print(f'[INFO] Warming up {redact_text(base_url)} before login')
		await page.goto(base_url, wait_until='load', timeout=attempt_timeout)
		await _settle_page(page, 3, 15_000)
		closed = await dismiss_popups(page)
		if closed:
			print(f'[INFO] Dismissed {closed} popup dialog(s) during warmup')
	except Exception as exc:
		print(f'[WARN] Warmup navigation failed: {safe_error_text(exc)}')

	for attempt in range(3):
		print(f'[INFO] Navigating login page (attempt {attempt + 1}/3): {redact_text(login_url)}')
		await page.goto(login_url, wait_until='load', timeout=attempt_timeout)
		await _settle_page(page, 5, 20_000)

		if await _wait_for_login_shell(page, attempt_timeout):
			await wait_for_site_ready(page, timeout_ms)
			if await page.evaluate(_LOGIN_SHELL_READY_JS):
				return

		print(f'[WARN] Login page shell not ready on attempt {attempt + 1}')
		await _log_login_page_state(page)
		if provider and account_name:
			await save_login_screenshot(page, provider, account_name, f'login-shell-attempt-{attempt + 1}')
		if attempt < 2:
			await asyncio.sleep(5)
			try:
				await page.reload(wait_until='load', timeout=attempt_timeout)
			except Exception:  # nosec B110
				pass

	raise TimeoutError(f'Login page never rendered: {login_url}')


async def has_session_cookie(page: Page) -> bool:
	cookies = await page.context.cookies()
	return any(c.get('name') == SESSION_COOKIE_NAME and c.get('value') for c in cookies)


def _extract_user_profile(payload: object) -> dict | None:
	if not isinstance(payload, dict):
		return None
	data = payload.get('data')
	if payload.get('success') is True and isinstance(data, dict) and data.get('id'):
		return data
	if payload.get('id'):
		return payload
	return None


async def _parse_user_self_response(
	response,
	*,
	expected_origin: str | None = None,
	user_info_paths: tuple[str, ...] = (USER_SELF_API_SUFFIX,),
) -> dict | None:
	if not is_same_origin(response.url, expected_origin):
		return None
	path = urlparse(response.url).path
	if path not in user_info_paths or response.status != 200:
		return None
	try:
		payload = await response.json()
	except Exception:  # nosec B110
		return None
	return _extract_user_profile(payload)


async def is_logged_in(page: Page) -> bool:
	"""快速判断：是否已进入控制台，或仍停留在登录页。"""
	url = page.url.lower()
	if any(path in url for path in LOGGED_IN_PATHS):
		return True
	if any(marker in url for marker in SIGN_IN_PATH_MARKERS):
		return False

	try:
		if await page.locator('.semi-card button:has(.semi-icon-mail)').first.is_visible():
			return False
	except Exception:  # nosec B110
		pass
	return False


async def wait_for_session_cookie(page: Page, timeout_ms: int = SESSION_WAIT_TIMEOUT_MS) -> bool:
	deadline = time.monotonic() + timeout_ms / 1000
	while time.monotonic() < deadline:
		if await has_session_cookie(page):
			return True
		await asyncio.sleep(0.5)
	return False


async def wait_for_logged_in(page: Page, timeout_ms: int = SESSION_WAIT_TIMEOUT_MS) -> bool:
	deadline = time.monotonic() + timeout_ms / 1000
	while time.monotonic() < deadline:
		if await is_logged_in(page):
			return True
		await asyncio.sleep(0.5)
	return False


async def verify_browser_login(
	page: Page,
	console_url: str,
	timeout_ms: int,
	*,
	page_urls: tuple[str, ...] = (),
	capture: AuthCapture | None = None,
	expected_origin: str | None = None,
	user_info_paths: tuple[str, ...] = (USER_SELF_API_SUFFIX,),
) -> dict | None:
	"""用配置的用户信息接口确认登录用户；只信任同域网络响应。

	新版 NewAPI 会尝试钱包/个人资料页以触发前端 refresh；旧版仍按 /console 验证。
	"""
	verify_timeout = min(timeout_ms, SESSION_WAIT_TIMEOUT_MS)
	profile_label = user_info_paths[0] if user_info_paths else USER_SELF_API_SUFFIX
	if capture is not None:
		urls = tuple(dict.fromkeys((*page_urls, console_url)))
		print(f'[INFO] Verifying login via {profile_label}')
		for url in urls:
			if capture.token_is_valid():
				break
			try:
				await page.goto(url, wait_until='domcontentloaded', timeout=min(timeout_ms, 60_000))
				await wait_for_site_ready(page, min(timeout_ms, 30_000))
				await capture.wait_for_auth(min(verify_timeout, 8_000))
			except Exception as exc:  # nosec B110
				debug_print(f'[INFO] Login verification navigation failed: {safe_error_text(exc)}')

		# /api/user/self 可能比 login/refresh 的异步 response.json() 更早完成。
		if capture.user_profile and not capture.token_is_valid():
			await capture.wait_for_auth(min(verify_timeout, 2_000))
		if capture.token_is_valid():
			print(f'[INFO] Login verified via {profile_label} (bearer)')
			return capture.user_profile
		if capture.error:
			debug_print(f'[INFO] Auth capture error: {capture.error}')
		debug_print(f'[WARN] Login verification failed: current path={urlparse(page.url).path}')
		print('[WARN] Login verification failed')
		return None

	captured_profile: dict | None = None
	verified = asyncio.Event()

	async def on_response(response) -> None:
		nonlocal captured_profile
		if captured_profile is not None:
			return
		profile = await _parse_user_self_response(
			response,
			expected_origin=expected_origin,
			user_info_paths=user_info_paths,
		)
		if profile:
			captured_profile = profile
			verified.set()

	page.on('response', on_response)
	try:
		print(f'[INFO] Verifying login via {redact_text(console_url)} and {profile_label}')
		await page.goto(console_url, wait_until='load', timeout=min(timeout_ms, 60_000))
		try:
			await page.wait_for_load_state('networkidle', timeout=20_000)
		except Exception:  # nosec B110
			pass

		if captured_profile is None:
			try:
				await asyncio.wait_for(verified.wait(), timeout=verify_timeout / 1000)
			except TimeoutError:
				pass
	finally:
		page.remove_listener('response', on_response)

	if captured_profile:
		if is_debug_enabled():
			user_id = captured_profile.get('id')
			username = captured_profile.get('username', '')
			print(f'[INFO] Login verified via {profile_label}: id={user_id}, username={username}')
		else:
			print('[INFO] Login verified')
		return captured_profile

	if CONSOLE_PATH in page.url.lower():
		print(f'[WARN] Reached {CONSOLE_PATH} but {profile_label} returned no user profile')
	else:
		debug_print(f'[WARN] Login verification failed: current path={urlparse(page.url).path}')
	print('[WARN] Login verification failed')
	return None


async def wait_for_waf_ready(page: Page, timeout_ms: int = WAF_READY_TIMEOUT_MS) -> None:
	await wait_for_site_ready(page, timeout_ms)


async def _first_visible_locator(page: Page, selectors: tuple[str, ...]) -> Locator | None:
	for selector in selectors:
		locator = page.locator(selector).first
		try:
			if await locator.is_visible():
				return locator
		except Exception:  # nosec B112
			continue
	return None


async def _is_email_form_visible(page: Page) -> bool:
	return await _first_visible_locator(page, USERNAME_SELECTORS) is not None


async def _dismiss_blocking_overlays(page: Page) -> None:
	if await _is_email_form_visible(page):
		return
	for _ in range(3):
		closed = await dismiss_popups(page)
		if closed == 0:
			break
		await asyncio.sleep(0.3)


async def _click_locator(button: Locator) -> bool:
	try:
		await button.scroll_into_view_if_needed()
		await button.click(timeout=FORM_ACTION_TIMEOUT_MS)
		return True
	except Exception:
		try:
			await button.click(force=True, timeout=FORM_ACTION_TIMEOUT_MS)
			return True
		except Exception:  # nosec B112
			return False


async def _wait_for_login_page_ready(page: Page, timeout_ms: int) -> None:
	if await _is_email_form_visible(page):
		return

	remaining_ms = timeout_ms
	for selector in LOGIN_PAGE_READY_SELECTORS:
		if remaining_ms <= 0:
			break
		try:
			await page.locator(selector).first.wait_for(state='visible', timeout=remaining_ms)
			return
		except Exception:  # nosec B112
			continue

	for pattern in EMAIL_LOGIN_BUTTON_NAMES:
		if remaining_ms <= 0:
			break
		try:
			await page.get_by_role('button', name=pattern).first.wait_for(state='visible', timeout=remaining_ms)
			return
		except Exception:  # nosec B112
			continue


async def _click_email_login_entry(page: Page) -> bool:
	for selector in EMAIL_LOGIN_ENTRY_SELECTORS:
		buttons = page.locator(selector)
		button_count = await buttons.count()
		for index in range(button_count):
			button = buttons.nth(index)
			try:
				if await button.is_visible():
					if await _click_locator(button):
						return True
			except Exception:  # nosec B112
				continue

	for pattern in EMAIL_LOGIN_BUTTON_NAMES:
		for scope in (page.locator('.semi-card'), page):
			try:
				button = scope.get_by_role('button', name=pattern).first
				if await button.is_visible() and await _click_locator(button):
					return True
			except Exception:  # nosec B112
				continue

	return False


async def _wait_for_username_input(page: Page, timeout_ms: int) -> bool:
	if timeout_ms <= 0:
		return await _is_email_form_visible(page)

	for selector in USERNAME_SELECTORS:
		try:
			await page.locator(selector).first.wait_for(state='visible', timeout=timeout_ms)
			return True
		except Exception:  # nosec B112
			continue
	return False


async def _log_login_page_state(page: Page) -> None:
	state = await page.evaluate(
		"""() => {
			const isVisible = (el) => {
				if (!el || !el.isConnected) return false;
				const style = window.getComputedStyle(el);
				if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity) === 0) return false;
				const rect = el.getBoundingClientRect();
				return rect.width > 0 && rect.height > 0;
			};
			const buttons = [...document.querySelectorAll('button')]
				.filter(isVisible)
				.map((b) => (b.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 60));
			return {
				title: document.title || '',
				readyState: document.readyState,
				bodySnippet: (document.body?.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 300),
				scriptCount: document.querySelectorAll('script').length,
				hasSemiCard: !!document.querySelector('.semi-card'),
				mailEntryCount: document.querySelectorAll('.semi-card button:has(.semi-icon-mail)').length,
				usernameVisible: isVisible(document.querySelector('#username')),
				modalVisible: [...document.querySelectorAll('div[role="dialog"][aria-modal="true"]')].some(isVisible),
				buttons: buttons.slice(0, 8),
			};
		}"""
	)
	debug_print(f'[INFO] Login page state: {state}')


async def _open_email_login_form(
	page: Page,
	timeout_ms: int,
	*,
	provider: str = '',
	account_name: str = '',
) -> None:
	deadline = time.monotonic() + timeout_ms / 1000

	await _dismiss_blocking_overlays(page)
	if await _is_email_form_visible(page):
		return

	ready_timeout = min(timeout_ms, WAF_READY_TIMEOUT_MS)
	try:
		await _wait_for_login_page_ready(page, ready_timeout)
	except Exception:  # nosec B110
		pass

	while time.monotonic() < deadline:
		remaining_ms = int((deadline - time.monotonic()) * 1000)
		if remaining_ms <= 0:
			break

		await _dismiss_blocking_overlays(page)
		if await _is_email_form_visible(page):
			return

		if await _click_email_login_entry(page):
			await asyncio.sleep(1)
			wait_ms = min(remaining_ms, FORM_ACTION_TIMEOUT_MS)
			if await _wait_for_username_input(page, wait_ms):
				return

		tabs = page.locator('.semi-card .semi-tabs-tab')
		tab_count = await tabs.count()
		for index in range(tab_count):
			tab = tabs.nth(index)
			if not await tab.is_visible():
				continue
			await tab.click(timeout=EMAIL_TAB_TIMEOUT_MS)
			wait_ms = min(int((deadline - time.monotonic()) * 1000), EMAIL_TAB_TIMEOUT_MS)
			if await _wait_for_username_input(page, wait_ms):
				return

		if await page.evaluate(_OPEN_EMAIL_FORM_JS):
			await asyncio.sleep(1)
			wait_ms = min(int((deadline - time.monotonic()) * 1000), FORM_ACTION_TIMEOUT_MS)
			if await _wait_for_username_input(page, wait_ms):
				return

		await asyncio.sleep(0.5)

	remaining_ms = int((deadline - time.monotonic()) * 1000)
	if remaining_ms > 0 and await _wait_for_username_input(page, remaining_ms):
		return

	debug_print(f'[INFO] Login page path: {urlparse(page.url).path}')
	await _log_login_page_state(page)
	if provider and account_name:
		await save_login_screenshot(page, provider, account_name, 'email-form-timeout')
	raise TimeoutError(f'Cannot open email login form, selectors: {USERNAME_SELECTORS}')


async def _set_input_value(locator: Locator, value: str, timeout_ms: int) -> None:
	click_timeout = min(timeout_ms, 5000)
	try:
		await locator.click(timeout=click_timeout)
	except Exception:
		try:
			await locator.click(force=True, timeout=click_timeout)
		except Exception:  # nosec B110
			pass

	try:
		await locator.fill(value, timeout=timeout_ms)
		if await locator.input_value(timeout=2000) == value:
			return
	except Exception:  # nosec B110
		pass

	await locator.evaluate(
		"""(el, v) => {
			const setter = Object.getOwnPropertyDescriptor(
				window.HTMLInputElement.prototype, 'value'
			)?.set;
			setter?.call(el, v);
			el.dispatchEvent(new Event('input', { bubbles: true }));
			el.dispatchEvent(new Event('change', { bubbles: true }));
		}""",
		value,
	)


async def fill_email_credentials(page: Page, email: str, password: str, timeout_ms: int) -> None:
	await _dismiss_blocking_overlays(page)
	action_timeout = min(timeout_ms, FORM_ACTION_TIMEOUT_MS)

	username_input = await _first_visible_locator(page, USERNAME_SELECTORS)
	if not username_input:
		for selector in USERNAME_SELECTORS:
			locator = page.locator(selector).first
			try:
				await locator.wait_for(state='visible', timeout=action_timeout)
				username_input = locator
				break
			except Exception:  # nosec B112
				continue
	if not username_input:
		raise TimeoutError(f'Cannot find username input: {USERNAME_SELECTORS}')

	password_input = await _first_visible_locator(page, PASSWORD_SELECTORS)
	if not password_input:
		for selector in PASSWORD_SELECTORS:
			locator = page.locator(selector).first
			try:
				await locator.wait_for(state='visible', timeout=action_timeout)
				password_input = locator
				break
			except Exception:  # nosec B112
				continue
	if not password_input:
		raise TimeoutError(f'Cannot find password input: {PASSWORD_SELECTORS}')

	await _set_input_value(username_input, email, action_timeout)
	await _set_input_value(password_input, password, action_timeout)


async def submit_login_form(page: Page, timeout_ms: int) -> None:
	action_timeout = min(timeout_ms, FORM_ACTION_TIMEOUT_MS)
	submit = await _first_visible_locator(page, SUBMIT_SELECTORS)
	if not submit:
		for selector in SUBMIT_SELECTORS:
			locator = page.locator(selector).first
			try:
				await locator.wait_for(state='visible', timeout=action_timeout)
				submit = locator
				break
			except Exception:  # nosec B112
				continue
	if not submit:
		raise TimeoutError(f'Cannot find submit button: {SUBMIT_SELECTORS}')
	try:
		await submit.click(timeout=action_timeout)
	except Exception:
		await submit.click(force=True, timeout=action_timeout)
	await _wait_for_optional_load_state(page, 'domcontentloaded', action_timeout)
	await _wait_for_optional_load_state(page, 'networkidle', min(timeout_ms, 30_000))
	await wait_for_logged_in(page, SESSION_WAIT_TIMEOUT_MS)


async def login_with_email_form(
	page: Page,
	email: str,
	password: str,
	timeout_ms: int,
	*,
	provider: str = '',
	account_name: str = '',
) -> None:
	await _open_email_login_form(
		page,
		timeout_ms,
		provider=provider,
		account_name=account_name,
	)
	await fill_email_credentials(page, email, password, timeout_ms)
	await submit_login_form(page, timeout_ms)


async def get_page_metadata(page: Page) -> tuple[str | None, str | None]:
	"""读取浏览器 User-Agent 与 Origin，用于同一上下文内的 API 请求。"""
	try:
		metadata = await page.evaluate('() => ({userAgent: navigator.userAgent, origin: location.origin})')
		if isinstance(metadata, dict):
			user_agent = metadata.get('userAgent')
			origin = metadata.get('origin')
			return (
				user_agent if isinstance(user_agent, str) and user_agent else None,
				origin if isinstance(origin, str) and origin else None,
			)
	except Exception as exc:  # nosec B110
		debug_print(f'[INFO] Failed to read page metadata: {safe_error_text(exc)}')
	return None, None


async def open_checkin_page(page: Any, urls: tuple[str, ...], timeout_ms: int) -> str | None:
	"""依次打开钱包/个人资料等签到页，返回成功打开的路径。"""
	for url in urls:
		path = urlparse(url).path
		try:
			await page.goto(url, wait_until='domcontentloaded', timeout=min(timeout_ms, 30_000))
			await wait_for_site_ready(page, min(timeout_ms, 20_000))
			return path
		except Exception as exc:  # nosec B110
			debug_print(f'[INFO] Check-in page unavailable ({path}): {safe_error_text(exc)}')
	return None


async def find_checkin_button(page: Any, timeout_ms: int = 8_000) -> Any:
	"""按精确可访问名称查找签到按钮，跳过已签到、加载中与卡片折叠按钮。"""
	deadline = time.monotonic() + max(1, timeout_ms) / 1000
	while True:
		try:
			buttons = page.get_by_role('button')
			for index in range(await buttons.count()):
				button = buttons.nth(index)
				if not await button.is_visible():
					continue
				label = re.sub(r'\s+', ' ', (await button.inner_text()).strip()).casefold()
				if label in CHECKED_IN_LABELS or label not in CHECKIN_ACTION_LABELS:
					continue
				if not await button.is_enabled():
					continue
				aria_disabled = await button.get_attribute('aria-disabled')
				if isinstance(aria_disabled, str) and aria_disabled.lower() == 'true':
					continue
				return button
		except Exception as exc:  # nosec B112
			debug_print(f'[INFO] Check-in button scan failed: {safe_error_text(exc)}')

		if time.monotonic() >= deadline:
			return None
		await asyncio.sleep(0.5)


async def click_checkin_button(page: Any, timeout_ms: int = 8_000) -> bool:
	button = await find_checkin_button(page, timeout_ms)
	if button is None:
		return False
	try:
		await button.scroll_into_view_if_needed(timeout=min(timeout_ms, 5_000))
		await button.click(timeout=min(timeout_ms, 10_000))
		return True
	except Exception as exc:  # nosec B112
		debug_print(f'[INFO] Check-in button click failed: {safe_error_text(exc)}')
		return False
