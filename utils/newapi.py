"""新版 NewAPI 的认证、签到状态与响应解析。

这里只放不依赖浏览器或 HTTP 客户端的纯函数，便于用 mock 数据覆盖新版
``/api/user/checkin`` 的状态、奖励和重复签到语义。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, cast

JsonObject = dict[str, Any]

DEFAULT_QUOTA_PER_UNIT = 500_000
ALREADY_CHECKED_IN_MARKERS = (
	'already checked in today',
	'already checked',
	'already signed',
	'today already',
	'今日已签到',
	'已经签到',
	'已签到',
	'重复签到',
)
TURNSTILE_MARKERS = (
	'turnstile token is empty',
	'turnstile verification failed',
	'turnstile is enabled',
	'turnstile',
	'人机验证',
)
FEATURE_DISABLED_MARKERS = (
	'check-in feature is not enabled',
	'签到功能未开启',
	'签到未开启',
)
_SECRET_KEYS = (
	r'password|passwd|pwd|secret|access_token|refresh_token|turnstile_token|turnstile|api_key|token|'  # nosec B105
	r'session|acw_tc|cdn_sec_tc|acw_sc__v2|authorization|x-auth-session|cookie|set-cookie|'
	r'device_key|key|webhook|pushplus_token|server_push_key|telegram_token|bark_key'
)
_SENSITIVE_PATTERNS = (
	(re.compile(r'(?i)\bBearer\s+\S+'), 'Bearer [redacted]'),
	(re.compile(r'(?i)\b(Authorization|X-Auth-Session|Cookie|Set-Cookie)\s*[:=]\s*[^\r\n]*'), r'\1: [redacted]'),
	(re.compile(r'(?i)\bhttps?://[^\s/@]+:[^\s/@]+@'), 'https://[redacted]@'),
	(re.compile(r'(?i)(/bot)[A-Za-z0-9_:.-]{8,}'), r'\1[redacted]'),
	(re.compile(r'(?i)/[A-Za-z0-9_.-]{20,}(?=/|[?&#\s]|$)'), '/[redacted]'),
	(re.compile(r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b'), '[redacted-jwt]'),
	(
		re.compile(r'(?i)([\'"]?\b(?:' + _SECRET_KEYS + r')\b[\'"]?\s*[:=]\s*[\'"]?)([^\'"&,\s;}\]]+)'),
		r'\1[redacted]',
	),
	(
		re.compile(r'(?i)([\'"]?\b(?:' + _SECRET_KEYS + r')\b[\'"]?\s*[:=]\s*)([\'"])([^\'"]+)([\'"])'),
		r'\1\2[redacted]\4',
	),
	(
		re.compile(r'(?i)([?&](?:turnstile|token|access_token|refresh_token|key|api_key|device_key|webhook)=)[^&\s]+'),
		r'\1[redacted]',
	),
)


def _as_dict(value: object) -> JsonObject | None:
	return cast(JsonObject, value) if isinstance(value, dict) else None


def _as_number(value: object) -> float | None:
	if isinstance(value, bool):
		return None
	if isinstance(value, (int, float)):
		number = float(value)
	elif isinstance(value, str):
		text = value.strip()
		if not text:
			return None
		try:
			number = float(text)
		except ValueError:
			return None
	else:
		return None
	return number if math.isfinite(number) else None


def _positive_int(value: object) -> int | None:
	number = _as_number(value)
	if number is None or number <= 0:
		return None
	return int(number)


def _is_success(value: object) -> bool:
	"""兼容布尔、数字与常见的字符串成功标记；'false' / '0' 不算成功。"""
	if isinstance(value, bool):
		return value
	if isinstance(value, (int, float)):
		return value != 0
	if isinstance(value, str):
		return value.strip().lower() in {'1', 'true', 'yes', 'on', 'success', 'ok'}
	return False


def _bool_setting(data: JsonObject, key: str, default: bool) -> bool:
	value = data.get(key)
	if isinstance(value, (bool, int, float, str)):
		return _is_success(value)
	return default


def _message_text(payload: JsonObject) -> str:
	parts: list[str] = []
	for key in ('message_key', 'message', 'msg'):
		value = payload.get(key)
		if isinstance(value, str) and value.strip():
			parts.append(value.strip())
	return ' | '.join(parts)


def redact_text(text: str) -> str:
	"""移除错误消息中可能夹带的凭据，日志与通知统一使用。"""
	redacted = text
	for pattern, replacement in _SENSITIVE_PATTERNS:
		redacted = pattern.sub(replacement, redacted)
	return redacted


def safe_error_text(value: object, *, limit: int = 160) -> str:
	text = '' if value is None else str(value)
	text = re.sub(r'\s+', ' ', text).strip()
	return redact_text(text)[:limit] or 'Unknown error'


@dataclass(frozen=True)
class AuthBundle:
	access_token: str = field(repr=False)
	token_type: str = 'Bearer'
	access_expires_at: int | None = None
	auth_session_id: str | None = field(default=None, repr=False)
	user_id: str | None = None
	user_profile: JsonObject | None = field(default=None, repr=False)


@dataclass(frozen=True)
class SiteStatus:
	checkin_enabled: bool = True
	turnstile_check: bool = False
	turnstile_site_key: str = ''
	password_login_encryption_enabled: bool = False
	quota_per_unit: int = DEFAULT_QUOTA_PER_UNIT


@dataclass(frozen=True)
class CheckinStatus:
	checked_in_today: bool | None
	enabled: bool = True
	error: str = ''


@dataclass(frozen=True)
class CheckinOutcome:
	success: bool
	already_checked_in: bool = False
	quota_awarded: float = 0
	checkin_date: str | None = None
	error: str = ''
	retryable: bool = False
	turnstile_required: bool = False


def parse_auth_bundle(payload: object) -> AuthBundle | None:
	"""解析登录或 refresh 响应中的短期 JWT。

	``success: true`` 的 2FA/challenge 响应没有 ``access_token``，必须视为未认证。
	"""
	root = _as_dict(payload)
	if root is None or not _is_success(root.get('success')):
		return None
	data = _as_dict(root.get('data')) or root
	token = data.get('access_token')
	if not isinstance(token, str) or not token.strip():
		return None

	token_type = data.get('token_type', 'Bearer')
	if not isinstance(token_type, str) or token_type.lower() != 'bearer':
		return None

	expires_at = _positive_int(data.get('access_expires_at'))
	session = _as_dict(data.get('session')) or {}
	sid = session.get('sid')
	user = _as_dict(data.get('user')) or {}
	user_id = user.get('id')
	return AuthBundle(
		access_token=token.strip(),
		token_type='Bearer',  # nosec B106
		access_expires_at=expires_at,
		auth_session_id=sid.strip() if isinstance(sid, str) and sid.strip() else None,
		user_id=str(user_id) if user_id is not None else None,
		user_profile=user or None,
	)


def parse_user_self_profile(payload: object) -> JsonObject | None:
	"""兼容 ``{success, data}`` 与直接返回用户对象的 /api/user/self。"""
	root = _as_dict(payload)
	if root is None:
		return None
	data = _as_dict(root.get('data'))
	if _is_success(root.get('success')) and data is not None and data.get('id') is not None:
		return data
	if root.get('id') is not None:
		return root
	return None


def parse_user_info(payload: object, quota_per_unit: int = DEFAULT_QUOTA_PER_UNIT) -> JsonObject:
	"""余额读取兼容旧 provider；登录身份校验仍使用严格的 parse_user_self_profile。"""
	root = _as_dict(payload)
	if root is None or not _is_success(root.get('success')):
		return {'success': False, 'error': 'Failed to get user info: invalid /api/user/self response'}
	data = _as_dict(root.get('data')) or {}
	quota = _as_number(data.get('quota'))
	used_quota = _as_number(data.get('used_quota'))
	if quota is None or used_quota is None:
		return {'success': False, 'error': 'Failed to get user info: missing numeric balance fields'}
	divisor = _positive_int(quota_per_unit) or DEFAULT_QUOTA_PER_UNIT
	return {
		'success': True,
		'quota': round(quota / divisor, 2),
		'used_quota': round(used_quota / divisor, 2),
		'display': f':money: Current balance: ${quota / divisor:.2f}, Used: ${used_quota / divisor:.2f}',
	}


def parse_site_status(payload: object, default_quota_per_unit: int = DEFAULT_QUOTA_PER_UNIT) -> SiteStatus:
	root = _as_dict(payload)
	if root is None or not _is_success(root.get('success')):
		return SiteStatus(quota_per_unit=_positive_int(default_quota_per_unit) or DEFAULT_QUOTA_PER_UNIT)
	data = _as_dict(root.get('data')) or root
	site_key = data.get('turnstile_site_key')
	return SiteStatus(
		checkin_enabled=_bool_setting(data, 'checkin_enabled', True),
		turnstile_check=_bool_setting(data, 'turnstile_check', False),
		turnstile_site_key=site_key.strip() if isinstance(site_key, str) else '',
		password_login_encryption_enabled=_bool_setting(data, 'password_login_encryption_enabled', False),
		quota_per_unit=_positive_int(data.get('quota_per_unit'))
		or _positive_int(default_quota_per_unit)
		or DEFAULT_QUOTA_PER_UNIT,
	)


def parse_checkin_status(payload: object) -> CheckinStatus:
	root = _as_dict(payload)
	if root is None:
		return CheckinStatus(None, error='Check-in status is not a JSON object')
	if not _is_success(root.get('success')):
		message = _message_text(root)
		return CheckinStatus(None, enabled=not is_feature_disabled_error(root), error=safe_error_text(message))

	data = _as_dict(root.get('data')) or {}
	if not _bool_setting(data, 'enabled', True):
		return CheckinStatus(None, enabled=False, error='Check-in feature is not enabled')
	stats = _as_dict(data.get('stats')) or {}
	checked = stats.get('checked_in_today')
	if type(checked) is not bool:
		return CheckinStatus(None, error='Check-in status did not include checked_in_today')
	return CheckinStatus(checked)


def is_already_checked_in_message(payload: JsonObject) -> bool:
	message_key = payload.get('message_key')
	if isinstance(message_key, str) and message_key.strip().lower() == 'already checked in today':
		return True
	message = _message_text(payload).lower()
	return any(marker in message for marker in ALREADY_CHECKED_IN_MARKERS)


def is_turnstile_error(payload: JsonObject) -> bool:
	message = _message_text(payload).lower()
	return any(marker in message for marker in TURNSTILE_MARKERS)


def is_feature_disabled_error(payload: JsonObject) -> bool:
	message = _message_text(payload).lower()
	return any(marker in message for marker in FEATURE_DISABLED_MARKERS)


def classify_checkin_response(
	status_code: int, payload: object | None, *, parse_error: str | None = None
) -> CheckinOutcome:
	"""按新版 NewAPI 的 JSON body 判定签到结果，而不是只看 HTTP 200。"""
	if parse_error:
		return CheckinOutcome(False, error=safe_error_text(parse_error))
	root = _as_dict(payload)
	if status_code != 200:
		if root is not None and is_already_checked_in_message(root):
			return CheckinOutcome(True, already_checked_in=True, error='Already checked in today')
		retryable = status_code in {401, 408, 409, 425, 429, 500, 502, 503, 504}
		message = _message_text(root) if root is not None else ''
		return CheckinOutcome(
			False,
			error=safe_error_text(message or f'HTTP {status_code}'),
			retryable=retryable,
			turnstile_required=bool(root is not None and is_turnstile_error(root)),
		)

	if root is None:
		return CheckinOutcome(False, error='Check-in response is not a JSON object')
	if _is_success(root.get('success')):
		data = _as_dict(root.get('data'))
		if data is None or (data.get('quota_awarded') is None and data.get('checkin_date') is None):
			return CheckinOutcome(False, error='Check-in response has no structured result', retryable=True)
		awarded = _as_number(data.get('quota_awarded')) or 0.0
		checkin_date = data.get('checkin_date')
		return CheckinOutcome(
			True,
			quota_awarded=awarded,
			checkin_date=str(checkin_date) if checkin_date is not None else None,
		)

	if is_already_checked_in_message(root):
		return CheckinOutcome(True, already_checked_in=True, error='Already checked in today')
	if is_feature_disabled_error(root):
		return CheckinOutcome(False, error='Check-in feature is not enabled')
	message = _message_text(root)
	return CheckinOutcome(
		False,
		error=safe_error_text(message or 'Unknown error'),
		turnstile_required=is_turnstile_error(root),
	)


def build_auth_headers(
	bundle: AuthBundle,
	*,
	user_agent: str | None = None,
	origin: str | None = None,
	referer: str | None = None,
) -> dict[str, str]:
	"""构造与前端 axios 一致的最小请求头；cookies 由浏览器上下文携带。"""
	headers = {
		'Authorization': f'Bearer {bundle.access_token}',
		'Accept': 'application/json, text/plain, */*',
		'Cache-Control': 'no-cache, no-store',
	}
	if user_agent:
		headers['User-Agent'] = user_agent
	if origin:
		headers['Origin'] = origin
	if referer:
		headers['Referer'] = referer
	return headers


def build_refresh_headers(
	*,
	auth_session_id: str | None = None,
	user_agent: str | None = None,
	origin: str | None = None,
	referer: str | None = None,
) -> dict[str, str]:
	"""refresh 只使用 HttpOnly cookie 与 Origin，不携带旧 Bearer。"""
	headers = {
		'Accept': 'application/json, text/plain, */*',
		'Cache-Control': 'no-cache, no-store',
	}
	if auth_session_id:
		headers['X-Auth-Session'] = auth_session_id
	if user_agent:
		headers['User-Agent'] = user_agent
	if origin:
		headers['Origin'] = origin
	if referer:
		headers['Referer'] = referer
	return headers
