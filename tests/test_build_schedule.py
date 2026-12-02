"""Verify direct daily Hong Kong scheduling without a date gate."""
from datetime import datetime
from pathlib import Path
import unittest
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/W1700K.yaml'


class BuildScheduleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.safe_load(WORKFLOW.read_text())

    def test_direct_daily_cron_at_0730_hong_kong_time(self):
        triggers = self.workflow.get('on', self.workflow.get(True))
        self.assertEqual(triggers['schedule'], [
            {'cron': '30 7 * * *', 'timezone': 'Asia/Hong_Kong'}])
        self.assertEqual(set(triggers), {'schedule', 'workflow_dispatch'})
        hk = ZoneInfo(triggers['schedule'][0]['timezone'])
        for local_date, utc_date in (
            ((2026, 12, 1), (2026, 11, 30)),
            ((2027, 1, 1), (2026, 12, 31)),
            ((2028, 3, 1), (2028, 2, 29)),
        ):
            with self.subTest(local_date=local_date):
                local = datetime(*local_date, 7, 30, tzinfo=hk)
                self.assertEqual(local.astimezone(ZoneInfo('UTC')),
                                 datetime(*utc_date, 23, 30, tzinfo=ZoneInfo('UTC')))

    def test_readme_describes_daily_builds_without_a_time(self):
        readme = (ROOT / 'README.md').read_text()
        link = 'https://github.com/yahuisme/w1700k-openwrt/actions/workflows/W1700K.yaml'
        line, = (line for line in readme.splitlines() if link in line)
        self.assertTrue(line.startswith('每日构建'), line)
        self.assertNotRegex(line, r'\d{1,2}[:：]\d{2}')

    def test_build_has_no_daily_date_gate(self):
        self.assertEqual(set(self.workflow['jobs']), {'openwrt', 'immortalwrt'})
        self.assertNotIn('needs', self.workflow['jobs']['openwrt'])
        self.assertNotIn('if', self.workflow['jobs']['openwrt'])
        self.assertEqual(self.workflow['jobs']['immortalwrt']['needs'], 'openwrt')
        self.assertFalse((ROOT / 'scripts/build_schedule.py').exists())

    def test_manual_dispatch_remains_available(self):
        triggers = self.workflow.get('on', self.workflow.get(True))
        self.assertIn('workflow_dispatch', triggers)
        self.assertIsNone(triggers['workflow_dispatch'])


if __name__ == '__main__':
    unittest.main()
