#!/usr/bin/env python3
"""
配置管理模块
"""

import json
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Literal
from urllib.parse import urlparse

from utils.newapi import safe_error_text

CheckinMode = Literal['legacy', 'newapi', 'automatic']
_CHECKIN_MODES = frozenset({'legacy', 'newapi', 'automatic'})
_MISSING = object()
_SAFE_PATH = re.compile(r'^/(?!/)[^\s\\@?#]*$')
_SAFE_HEADER_NAME = re.compile(r'^[A-Za-z0-9-]+$')


def _canonical_domain(value: object) -> str:
	"""只接受无 userinfo、无 path/query 的绝对 origin，并统一大小写与默认端口。"""
	if not isinstance(value, str) or not value.strip():
		raise ValueError('domain must be a non-empty absolute http(s) URL')
	parsed = urlparse(value.strip())
	scheme = parsed.scheme.lower()
	if scheme not in {'http', 'https'} or not parsed.hostname:
		raise ValueError('domain must be an absolute http(s) URL with a host')
	if parsed.username or parsed.password or parsed.query or parsed.fragment:
		raise ValueError('domain must not contain credentials, query or fragment')
	if parsed.path not in ('', '/'):
		raise ValueError('domain must not contain a path')
	try:
		port = parsed.port
	except ValueError as exc:
		raise ValueError('domain has an invalid port') from exc

	host = parsed.hostname.lower()
	default_port = 443 if scheme == 'https' else 80
	netloc = f'[{host}]' if ':' in host else host
	if port is not None and port != default_port:
		netloc = f'{netloc}:{port}'
	return f'{scheme}://{netloc}'


def _validate_path(value: object, field_name: str, *, allow_none: bool = True) -> str | None:
	if value is None and allow_none:
		return None
	if not isinstance(value, str) or not _SAFE_PATH.match(value.strip()):
		raise ValueError(f'{field_name} must be a same-origin relative path')
	return value.strip()


def _normalize_paths(value: object, default: tuple[str, ...] = ()) -> tuple[str, ...]:
	"""把 PROVIDERS JSON 中的路径数组规范化为去重且保序的 tuple。"""
	if value is None:
		return ()
	if isinstance(value, str):
		return (_validate_path(value, 'path', allow_none=False) or '',)
	if isinstance(value, (list, tuple)):
		paths: list[str] = []
		for item in value:
			path = _validate_path(item, 'path', allow_none=False)
			if path and path not in paths:
				paths.append(path)
		return tuple(paths)
	raise ValueError('path lists must be null, a string, or an array of same-origin relative paths')


def _value_or_default(data: dict, key: str, default):
	value = data.get(key, _MISSING)
	return default if value is _MISSING or value is None else value


def _optional_value(data: dict, key: str, default):
	"""保留显式 null，用于清空可选路径；缺省时才继承默认值。"""
	value = data.get(key, _MISSING)
	return default if value is _MISSING else value


def _bool_or_default(data: dict, key: str, default: bool) -> bool:
	value = _value_or_default(data, key, default)
	if isinstance(value, bool):
		return value
	if isinstance(value, (int, float)) and value in (0, 1):
		return bool(value)
	raise ValueError(f'{key} must be a boolean')


