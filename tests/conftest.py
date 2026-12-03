import sys
from pathlib import Path
from unittest.mock import patch

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

# checkin.py 在测试模块收集阶段就会调用 load_dotenv()；此时 fixture 尚未运行。
_dotenv_patch = patch('dotenv.load_dotenv', return_value=False)
_dotenv_patch.start()


@pytest.fixture(scope='session', autouse=True)
def stop_dotenv_patch():
	yield
	_dotenv_patch.stop()


@pytest.fixture(autouse=True)
def isolated_checkin_env(monkeypatch, tmp_path):
	"""避免真实 .env、代理/账号配置与调试产物进入单元测试。"""
	for name in (
		'PROVIDERS',
		'ANYROUTER_ACCOUNTS',
		'DEBUG_MODE',
		'CHECKIN_PROXY_URL',
		'CHECKIN_BROWSER_PROFILE_DIR',
		'CHECKIN_SCREENSHOT_DIR',
		'CHECKIN_HEADLESS',
		'CHECKIN_HUMANIZE',
		'CHECKIN_WAIT_TIMEOUT_MS',
		'CLOAKBROWSER_BINARY_PATH',
		'ENABLE_REAL_TEST',
	):
		monkeypatch.delenv(name, raising=False)
	monkeypatch.chdir(tmp_path)

	from utils.browser import _pending_notify_screenshots

	_pending_notify_screenshots.clear()
	yield
	_pending_notify_screenshots.clear()
