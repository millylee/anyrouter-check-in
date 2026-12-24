import json

from checkin import login_with_password, logout_after_password_login
from utils.config import AccountConfig, ProviderConfig, load_accounts_config


def test_load_accounts_config_accepts_token_only(monkeypatch):
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', json.dumps([{'name': 'token-account', 'token': 'test-token'}]))

	accounts = load_accounts_config()

	assert accounts is not None
	assert accounts[0].username == ''
	assert accounts[0].password == ''
	assert accounts[0].has_access_token()


def test_login_uses_bearer_token_without_password_request():
	class FakeClient:
		def post(self, *args, **kwargs):
			raise AssertionError('Access-token authentication must not call password login')

	account = AccountConfig(token='test-token')

	headers = login_with_password(
		FakeClient(), 'token-account', ProviderConfig(name='test', domain='https://example.com'), account
	)

	assert headers is not None
	assert headers['Authorization'].startswith('Bearer ')
	assert headers['Authorization'].endswith('test-token')


def test_logout_after_password_login_revokes_session():
	calls = []

	class FakeResponse:
		status_code = 200

	class FakeClient:
		def post(self, url, headers=None, timeout=None):
			calls.append((url, headers))
			return FakeResponse()

	headers = {'Authorization': 'Bearer jwt-token', 'Origin': 'https://example.com'}
	logout_after_password_login(
		FakeClient(), 'pwd-account', ProviderConfig(name='test', domain='https://example.com'), headers
	)

	assert calls == [('https://example.com/api/user/auth/logout', headers)]


def test_logout_failure_is_not_fatal():
	class FakeClient:
		def post(self, *args, **kwargs):
			raise RuntimeError('network down')

	# 退出失败只记日志，不得抛异常影响签到结果
	logout_after_password_login(
		FakeClient(),
		'pwd-account',
		ProviderConfig(name='test', domain='https://example.com'),
		{'Authorization': 'Bearer jwt-token'},
	)
