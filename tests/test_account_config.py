import json
import sys
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from utils.config import AccountConfig, load_accounts_config


def test_username_only_account_is_valid(monkeypatch):
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', json.dumps([{'username': 'tester', 'password': 'dummy'}]))

	accounts = load_accounts_config()

	assert accounts is not None
	assert accounts[0].has_login_credentials() is True
	assert accounts[0].login_identifier() == 'tester'
	assert accounts[0].api_user is None


def test_email_account_remains_valid(monkeypatch):
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', json.dumps([{'email': 'tester@example.test', 'password': 'dummy'}]))

	accounts = load_accounts_config()

	assert accounts is not None
	assert accounts[0].login_identifier() == 'tester@example.test'


def test_username_takes_precedence_over_email():
	account = AccountConfig.from_dict(
		{'username': 'name', 'email': 'tester@example.test', 'password': 'dummy'},
		0,
	)

	assert account.login_identifier() == 'name'


def test_cookie_only_account_still_requires_api_user(monkeypatch, capsys):
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', json.dumps([{'cookies': {'session': 'dummy'}}]))

	assert load_accounts_config() is None
	assert 'missing required field (api_user)' in capsys.readouterr().out


def test_cookie_only_legacy_account_is_supported(monkeypatch):
	monkeypatch.setenv(
		'ANYROUTER_ACCOUNTS',
		json.dumps([{'provider': 'anyrouter_legacy', 'cookies': {'session': 'dummy'}, 'api_user': '12345'}]),
	)

	accounts = load_accounts_config()

	assert accounts is not None
	assert accounts[0].provider == 'anyrouter_legacy'
	assert accounts[0].has_login_credentials() is False


def test_mixed_account_keeps_cookies_and_login_identifier(monkeypatch):
	monkeypatch.setenv(
		'ANYROUTER_ACCOUNTS',
		json.dumps(
			[
				{
					'name': 'mixed',
					'username': 'tester',
					'password': 'dummy',
					'cookies': {'session': 'dummy'},
					'api_user': '12345',
				}
			]
		),
	)

	accounts = load_accounts_config()

	assert accounts is not None
	assert accounts[0].name == 'mixed'
	assert accounts[0].login_identifier() == 'tester'
	assert accounts[0].cookies == {'session': 'dummy'}


def test_account_without_cookies_or_password_is_rejected(monkeypatch, capsys):
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', json.dumps([{'api_user': '12345'}]))

	assert load_accounts_config() is None
	assert 'must have either cookies or account/password' in capsys.readouterr().out
