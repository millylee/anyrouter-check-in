import json
import sys
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from utils.config import AppConfig, ProviderConfig


def test_builtin_provider_profile_persistence_defaults(monkeypatch):
	monkeypatch.delenv('PROVIDERS', raising=False)

	config = AppConfig.load_from_env()

	assert config.providers['anyrouter'].persist_profile is True
	assert config.providers['agentrouter'].persist_profile is False


def test_provider_profile_persistence_can_override_builtin(monkeypatch):
	monkeypatch.setenv(
		'PROVIDERS',
		json.dumps(
			{
				'anyrouter': {'domain': 'https://anyrouter.top', 'persist_profile': False},
				'agentrouter': {'domain': 'https://agentrouter.org', 'persist_profile': True},
			}
		),
	)

	config = AppConfig.load_from_env()

	assert config.providers['anyrouter'].persist_profile is False
	assert config.providers['agentrouter'].persist_profile is True


def test_custom_provider_profile_persistence_defaults_to_false(monkeypatch):
	monkeypatch.setenv('PROVIDERS', json.dumps({'custom': {'domain': 'https://custom.example.com'}}))

	config = AppConfig.load_from_env()

	assert config.providers['custom'].persist_profile is False


def test_provider_from_dict_inherits_profile_persistence_from_defaults():
	defaults = ProviderConfig(name='custom', domain='https://old.example.com', persist_profile=True)

	provider = ProviderConfig.from_dict(
		'custom',
		{'domain': 'https://new.example.com'},
		defaults=defaults,
	)

	assert provider.persist_profile is True


def test_builtin_newapi_and_legacy_profiles(monkeypatch):
	monkeypatch.delenv('PROVIDERS', raising=False)
	config = AppConfig.load_from_env()
	anyrouter = config.providers['anyrouter']
	legacy = config.providers['anyrouter_legacy']

	assert anyrouter.get_check_in_strategy() == 'newapi'
	assert anyrouter.needs_newapi_check_in() is True
	assert anyrouter.sign_in_path == '/api/user/sign_in'
	assert anyrouter.checkin_path == '/api/user/checkin'
	assert anyrouter.checkin_status_path == '/api/user/checkin'
	assert anyrouter.status_path == '/api/status'
	assert anyrouter.refresh_path == '/api/user/auth/refresh'
	assert anyrouter.login_path == '/sign-in'
	assert anyrouter.login_paths == ('/sign-in', '/login')
	assert anyrouter.checkin_page_paths[0] == '/wallet'
	assert '/profile' in anyrouter.checkin_page_paths
	assert anyrouter.ui_checkin_enabled is True
	assert anyrouter.quota_per_unit == 500_000

	assert legacy.get_check_in_strategy() == 'legacy'
	assert legacy.sign_in_path == '/api/user/sign_in'
	assert legacy.checkin_path is None
	assert legacy.refresh_path is None
	assert legacy.checkin_page_paths == ()
	assert legacy.login_path == '/login'


def test_agentrouter_automatic_strategy_is_isolated(monkeypatch):
	monkeypatch.delenv('PROVIDERS', raising=False)
	agentrouter = AppConfig.load_from_env().providers['agentrouter']

	assert agentrouter.sign_in_path is None
	assert agentrouter.get_check_in_strategy() == 'automatic'
	assert agentrouter.check_in_mode == 'automatic'
	assert agentrouter.checkin_path is None
	assert agentrouter.checkin_status_path is None
	assert agentrouter.status_path is None
	assert agentrouter.refresh_path is None
	assert agentrouter.checkin_page_paths == ()
	assert agentrouter.ui_checkin_enabled is False
	assert agentrouter.use_proxy is True
	assert agentrouter.persist_profile is False
	assert set(agentrouter.waf_cookie_names or []) == {'acw_tc'}


def test_custom_provider_defaults_to_legacy(monkeypatch):
	monkeypatch.setenv('PROVIDERS', json.dumps({'custom': {'domain': 'https://custom.example.com'}}))
	custom = AppConfig.load_from_env().providers['custom']

	assert custom.get_check_in_strategy() == 'legacy'
	assert custom.sign_in_path == '/api/user/sign_in'
	assert custom.checkin_path is None
	assert custom.status_path is None
	assert custom.refresh_path is None
	assert custom.login_paths == ('/login',)
	assert custom.checkin_page_paths == ()
	assert custom.ui_checkin_enabled is False
	assert custom.api_user_key == 'new-api-user'


