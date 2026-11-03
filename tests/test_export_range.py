#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""导出时间范围解析单测：自定义 start/end 优先，days 预设回落"""
import os
import sys
import unittest
from datetime import date, timedelta

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)
sys.path.insert(0, os.path.join(PROJECT_ROOT, 'webui'))

import app


class TestTimeRange(unittest.TestCase):
    def test_custom_range_inclusive_end(self):
        tr = app._time_range({'start': '2026-01-01', 'end': '2026-01-31'})
        self.assertEqual(tr, (date(2026, 1, 1), date(2026, 2, 1)))  # 含端日：end+1天

    def test_custom_range_swapped(self):
        tr = app._time_range({'start': '2026-02-10', 'end': '2026-01-01'})
        self.assertEqual(tr, (date(2026, 1, 1), date(2026, 2, 11)))

    def test_days_fallback(self):
        tr = app._time_range({'days': 7})
        expected_end = date.today() + timedelta(days=1)
        self.assertEqual(tr, (expected_end - timedelta(days=7), expected_end))

    def test_days_zero_means_all(self):
        self.assertIsNone(app._time_range({'days': 0}))

    def test_no_args_defaults_to_30_days(self):
        tr = app._time_range({})
        expected_end = date.today() + timedelta(days=1)
        self.assertEqual(tr, (expected_end - timedelta(days=30), expected_end))

    def test_invalid_dates_fall_back_to_days(self):
        tr = app._time_range({'start': 'not-a-date', 'end': '2026-01-01', 'days': 7})
        expected_end = date.today() + timedelta(days=1)
        self.assertEqual(tr, (expected_end - timedelta(days=7), expected_end))

    def test_partial_custom_ignored(self):
        # 只填一端不生效，回落天数
        tr = app._time_range({'start': '2026-01-01', 'days': 7})
        expected_end = date.today() + timedelta(days=1)
        self.assertEqual(tr, (expected_end - timedelta(days=7), expected_end))

    def test_custom_takes_priority_over_days(self):
        tr = app._time_range({'start': '2026-01-01', 'end': '2026-03-01', 'days': 7})
        self.assertEqual(tr, (date(2026, 1, 1), date(2026, 3, 2)))


class TestRangeDates(unittest.TestCase):
    """导出范围实体日期（_range_dates，重构后替代旧 _range_tag）"""

    def test_custom_range(self):
        self.assertEqual(app._range_dates({'start': '2026-01-01', 'end': '2026-01-31'}, 'u'),
                         (date(2026, 1, 1), date(2026, 1, 31)))

    def test_custom_range_swapped(self):
        self.assertEqual(app._range_dates({'start': '2026-02-10', 'end': '2026-01-01'}, 'u'),
                         (date(2026, 1, 1), date(2026, 2, 10)))  # 乱序自动交换

    def test_days_fallback(self):
        expected_end = date.today()
        self.assertEqual(app._range_dates({'days': 30}, 'u'),
                         (expected_end - timedelta(days=30), expected_end))

    def test_invalid_dates_fall_back_to_days(self):
        expected_end = date.today()
        self.assertEqual(app._range_dates({'start': 'not-a-date', 'end': '2026-01-01', 'days': 7}, 'u'),
                         (expected_end - timedelta(days=7), expected_end))


if __name__ == '__main__':
    unittest.main()
