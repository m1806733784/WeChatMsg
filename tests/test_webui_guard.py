#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""WebUI 本地来源校验（_local_api_guard）单测：防跨站触发与 DNS rebinding"""
import os
import sys
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)
sys.path.insert(0, os.path.join(PROJECT_ROOT, 'webui'))

import app  # noqa: E402


class TestLocalApiGuard(unittest.TestCase):
    def setUp(self):
        app.app.config['TESTING'] = True
        self.client = app.app.test_client()

    def test_local_host_allowed(self):
        # 本机来源（无 Origin/Referer 的裸请求）：放行（到路由层 404 说明守卫未拦截）
        r = self.client.get('/api/__guard_probe__')
        self.assertEqual(r.status_code, 404)

    def test_dns_rebinding_blocked(self):
        # Host 指向外部域名（DNS rebinding 场景）：403
        r = self.client.get('/api/__guard_probe__', headers={'Host': 'evil.example.com'})
        self.assertEqual(r.status_code, 403)

    def test_cross_origin_blocked(self):
        # 恶意网页跨站请求必带外部 Origin：403
        r = self.client.get('/api/__guard_probe__', headers={'Origin': 'http://evil.example.com'})
        self.assertEqual(r.status_code, 403)

    def test_cross_referer_blocked(self):
        r = self.client.get('/api/__guard_probe__', headers={'Referer': 'http://evil.example.com/attack'})
        self.assertEqual(r.status_code, 403)

    def test_local_origin_allowed(self):
        r = self.client.get('/api/__guard_probe__',
                            headers={'Origin': 'http://127.0.0.1:5000', 'Host': '127.0.0.1:5000'})
        self.assertEqual(r.status_code, 404)  # 守卫放行，路由 404

    def test_ipv6_localhost_allowed(self):
        r = self.client.get('/api/__guard_probe__', headers={'Host': '[::1]:5000'})
        self.assertEqual(r.status_code, 404)

    def test_non_api_path_unguarded(self):
        # 非 /api/ 路径不受守卫影响（静态页）
        r = self.client.get('/api/../')
        self.assertIn(r.status_code, (200, 308, 404))


if __name__ == '__main__':
    unittest.main()
