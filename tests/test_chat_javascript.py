"""Exercise the real buyer/manager scripts with controlled network ordering."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_chat_delivery_in_browser_scripts():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required for browser-script regression checks')
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([node, '--test', str(root / 'tests/js/chat_delivery.test.cjs')],
                            cwd=root, capture_output=True, text=True, encoding='utf-8', timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