def test_partial_override_inherits_newapi_defaults(monkeypatch):
	monkeypatch.setenv('PROVIDERS', json.dumps({'anyrouter': {'domain': 'https://mirror.example.test'}}))
	provider = AppConfig.load_from_env().providers['anyrouter']

	assert provider.domain == 'https://mirror.example.test'
	assert provider.check_in_mode == 'newapi'
	assert provider.checkin_path == '/api/user/checkin'
	assert provider.refresh_path == '/api/user/auth/refresh'
	assert provider.checkin_page_paths[0] == '/wallet'
	assert provider.persist_profile is True
	assert set(provider.waf_cookie_names or []) == {'acw_tc', 'cdn_sec_tc', 'acw_sc__v2'}


def test_explicit_null_and_path_normalization(monkeypatch):
	monkeypatch.setenv(
		'PROVIDERS',
		json.dumps(
			{
				'anyrouter': {
					'domain': 'https://mirror.example.test',
					'checkin_path': None,
					'login_path': '/auth/login',
					'checkin_page_paths': ['/wallet', '/wallet', '/profile'],
				}
			}
		),
	)
	provider = AppConfig.load_from_env().providers['anyrouter']

	assert provider.checkin_path is None
	assert provider.needs_newapi_check_in() is False
	assert provider.login_paths == ('/auth/login',)
	assert provider.checkin_page_paths == ('/wallet', '/profile')


def test_invalid_checkin_mode_is_rejected():
	defaults = ProviderConfig(name='custom', domain='https://old.example.com')

	try:
		ProviderConfig.from_dict(
			'custom', {'domain': 'https://new.example.com', 'check_in_mode': 'bad'}, defaults=defaults
		)
	except ValueError as exc:
		assert 'Invalid check_in_mode' in str(exc)
	else:
		raise AssertionError('Expected ValueError for invalid check_in_mode')


def test_explicit_mode_wins_over_sign_in_path_and_implicit_automatic_still_works(monkeypatch):
	monkeypatch.setenv(
		'PROVIDERS',
		json.dumps(
			{
				'explicit_newapi': {
					'domain': 'https://newapi.example.test',
					'sign_in_path': None,
					'check_in_mode': 'newapi',
					'checkin_path': '/api/user/checkin',
				},
				'implicit_automatic': {'domain': 'https://auto.example.test', 'sign_in_path': None},
				'explicit_automatic': {
					'domain': 'https://auto2.example.test',
					'sign_in_path': '/api/user/sign_in',
					'check_in_mode': 'automatic',
				},
				'explicit_legacy': {
					'domain': 'https://legacy.example.test',
					'sign_in_path': None,
					'check_in_mode': 'legacy',
				},
			}
		),
	)
	providers = AppConfig.load_from_env().providers

	assert providers['explicit_newapi'].get_check_in_strategy() == 'newapi'
	assert providers['explicit_newapi'].needs_manual_check_in() is False
	assert providers['implicit_automatic'].get_check_in_strategy() == 'automatic'
	assert providers['explicit_automatic'].get_check_in_strategy() == 'automatic'
	assert providers['explicit_automatic'].needs_manual_check_in() is False
	assert providers['explicit_legacy'].get_check_in_strategy() == 'legacy'
	assert providers['explicit_legacy'].needs_manual_check_in() is True


def test_domainless_partial_override_and_explicit_nulls(monkeypatch):
	monkeypatch.setenv('PROVIDERS', json.dumps({'anyrouter': {'check_in_mode': 'legacy'}}))
	provider = AppConfig.load_from_env().providers['anyrouter']
	assert provider.domain == 'https://anyrouter.top'
	assert provider.get_check_in_strategy() == 'legacy'
	assert provider.sign_in_path == '/api/user/sign_in'

	monkeypatch.setenv(
		'PROVIDERS',
		json.dumps(
			{
				'anyrouter': {
					'domain': 'https://mirror.example.test',
					'quota_per_unit': None,
					'check_in_mode': None,
				}
			}
		),
	)
	provider = AppConfig.load_from_env().providers['anyrouter']
	assert provider.domain == 'https://mirror.example.test'
	assert provider.quota_per_unit == 500_000
	assert provider.get_check_in_strategy() == 'newapi'


def test_invalid_override_with_custom_domain_fails_closed(monkeypatch, capsys):
	monkeypatch.setenv(
		'PROVIDERS',
		json.dumps({'anyrouter': {'domain': 'https://mirror.example.test', 'quota_per_unit': 'bad'}}),
	)

	config = AppConfig.load_from_env()
	output = capsys.readouterr().out

	assert 'anyrouter' not in config.providers
	assert 'Failed to parse provider' in output
	assert 'Loaded 0/1 custom provider(s)' in output