@dataclass
class ProviderConfig:
	"""Provider 配置"""

	name: str
	domain: str
	login_path: str = '/login'
	sign_in_path: str | None = '/api/user/sign_in'
	user_info_path: str = '/api/user/self'
	api_user_key: str = 'new-api-user'
	bypass_method: Literal['waf_cookies'] | None = None
	waf_cookie_names: List[str] | None = None
	use_proxy: bool = False
	persist_profile: bool = False
	# 新版 NewAPI：浏览器登录取得短期 Bearer，先 GET 签到状态，再 POST /api/user/checkin。
	check_in_mode: CheckinMode = 'legacy'
	check_in_mode_explicit: bool = field(default=False, repr=False)
	login_paths: tuple[str, ...] = ()
	login_api_path: str | None = '/api/user/login'
	status_path: str | None = None
	refresh_path: str | None = None
	checkin_path: str | None = None
	checkin_status_path: str | None = None
	checkin_page_paths: tuple[str, ...] = ()
	ui_checkin_enabled: bool = False
	quota_per_unit: int = 500_000

	def __post_init__(self):
		if self.check_in_mode not in _CHECKIN_MODES:
			raise ValueError(f'Invalid check_in_mode: {self.check_in_mode}')
		if not isinstance(self.api_user_key, str) or not _SAFE_HEADER_NAME.fullmatch(self.api_user_key):
			raise ValueError('api_user_key must be a valid header name')
		if self.bypass_method not in (None, 'waf_cookies'):
			raise ValueError('bypass_method must be null or "waf_cookies"')
		if isinstance(self.quota_per_unit, bool) or not isinstance(self.quota_per_unit, (int, float)):
			raise ValueError('quota_per_unit must be a positive number')
		if self.quota_per_unit <= 0:
			raise ValueError('quota_per_unit must be a positive number')
		self.quota_per_unit = int(self.quota_per_unit)

		self.domain = _canonical_domain(self.domain)
		self.login_path = _validate_path(self.login_path, 'login_path', allow_none=False) or '/login'
		self.sign_in_path = _validate_path(self.sign_in_path, 'sign_in_path')
		self.user_info_path = (
			_validate_path(self.user_info_path, 'user_info_path', allow_none=False) or '/api/user/self'
		)
		self.login_api_path = _validate_path(self.login_api_path, 'login_api_path')
		self.status_path = _validate_path(self.status_path, 'status_path')
		self.refresh_path = _validate_path(self.refresh_path, 'refresh_path')
		self.checkin_path = _validate_path(self.checkin_path, 'checkin_path')
		self.checkin_status_path = _validate_path(self.checkin_status_path, 'checkin_status_path')
		self.login_paths = _normalize_paths(self.login_paths, (self.login_path,))
		self.checkin_page_paths = _normalize_paths(self.checkin_page_paths)

		required_waf_cookies = set()
		if self.waf_cookie_names is not None:
			if not isinstance(self.waf_cookie_names, List):
				raise ValueError('waf_cookie_names must be null or an array of cookie names')
			for item in self.waf_cookie_names:
				if not isinstance(item, str) or not item.strip():
					raise ValueError('waf_cookie_names contains an invalid cookie name')
				required_waf_cookies.add(item.strip())

		if not required_waf_cookies:
			self.bypass_method = None

		self.waf_cookie_names = list(required_waf_cookies)

	@classmethod
	def from_dict(cls, name: str, data: dict, *, defaults: 'ProviderConfig | None' = None) -> 'ProviderConfig':
		"""同名 provider 可以只覆盖 domain 之外的字段；显式 null 对可选路径表示清空。"""
		domain_value = data.get('domain', _MISSING)
		if domain_value is _MISSING:
			if defaults is None:
				raise ValueError('domain is required for a new provider')
			domain = defaults.domain
		else:
			domain = _canonical_domain(domain_value)

		login_path_value = data.get('login_path', _MISSING)
		if login_path_value is _MISSING or login_path_value is None:
			login_path = defaults.login_path if defaults else '/login'
		else:
			login_path = login_path_value
		login_paths_value = data.get('login_paths', _MISSING)
		if login_paths_value is _MISSING:
			if 'login_path' in data and login_path_value is not None and defaults is not None:
				# 只覆盖 login_path 时，浏览器登录候选路径自动跟随，避免 WAF 预热与登录页不一致。
				login_paths_value = (login_path,)
			else:
				login_paths_value = defaults.login_paths if defaults else (login_path,)

		mode_value = data.get('check_in_mode', _MISSING)
		if mode_value is _MISSING or mode_value is None:
			mode = defaults.check_in_mode if defaults else 'legacy'
			mode_explicit = defaults.check_in_mode_explicit if defaults else False
		else:
			mode = mode_value
			mode_explicit = True
		if mode not in _CHECKIN_MODES:
			raise ValueError(f'Invalid check_in_mode: {mode}')

		quota_value = data.get('quota_per_unit', _MISSING)
		if isinstance(quota_value, bool):
			raise ValueError('quota_per_unit must be a positive number')
		quota_default = defaults.quota_per_unit if defaults else 500_000
		quota_per_unit = quota_default if quota_value is _MISSING or quota_value is None else int(quota_value)

		return cls(
			name=name,
			domain=domain,
			login_path=login_path,
			sign_in_path=_optional_value(
				data, 'sign_in_path', defaults.sign_in_path if defaults else '/api/user/sign_in'
			),
			user_info_path=_value_or_default(
				data, 'user_info_path', defaults.user_info_path if defaults else '/api/user/self'
			),
			api_user_key=_value_or_default(data, 'api_user_key', defaults.api_user_key if defaults else 'new-api-user'),
			bypass_method=_optional_value(data, 'bypass_method', defaults.bypass_method if defaults else None),
			waf_cookie_names=_optional_value(data, 'waf_cookie_names', defaults.waf_cookie_names if defaults else None),
			use_proxy=_bool_or_default(data, 'use_proxy', defaults.use_proxy if defaults else False),
			persist_profile=_bool_or_default(data, 'persist_profile', defaults.persist_profile if defaults else False),
			check_in_mode=mode,
			check_in_mode_explicit=mode_explicit,
			login_paths=_normalize_paths(login_paths_value, (login_path,)),
			login_api_path=_optional_value(
				data, 'login_api_path', defaults.login_api_path if defaults else '/api/user/login'
			),
			status_path=_optional_value(data, 'status_path', defaults.status_path if defaults else None),
			refresh_path=_optional_value(data, 'refresh_path', defaults.refresh_path if defaults else None),
			checkin_path=_optional_value(data, 'checkin_path', defaults.checkin_path if defaults else None),
			checkin_status_path=_optional_value(
				data, 'checkin_status_path', defaults.checkin_status_path if defaults else None
			),
			checkin_page_paths=_normalize_paths(
				_optional_value(data, 'checkin_page_paths', defaults.checkin_page_paths if defaults else ())
			),
			ui_checkin_enabled=_bool_or_default(
				data, 'ui_checkin_enabled', defaults.ui_checkin_enabled if defaults else False
			),
			quota_per_unit=quota_per_unit,
		)

	def needs_waf_cookies(self) -> bool:
		"""判断是否需要获取 WAF cookies"""
		return self.bypass_method == 'waf_cookies'

	def needs_manual_check_in(self) -> bool:
		"""仅 legacy 策略需要手动调用旧版签到接口。"""
		return self.get_check_in_strategy() == 'legacy'

	def needs_newapi_check_in(self) -> bool:
		"""判断是否需要走新版 NewAPI 的 GET/POST /api/user/checkin 流程"""
		return self.get_check_in_strategy() == 'newapi' and self.checkin_path is not None

	def get_check_in_strategy(self) -> CheckinMode:
		"""显式 mode 优先；旧配置只用 sign_in_path=null 表示自动签到。"""
		if self.check_in_mode_explicit:
			return self.check_in_mode
		if self.sign_in_path is None:
			return 'automatic'
		if self.check_in_mode == 'newapi' and self.checkin_path is not None:
			return 'newapi'
		return 'legacy'


