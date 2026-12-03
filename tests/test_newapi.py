from typing import Any

from utils.newapi import (
	AuthBundle,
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


def _auth_payload() -> dict[str, Any]:
	return {
		'success': True,
		'data': {
			'access_token': 'dummy-token',
			'token_type': 'Bearer',
			'access_expires_at': 1_800_000_000,
			'session': {'sid': 'dummy-sid'},
			'user': {'id': 12345, 'username': 'tester'},
		},
	}


def test_parse_auth_bundle_extracts_bearer_and_session():
	bundle = parse_auth_bundle(_auth_payload())

	assert bundle is not None
	assert bundle.access_token == 'dummy-token'
	assert bundle.token_type == 'Bearer'
	assert bundle.auth_session_id == 'dummy-sid'
	assert bundle.user_id == '12345'
	assert 'dummy-token' not in repr(bundle)
	assert 'dummy-sid' not in repr(bundle)


def test_parse_auth_bundle_rejects_challenge_or_wrong_token_type():
	challenge = {'success': True, 'data': {'challenge': {'type': 'totp'}}}
	wrong_type = _auth_payload()
	wrong_type['data']['token_type'] = 'Basic'
	no_token = {'success': True, 'data': {'user': {'id': 1}}}

	assert parse_auth_bundle(challenge) is None
	assert parse_auth_bundle(wrong_type) is None
	assert parse_auth_bundle(no_token) is None
	assert parse_auth_bundle({'success': False, 'data': _auth_payload()['data']}) is None


def test_parse_user_info_converts_quota_units():
	payload = {'success': True, 'data': {'id': 1, 'quota': 12_500_000, 'used_quota': 500_000}}

	info = parse_user_info(payload)

	assert info['success'] is True
	assert info['quota'] == 25.0
	assert info['used_quota'] == 1.0
	assert '$25.00' in info['display']
	empty = parse_user_info({'success': True, 'data': {}})
	assert empty['success'] is False
	assert parse_user_info({'success': False, 'data': {'quota': 1, 'used_quota': 0}})['success'] is False


def test_parse_site_status_reads_runtime_flags_and_defaults_quota():
	payload = {
		'success': True,
		'data': {
			'checkin_enabled': True,
			'turnstile_check': True,
			'turnstile_site_key': 'site-key',
			'password_login_encryption_enabled': False,
			'quota_per_unit': 1000,
		},
	}

	status = parse_site_status(payload, 500_000)

	assert status.checkin_enabled is True
	assert status.turnstile_check is True
	assert status.turnstile_site_key == 'site-key'
	assert status.quota_per_unit == 1000
	assert parse_site_status({'success': True, 'data': {}}, 250_000).quota_per_unit == 250_000
	assert parse_site_status({'success': True, 'data': {'quota_per_unit': 0}}, 250_000).quota_per_unit == 250_000


def test_parse_checkin_status_only_trusts_boolean_checked_in_today():
	payload: dict[str, Any] = {'success': True, 'data': {'enabled': True, 'stats': {'checked_in_today': True}}}
	assert parse_checkin_status(payload).checked_in_today is True

	payload['data']['stats']['checked_in_today'] = False
	assert parse_checkin_status(payload).checked_in_today is False

	payload['data']['stats']['checked_in_today'] = 1
	status = parse_checkin_status(payload)
	assert status.checked_in_today is None
	assert 'checked_in_today' in status.error

	disabled = {'success': False, 'message': 'Check-in feature is not enabled'}
	status = parse_checkin_status(disabled)
	assert status.enabled is False
	assert status.checked_in_today is None


def test_classify_checkin_response_success_and_duplicates():
	success = classify_checkin_response(
		200,
		{'success': True, 'data': {'quota_awarded': 12_500_000, 'checkin_date': '2026-12-03'}},
	)
	assert success.success is True
	assert success.already_checked_in is False
	assert success.quota_awarded == 12_500_000
	assert success.checkin_date == '2026-12-03'

	duplicate = classify_checkin_response(
		200,
		{'success': False, 'message_key': 'Already checked in today', 'message': 'Already checked in today'},
	)
	assert duplicate.success is True
	assert duplicate.already_checked_in is True
	assert duplicate.quota_awarded == 0

	localized = classify_checkin_response(200, {'success': False, 'message': '今日已签到'})
	assert localized.success is True
	assert localized.already_checked_in is True


def test_classify_checkin_response_handles_errors_and_missing_data():
	turnstile = classify_checkin_response(200, {'success': False, 'message': 'Turnstile token is empty'})
	assert turnstile.success is False
	assert turnstile.turnstile_required is True

	disabled = classify_checkin_response(200, {'success': False, 'message': 'Check-in feature is not enabled'})
	assert disabled.success is False
	assert disabled.error == 'Check-in feature is not enabled'

	unauthorized = classify_checkin_response(401, {'success': False, 'message': 'Unauthorized'})
	assert unauthorized.retryable is True

	malformed = classify_checkin_response(200, None, parse_error='not json')
	assert malformed.success is False
	assert 'not json' in malformed.error

	missing_data = classify_checkin_response(200, {'success': True, 'data': {}})
	assert missing_data.success is False
	assert missing_data.retryable is True

	non_string = classify_checkin_response(200, {'success': False, 'message': {'nested': 'error'}})
	assert non_string.success is False
	assert non_string.error


def test_headers_omit_legacy_fields_and_redaction_masks_secrets():
	bundle = AuthBundle(access_token='dummy-token', auth_session_id='sid')
	auth_headers = build_auth_headers(
		bundle, user_agent='UA', origin='https://example.test', referer='https://example.test/'
	)
	refresh_headers = build_refresh_headers(
		auth_session_id='sid', user_agent='UA', origin='https://example.test', referer='https://example.test/'
	)

	assert auth_headers['Authorization'] == 'Bearer dummy-token'
	assert 'new-api-user' not in auth_headers
	assert 'X-Requested-With' not in auth_headers
	assert 'Cookie' not in auth_headers
	assert 'Authorization' not in refresh_headers
	assert refresh_headers['X-Auth-Session'] == 'sid'

	redacted = redact_text('Authorization: Bearer abc.def ?turnstile=secret-and-more Cookie: session=secret-session')
	assert 'abc.def' not in redacted
	assert 'secret-and-more' not in redacted
	assert 'secret-session' not in redacted
	assert safe_error_text(None) == 'Unknown error'


def test_non_200_turnstile_response_requests_ui_fallback():
	turnstile = classify_checkin_response(
		403,
		{'success': False, 'message': 'Turnstile token is empty'},
	)
	duplicate = classify_checkin_response(
		401,
		{'success': False, 'message_key': 'Already checked in today'},
	)

	assert turnstile.success is False
	assert turnstile.turnstile_required is True
	assert duplicate.success is True
	assert duplicate.already_checked_in is True


def test_parse_user_info_tolerates_legacy_success_and_missing_id():
	truthy = parse_user_info({'success': 1, 'data': {'quota': 500_000, 'used_quota': 250_000}})
	no_id = parse_user_info({'success': True, 'data': {'quota': 1_000_000, 'used_quota': 0}})

	assert truthy['success'] is True and truthy['quota'] == 1.0
	assert no_id['success'] is True and no_id['quota'] == 2.0
	assert parse_user_info({'success': False, 'data': {}})['success'] is False


def test_redaction_masks_cookie_chains_urls_passwords_and_bare_jwts():
	text = (
		'Cookie: session=AAA; refresh_token=BBB; acw_tc=CCC '
		'https://user:pass@proxy.example.test password=plaintext '
		'turnstile_token=widget-token '
		'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c'
	)
	redacted = redact_text(text)

	for marker in ('AAA', 'BBB', 'CCC', 'user:pass', 'plaintext', 'widget-token', 'eyJhbGciOi'):
		assert marker not in redacted


def test_success_normalization_and_numeric_string_fields():
	assert (
		parse_user_info({'success': 'false', 'data': {'quota': '500000', 'used_quota': '250000'}})['success'] is False
	)
	info = parse_user_info({'success': 'true', 'data': {'quota': '500000', 'used_quota': '250000'}})
	assert info['success'] is True
	assert info['quota'] == 1.0
	assert parse_site_status({'success': 1, 'data': {'turnstile_check': 'true'}}).turnstile_check is True
	assert parse_checkin_status({'success': 'false', 'message': 'boom'}).checked_in_today is None

	outcome = classify_checkin_response(
		200,
		{'success': '1', 'data': {'quota_awarded': '100', 'checkin_date': '2026-12-03'}},
	)
	assert outcome.success is True
	assert outcome.quota_awarded == 100.0
	turnstile = classify_checkin_response(200, {'success': 'false', 'message': 'Turnstile token is empty'})
	assert turnstile.success is False and turnstile.turnstile_required is True


def test_redaction_masks_quoted_dict_keys_and_url_path_tokens():
	text = (
		"PushPlus request failed: {'token': 'dummy-pushplus-token', 'content': 'x'} "
		"headers={'X-Auth-Session': 'dummy-sid'} "
		'https://api.telegram.org/botDUMMY_TELEGRAM_TOKEN/sendMessage'
	)
	redacted = redact_text(text)

	assert 'dummy-pushplus-token' not in redacted
	assert 'dummy-sid' not in redacted
	assert 'DUMMY_TELEGRAM_TOKEN' not in redacted
