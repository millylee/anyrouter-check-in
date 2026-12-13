"""Daily check-in through the New API dashboard endpoints."""

from dataclasses import dataclass
from datetime import date
from typing import Literal

import httpx

NEW_API_AUTH_REFRESH_PATH = '/api/user/auth/refresh'
NEW_API_REFRESH_COOKIE_NAME = 'new_api_refresh'


@dataclass(frozen=True)
class CheckinResult:
	state: Literal['awarded', 'already_checked', 'confirmed', 'failed']
	message: str

	@property
	def success(self) -> bool:
		return self.state != 'failed'


def _read_response(response: httpx.Response) -> tuple[dict | None, str]:
	status = response.status_code
	mime = response.headers.get('Content-Type', '').partition(';')[0].strip().lower()
	if status == 429:
		return None, 'HTTP 429: 签到接口限流'
	if 300 <= status < 400:
		return None, f'HTTP {status}: 签到接口返回重定向，请检查站点入口'
	if mime == 'text/html' or mime == 'application/xhtml+xml':
		return None, f'HTTP {status}: 签到接口返回 HTML，请检查站点入口或访问要求'
	if status == 401:
		return None, 'HTTP 401: 登录凭据无效或已过期'
	if status == 403:
		return None, 'HTTP 403: 签到接口拒绝访问，请检查访问令牌的钱包权限'
	if status == 404:
		return None, 'HTTP 404: 站点未提供此 New API 签到接口'
	if status != 200:
		return None, f'HTTP {status}: 签到接口请求失败'
	if mime != 'application/json' and not mime.endswith('+json'):
		return None, 'HTTP 200: 签到接口未返回 JSON'
	try:
		payload = response.json()
	except ValueError:
		return None, 'HTTP 200: 签到接口返回了无效 JSON'
	if not isinstance(payload, dict) or type(payload.get('success')) is not bool:
		return None, '签到接口返回了无法识别的结果'
	if payload['success'] is False:
		message = payload.get('message')
		if isinstance(message, str):
			message = message.casefold()
			if 'turnstile' in message:
				return None, '站点要求完成 Turnstile 验证，请在站点页面签到'
			if 'check-in feature is not enabled' in message or '签到功能未启用' in message:
				return None, '站点未启用签到功能'
		return None, '签到接口返回业务失败'
	return payload, ''


def _read_status(client: httpx.Client, url: str, headers: dict) -> tuple[bool | None, str]:
	try:
		response = client.get(url, headers=headers)
	except httpx.RequestError as error:
		return None, f'无法查询签到状态 ({type(error).__name__})'
	payload, reason = _read_response(response)
	if payload is None:
		return None, reason
	data = payload.get('data')
	if not isinstance(data, dict) or type(data.get('enabled')) is not bool:
		return None, '签到接口缺少功能状态'
	if data['enabled'] is False:
		return None, '站点未启用签到功能'
	stats = data.get('stats')
	checked = stats.get('checked_in_today') if isinstance(stats, dict) else None
	if type(checked) is not bool:
		return None, '签到接口缺少今日签到状态'
	return checked, ''


def _read_award(payload: dict) -> tuple[str, int] | None:
	data = payload.get('data')
	if not isinstance(data, dict):
		return None
	day, quota = data.get('checkin_date'), data.get('quota_awarded')
	if not isinstance(day, str) or type(quota) is not int or quota < 0:
		return None
	try:
		if date.fromisoformat(day).isoformat() == day:
			return day, quota
	except ValueError:
		return None
	return None


def exchange_refresh_cookie(client: httpx.Client, provider_domain: str) -> tuple[str | None, str]:
	"""Exchange a New API v1.0 new_api_refresh cookie for a short-lived Bearer access token."""
	domain = provider_domain.rstrip('/')
	url = f'{domain}{NEW_API_AUTH_REFRESH_PATH}'
	headers = {
		'Accept': 'application/json',
		'Origin': domain,
		'Referer': f'{domain}/',
	}
	try:
		response = client.post(url, headers=headers)
	except httpx.RequestError as error:
		return None, f'无法刷新会话令牌 ({type(error).__name__})'
	payload, reason = _read_response(response)
	if payload is None:
		return None, reason
	data = payload.get('data')
	access_token = data.get('access_token') if isinstance(data, dict) else None
	if not isinstance(access_token, str) or not access_token.strip():
		return None, '刷新接口未返回有效的 access_token'
	return access_token.strip(), ''


def execute_new_api_checkin(client: httpx.Client, url: str, headers: dict) -> CheckinResult:
	"""Check status before writing and reconcile an uncertain write with one read."""
	headers = {**headers, 'Accept': 'application/json'}
	checked, reason = _read_status(client, url, headers)
	if checked is None:
		return CheckinResult('failed', f'预检失败，未发送签到请求。{reason}')
	if checked:
		return CheckinResult('already_checked', '今日已签到')

	try:
		response = client.post(url, headers=headers)
	except httpx.RequestError as error:
		reason = f'未收到完整的提交响应 ({type(error).__name__})'
	else:
		payload, reason = _read_response(response)
		if payload is not None:
			award = _read_award(payload)
			if award is not None:
				day, quota = award
				return CheckinResult('awarded', f'{day} 签到成功，获得 {quota} 额度')
			reason = '提交响应缺少有效的签到日期或奖励'
		# These responses explicitly deny the write or require a user action.
		if response.status_code in (401, 403, 404, 429) or reason.startswith(('站点要求', '站点未启用')):
			return CheckinResult('failed', reason)

	checked, read_reason = _read_status(client, url, headers)
	if checked:
		return CheckinResult('confirmed', '已确认今日签到，无法确认本次提交是否发放奖励')
	if checked is None:
		return CheckinResult('failed', f'{reason}。复查失败，签到结果未知。{read_reason}')
	return CheckinResult('failed', f'{reason}。复查显示今日尚未签到')