@dataclass
class AppConfig:
	"""应用配置"""

	providers: Dict[str, ProviderConfig]

	@classmethod
	def load_from_env(cls) -> 'AppConfig':
		"""从环境变量加载配置"""
		providers = {
			'anyrouter': ProviderConfig(
				name='anyrouter',
				domain='https://anyrouter.top',
				login_path='/sign-in',
				login_paths=('/sign-in', '/login'),
				sign_in_path='/api/user/sign_in',
				user_info_path='/api/user/self',
				api_user_key='new-api-user',
				bypass_method='waf_cookies',
				waf_cookie_names=['acw_tc', 'cdn_sec_tc', 'acw_sc__v2'],
				use_proxy=False,
				persist_profile=True,
				check_in_mode='newapi',
				check_in_mode_explicit=True,
				login_api_path='/api/user/login',
				status_path='/api/status',
				refresh_path='/api/user/auth/refresh',
				checkin_path='/api/user/checkin',
				checkin_status_path='/api/user/checkin',
				checkin_page_paths=('/wallet', '/profile', '/console/topup', '/console/personal'),
				ui_checkin_enabled=True,
			),
			'anyrouter_legacy': ProviderConfig(
				name='anyrouter_legacy',
				domain='https://anyrouter.top',
				login_path='/login',
				login_paths=('/login',),
				sign_in_path='/api/user/sign_in',
				user_info_path='/api/user/self',
				api_user_key='new-api-user',
				bypass_method='waf_cookies',
				waf_cookie_names=['acw_tc', 'cdn_sec_tc', 'acw_sc__v2'],
				use_proxy=False,
				persist_profile=True,
				check_in_mode='legacy',
				check_in_mode_explicit=True,
				login_api_path=None,
			),
			'agentrouter': ProviderConfig(
				name='agentrouter',
				domain='https://agentrouter.org',
				login_path='/login',
				login_paths=('/login',),
				sign_in_path=None,  # 无需签到接口，查询用户信息时自动完成签到
				user_info_path='/api/user/self',
				api_user_key='new-api-user',
				bypass_method='waf_cookies',
				waf_cookie_names=['acw_tc'],
				use_proxy=True,
				persist_profile=False,
				check_in_mode='automatic',
				check_in_mode_explicit=True,
				login_api_path=None,
			),
		}

		providers_str = os.getenv('PROVIDERS')
		if providers_str:
			try:
				providers_data = json.loads(providers_str)

				if not isinstance(providers_data, dict):
					print('[WARNING] PROVIDERS must be a JSON object, ignoring custom providers')
					return cls(providers=providers)

				loaded = 0
				for name, provider_data in providers_data.items():
					try:
						if not isinstance(provider_data, dict):
							raise ValueError('provider config must be a JSON object')
						providers[name] = ProviderConfig.from_dict(
							name,
							provider_data,
							defaults=providers.get(name),
						)
						loaded += 1
					except Exception as e:
						print(f'[WARNING] Failed to parse provider "{name}" ({safe_error_text(e)}), skipping')
						# 任何无效的同名覆盖都 fail closed，避免继续使用内置域名或路径。
						providers.pop(name, None)

				print(f'[INFO] Loaded {loaded}/{len(providers_data)} custom provider(s) from PROVIDERS')
			except json.JSONDecodeError as e:
				print(f'[WARNING] Failed to parse PROVIDERS environment variable: {safe_error_text(e)}, using defaults')
			except Exception as e:
				print(f'[WARNING] Error loading PROVIDERS: {safe_error_text(e)}, using defaults')

		return cls(providers=providers)

	def get_provider(self, name: str) -> ProviderConfig | None:
		"""获取指定 provider 配置"""
		return self.providers.get(name)


