import asyncio

import pytest

import checkin
from utils.config import AccountConfig


def test_short_account_name_not_shadowed_by_substring(monkeypatch):
	"""回归：账号名 "mi" 是 "huan666-mi" 的子串时，mi 的成功明细不得被防重检查误跳过。"""
	accounts = [
		AccountConfig(cookies=None, name='huan666-mi', provider='legacy'),
		AccountConfig(cookies=None, name='mi', provider='legacy'),
	]
	monkeypatch.setattr(checkin, 'load_accounts_config', lambda: accounts)
	monkeypatch.delenv('PROVIDERS', raising=False)
	monkeypatch.delenv('CHECKIN_PROXY_URL', raising=False)

	async def fake_check_in_account(account, index, app_config):
		if account.name == 'huan666-mi':
			return False, None, None
		before = {'success': True, 'quota': 100, 'used_quota': 0, 'display': 'balance before'}
		after = {'success': True, 'quota': 200, 'used_quota': 0, 'display': 'balance after'}
		return True, before, after

	monkeypatch.setattr(checkin, 'check_in_account', fake_check_in_account)
	monkeypatch.setattr(checkin, 'load_balance_hash', lambda: None)
	monkeypatch.setattr(checkin, 'save_balance_hash', lambda value: None)

	sent = []
	monkeypatch.setattr(checkin.notify, 'push_message', lambda title, content, msg_type=None: sent.append(content))

	with pytest.raises(SystemExit) as exc_info:
		asyncio.run(checkin.main())
	assert exc_info.value.code == 0

	assert len(sent) == 1
	content = sent[0]
	assert '[FAIL] huan666-mi' in content
	assert '[CHECK-IN] mi' in content
	assert '[CHECK-IN] huan666-mi' not in content
