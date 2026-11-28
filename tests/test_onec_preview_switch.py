import tempfile
import unittest
from pathlib import Path

from run_onec_sync import apply_allowed


class PreviewSwitchTest(unittest.TestCase):
    def test_switch_prevents_apply_and_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            switch = Path(directory) / 'preview_only'
            self.assertTrue(apply_allowed(True, switch))
            switch.write_text('1\n', encoding='utf-8')
            self.assertFalse(apply_allowed(True, switch))
            self.assertFalse(apply_allowed(False, switch))
            switch.write_text('unexpected', encoding='utf-8')
            self.assertFalse(apply_allowed(True, switch))
            switch.write_text('0\n', encoding='utf-8')
            self.assertTrue(apply_allowed(True, switch))