@dataclass
class AccountConfig:
	"""账号配置"""

	cookies: dict | str | None
	api_user: str | None = None
	provider: str = 'anyrouter'
	name: str | None = None
	email: str | None = None
	password: str | None = None
	username: str | None = None

	@classmethod
	def from_dict(cls, data: dict, index: int) -> 'AccountConfig':
		"""从字典创建 AccountConfig"""
		provider = data.get('provider', 'anyrouter')
		name = data.get('name', f'Account {index + 1}')

		return cls(
			cookies=data.get('cookies'),
			api_user=data.get('api_user'),
			provider=provider,
			name=name if name else None,
			email=data.get('email'),
			password=data.get('password'),
			username=data.get('username'),
		)

	def has_login_credentials(self) -> bool:
		"""是否配置了新版 NewAPI 支持的用户名/邮箱密码登录"""
		return bool(self.login_identifier() and self.password)

	def login_identifier(self) -> str | None:
		"""账号密码登录标识；username 优先，兼容原有 email 字段。"""
		return self.username or self.email

	def get_display_name(self, index: int) -> str:
		"""获取显示名称"""
		return self.name if self.name else f'Account {index + 1}'


def load_accounts_config() -> list[AccountConfig] | None:
	"""从环境变量加载账号配置"""
	accounts_str = os.getenv('ANYROUTER_ACCOUNTS')
	if not accounts_str:
		print('ERROR: ANYROUTER_ACCOUNTS environment variable not found')
		return None

	try:
		accounts_data = json.loads(accounts_str)
	except json.JSONDecodeError as e:
		print(f'ERROR: ANYROUTER_ACCOUNTS JSON 解析失败: {safe_error_text(e)}')
		print('HINT: 常见原因 - 末尾多余逗号、使用了单引号、包含注释、或换行格式问题')
		return None

	try:
		if not isinstance(accounts_data, list):
			print('ERROR: Account configuration must use array format [{}]')
			return None

		accounts = []
		for i, account_dict in enumerate(accounts_data):
			if not isinstance(account_dict, dict):
				print(f'ERROR: Account {i + 1} configuration format is incorrect')
				return None

			login_identifier = account_dict.get('username') or account_dict.get('email')
			has_login = bool(login_identifier and account_dict.get('password'))
			if 'api_user' not in account_dict and not has_login:
				print(
					f'ERROR: Account {i + 1} missing required field (api_user) - only account/password login can omit it'
				)
				return None

			has_cookies = 'cookies' in account_dict and account_dict['cookies']
			if not has_cookies and not has_login:
				print(f'ERROR: Account {i + 1} must have either cookies or account/password')
				return None

			if 'name' in account_dict and not account_dict['name']:
				print(f'ERROR: Account {i + 1} name field cannot be empty')
				return None

			accounts.append(AccountConfig.from_dict(account_dict, i))

		return accounts
	except Exception as e:
		print(f'ERROR: Account configuration format is incorrect: {safe_error_text(e)}')
		return None
