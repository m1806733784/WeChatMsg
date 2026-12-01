#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""架构级回归测试：异常捕获边界、解析上下文隔离、进程池连接复用。"""
import ast
import os
import sys
import threading
import unittest
from contextlib import contextmanager
from unittest import mock

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

import wxManager.manager_v4 as manager_v4  # noqa: E402
from wxManager.parser.wechat_v4 import FACTORY_REGISTRY, Singleton  # noqa: E402


class _Producer:
    def __init__(self, value=None):
        self.value = value

    def create(self, message, username, manager):
        return message


class TestExceptionBoundaries(unittest.TestCase):
    """裸 except 会让 KeyboardInterrupt/SystemExit 被静默吞掉，这里固化约束。"""

    def test_no_bare_except_in_production_code(self):
        offenders = []
        for root, dirs, files in os.walk(PROJECT_ROOT):
            dirs[:] = [d for d in dirs if d not in {'.git', '__pycache__', 'tests', 'doc', 'example', 'build', 'dist'}]
            for name in files:
                if not name.endswith('.py'):
                    continue
                path = os.path.join(root, name)
                with open(path, encoding='utf-8') as f:
                    tree = ast.parse(f.read(), filename=path)
                for node in ast.walk(tree):
                    if isinstance(node, ast.ExceptHandler) and node.type is None:
                        offenders.append(f'{os.path.relpath(path, PROJECT_ROOT)}:{node.lineno}')
        self.assertEqual(offenders, [], f'仍存在裸 except: {offenders}')

    def test_no_return_in_finally(self):
        """finally 里 return 会吞掉所有未捕获异常，等价于加了一层裸 except。"""
        offenders = []
        for root, dirs, files in os.walk(PROJECT_ROOT):
            dirs[:] = [d for d in dirs if d not in {'.git', '__pycache__', 'tests', 'doc', 'example', 'build', 'dist'}]
            for name in files:
                if not name.endswith('.py'):
                    continue
                path = os.path.join(root, name)
                with open(path, encoding='utf-8') as f:
                    tree = ast.parse(f.read(), filename=path)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Try) and node.finalbody and \
                            isinstance(node.finalbody[0], ast.Return):
                        offenders.append(f'{os.path.relpath(path, PROJECT_ROOT)}:{node.lineno}')
        self.assertEqual(offenders, [], f'finally 中仍有 return: {offenders}')


class TestParseContextIsolation(unittest.TestCase):
    """联系人/消息缓存以前是类属性，并发请求会互相覆盖。"""

    def test_contacts_are_isolated_between_threads(self):
        barrier = threading.Barrier(2)
        seen = {}

        def worker(name, value):
            with Singleton.parse_context({name: value}):
                barrier.wait()
                seen[name] = Singleton._state().contacts
                seen[name + '_via_factory'] = FACTORY_REGISTRY[-1].contacts

        t1 = threading.Thread(target=worker, args=('alice', 'A'))
        t2 = threading.Thread(target=worker, args=('bob', 'B'))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        self.assertEqual(seen['alice'], {'alice': 'A'})
        self.assertEqual(seen['bob'], {'bob': 'B'})
        self.assertEqual(seen['alice_via_factory'], {'alice': 'A'})
        self.assertEqual(seen['bob_via_factory'], {'bob': 'B'})

    def test_context_is_restored_on_exit(self):
        with Singleton.parse_context({'a': 1}):
            with Singleton.parse_context({'b': 2}):
                self.assertEqual(Singleton._state().contacts, {'b': 2})
            self.assertEqual(Singleton._state().contacts, {'a': 1})


class _FakeDatabase:
    def __init__(self, initialized=True, record=None):
        self.initialized = initialized
        self.record = record if record is not None else []
        self.closed = False

    def init_database(self, db_dir):
        self.record.append(('init', db_dir))
        return self.initialized

    def close(self):
        self.closed = True
        self.record.append(('close', None))

    def get_contact_by_username(self, wxid):
        return _Producer(wxid)

    def get_chatroom_members(self, username):
        return {}


class TestProcessPoolConnections(unittest.TestCase):
    """每个 worker 只建一套连接，不再按批重复打开 9 个库。"""

    def setUp(self):
        self._old_ctx = manager_v4._WORKER_CONTEXT

    def tearDown(self):
        manager_v4._WORKER_CONTEXT = self._old_ctx

    def test_worker_initializer_reuses_context_and_finalizer_closes(self):
        record = []
        fake = _FakeDatabase(record=record)
        with mock.patch.object(manager_v4, 'DataBaseV4', return_value=fake):
            manager_v4._init_message_worker('/tmp/db')
        self.assertIs(manager_v4._WORKER_CONTEXT, fake)
        self.assertEqual(record, [('init', '/tmp/db')])

        manager_v4._close_message_worker()
        self.assertIsNone(manager_v4._WORKER_CONTEXT)
        self.assertEqual(record[-1], ('close', None))

    def test_worker_batch_does_not_open_database(self):
        sentinel = _FakeDatabase()
        captured = {}

        def fake_parser(messages, username, db_dir='', context=None):
            captured['context'] = context
            captured['db_dir'] = db_dir
            return iter([])

        with mock.patch.object(manager_v4, 'parser_messages', fake_parser):
            manager_v4._WORKER_CONTEXT = sentinel
            result = manager_v4._process_messages_batch([[0, 0, 1]], 'wxid_test')
        self.assertEqual(result, [])
        self.assertIs(captured['context'], sentinel)
        self.assertEqual(captured['db_dir'], '')

    def test_owned_context_closed_but_injected_context_not_closed(self):
        owned = _FakeDatabase()
        with mock.patch.object(manager_v4, 'DataBaseV4', return_value=owned), \
                mock.patch.dict(manager_v4.FACTORY_REGISTRY, {1: _Producer()}, clear=True):
            self.assertEqual(len(list(manager_v4.parser_messages([[0, 0, 1]], 'wxid_test'))), 1)
        self.assertTrue(owned.closed)

        injected = _FakeDatabase()
        with mock.patch.object(manager_v4, 'DataBaseV4', side_effect=AssertionError('不应新建连接')), \
                mock.patch.dict(manager_v4.FACTORY_REGISTRY, {1: _Producer()}, clear=True):
            self.assertEqual(len(list(manager_v4.parser_messages(
                [[0, 0, 1]], 'wxid_test', context=injected))), 1)
        self.assertFalse(injected.closed)


if __name__ == '__main__':
    unittest.main()
