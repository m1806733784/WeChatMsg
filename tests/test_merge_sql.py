#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""merge.py SQL 端差集合并单测：新增/更新/冲突行语义与旧实现一致"""
import os
import sqlite3
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from wxManager.merge import increase_data, increase_update_data


def _make_db(path, rows, with_table=True):
    conn = sqlite3.connect(path)
    if with_table:
        conn.execute('CREATE TABLE Msg (server_id INTEGER PRIMARY KEY, content TEXT, extra TEXT)')
        conn.executemany('INSERT INTO Msg VALUES (?, ?, ?)', rows)
        conn.commit()
    return conn


class TestIncreaseData(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.src_path = os.path.join(self.tmp, 'src.db')
        self.new_path = os.path.join(self.tmp, 'new.db')

    def test_new_rows_inserted_existing_kept(self):
        src = _make_db(self.src_path, [(1, 'a', 'x'), (2, 'b', 'y')])
        new = _make_db(self.new_path, [(2, 'b', 'y'), (3, 'c', 'z'), (4, 'd', 'w')])
        cur = src.cursor()
        increase_data(self.new_path, cur, src, 'Msg', 'server_id')
        rows = {r[0]: (r[1], r[2]) for r in src.execute('SELECT * FROM Msg')}
        self.assertEqual(rows, {1: ('a', 'x'), 2: ('b', 'y'), 3: ('c', 'z'), 4: ('d', 'w')})
        src.close(); new.close()

    def test_creates_table_when_missing(self):
        src = sqlite3.connect(self.src_path)  # 无表
        new = _make_db(self.new_path, [(1, 'a', 'x'), (2, 'b', 'y')])
        cur = src.cursor()
        increase_data(self.new_path, cur, src, 'Msg', 'server_id')
        rows = sorted(src.execute('SELECT server_id, content FROM Msg'))
        self.assertEqual(rows, [(1, 'a'), (2, 'b')])
        src.close(); new.close()

    def test_missing_db_noop(self):
        src = _make_db(self.src_path, [(1, 'a', 'x')])
        cur = src.cursor()
        increase_data(os.path.join(self.tmp, 'nope.db'), cur, src, 'Msg', 'server_id')  # 不抛异常即可
        self.assertEqual(len(src.execute('SELECT * FROM Msg').fetchall()), 1)
        src.close()

    def test_missing_db_detected(self):
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'nope.db')))


class TestIncreaseUpdateData(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.src_path = os.path.join(self.tmp, 'src.db')
        self.new_path = os.path.join(self.tmp, 'new.db')

    def test_changed_row_replaced_unchanged_kept(self):
        src = _make_db(self.src_path, [(1, 'old', 'x'), (2, 'same', 'y')])
        new = _make_db(self.new_path, [(1, 'updated', 'x2'), (2, 'same', 'y'), (3, 'brand', 'z')])
        cur = src.cursor()
        increase_update_data(self.new_path, cur, src, 'Msg', 'server_id')
        rows = {r[0]: r[1] for r in src.execute('SELECT * FROM Msg')}
        self.assertEqual(rows, {1: 'updated', 2: 'same', 3: 'brand'})
        src.close(); new.close()

    def test_null_safe_comparison(self):
        # NULL 值列不应导致误判更新或重复插入（IS 比较）
        src = _make_db(self.src_path, [(1, None, 'x')])
        new = _make_db(self.new_path, [(1, None, 'x')])
        cur = src.cursor()
        increase_update_data(self.new_path, cur, src, 'Msg', 'server_id')
        rows = src.execute('SELECT * FROM Msg').fetchall()
        self.assertEqual(rows, [(1, None, 'x')])
        src.close(); new.close()

    def test_exclude_first_column(self):
        # 第一列为自增 local_id：排除后按 server_id 匹配，同内容不重复插入
        src = sqlite3.connect(self.src_path)
        src.execute('CREATE TABLE Msg (local_id INTEGER PRIMARY KEY, server_id INTEGER, content TEXT)')
        src.executemany('INSERT INTO Msg VALUES (?, ?, ?)', [(10, 1, 'a'), (11, 2, 'b')])
        src.commit()
        new = sqlite3.connect(self.new_path)
        new.execute('CREATE TABLE Msg (local_id INTEGER PRIMARY KEY, server_id INTEGER, content TEXT)')
        new.executemany('INSERT INTO Msg VALUES (?, ?, ?)', [(99, 1, 'a'), (98, 3, 'c')])
        new.commit()
        cur = src.cursor()
        increase_update_data(self.new_path, cur, src, 'Msg', 'server_id', exclude_first_column=True)
        rows = {r[1]: r[2] for r in src.execute('SELECT * FROM Msg')}
        self.assertEqual(rows, {1: 'a', 2: 'b', 3: 'c'})
        src.close(); new.close()


if __name__ == '__main__':
    unittest.main()
