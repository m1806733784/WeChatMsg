#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
流忆桌面客户端入口：pywebview 原生窗口壳 + Flask 子线程。

与 webui/app.py 的浏览器模式并存（互不影响）：
  - 单实例（Windows 命名互斥体）
  - 自动挑选空闲端口，不与旧版 webui(5000) 冲突
  - 启动期显示加载页，数据库就绪后切到 WebUI
  - 关闭窗口即整体退出（含 Flask/同步/导出线程）
"""
import html
import os
import socket
import sys
import threading
import time
import urllib.request

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
WEBUI_DIR = os.path.join(PROJECT_ROOT, 'webui')
sys.path.insert(0, PROJECT_ROOT)
sys.path.insert(0, WEBUI_DIR)

APP_NAME = '流忆'
MUTEX_NAME = 'MemoTrace_Client_SingleInstance'
BRAND_BG = '#F6F7F9'
BRAND_GREEN = '#07C160'

LOADING_HTML = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style>
  html,body{{height:100%;margin:0;background:{BRAND_BG};
    font-family:"Microsoft YaHei",sans-serif;
    display:flex;flex-direction:column;align-items:center;justify-content:center}}
  .logo{{width:84px;height:84px;border-radius:22px;background:{BRAND_GREEN};
    color:#fff;font-size:52px;font-weight:700;line-height:84px;text-align:center;
    box-shadow:0 8px 24px rgba(7,193,96,.25)}}
  .name{{margin-top:18px;font-size:20px;color:#333;letter-spacing:4px}}
  .tip{{margin-top:10px;font-size:13px;color:#999}}
  .spin{{margin-top:26px;width:26px;height:26px;border:3px solid #dcdfe4;
    border-top-color:{BRAND_GREEN};border-radius:50%;animation:r 1s linear infinite}}
  @keyframes r{{to{{transform:rotate(360deg)}}}}
</style></head><body>
  <div class="logo">忆</div><div class="name">{APP_NAME}</div>
  <div class="tip">正在初始化数据库，首次运行可能需要较长时间…</div>
  <div class="spin"></div>
</body></html>"""


def _error_page(msg):
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
  html,body{{height:100%;margin:0;background:{BRAND_BG};
    font-family:"Microsoft YaHei",sans-serif;
    display:flex;flex-direction:column;align-items:center;justify-content:center}}
  .box{{background:#fff;border-radius:14px;padding:36px 44px;max-width:560px;
    box-shadow:0 4px 16px rgba(0,0,0,.08)}}
  h2{{margin:0 0 12px;color:#c0392b;font-size:18px}}
  p{{margin:0;color:#666;font-size:13px;line-height:1.7;word-break:break-all}}
</style></head><body><div class="box">
  <h2>启动失败</h2><p>{html.escape(str(msg))}</p>
  <p style="margin-top:10px">请查看日志：AppData\\Local\\MemoTrace\\logs</p>
</div></body></html>"""


def _single_instance():
    """返回 True 表示本进程是唯一实例；否则弹窗提示并退出。"""
    if sys.platform != 'win32':
        return True
    import ctypes
    ERROR_ALREADY_EXISTS = 183
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p   # 64 位句柄不被截断
    _single_instance._mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)  # 持有句柄至进程结束
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        ctypes.windll.user32.MessageBoxW(
            0, f'{APP_NAME} 客户端已在运行，请勿重复启动。', APP_NAME, 0x40)
        return False
    return True


def _pick_free_port():
    """向系统申请一个空闲端口（释放后到 Flask 绑定间有极小竞争窗口）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _wait_ready(port, timeout=600):
    """轮询服务端口，超时抛 RuntimeError。"""
    url = f'http://127.0.0.1:{port}/'
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError(f'服务在 {timeout} 秒内未就绪（端口 {port}）')


def _warm_ffmpeg(logger):
    """与 webui/app.py __main__ 保持一致：启动时预热 ffmpeg，把首次 spawn
    的不确定性放到无害环境里。"""
    try:
        from exporter.video_codec import find_ffmpeg
        import subprocess as sp
        ff = find_ffmpeg()
        if ff:
            sp.run([ff, '-version'], capture_output=True, timeout=30)
            logger.info('ffmpeg 预热完成: %s', ff)
    except Exception as e:
        logger.warning('ffmpeg 预热失败: %s', e)


def _thread_excepthook(logger):
    def hook(args):
        logger.error('线程异常退出 [%s]: %s: %s',
                     getattr(args.thread, 'name', '?'),
                     args.exc_type.__name__, args.exc_value,
                     exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
    threading.excepthook = hook


def main():
    if not _single_instance():
        sys.exit(0)

    import webview

    port = _pick_free_port()
    url = f'http://127.0.0.1:{port}'
    print(f'[i] {APP_NAME}客户端启动: {url}')
    window = webview.create_window(
        APP_NAME, html=LOADING_HTML,
        width=1280, height=860, min_size=(960, 640),
        background_color=BRAND_BG,
    )

    def boot():
        try:
            import app as webui                      # webui/app.py（不触发其 __main__）
            from wxManager.log import logger
            _thread_excepthook(logger)
            logger.info('客户端模块加载完成，开始初始化数据库')
            webui.init_database()                    # 首次运行会解密全部数据库，耗时较长
            threading.Thread(target=webui._auto_sync_loop, daemon=True).start()
            threading.Thread(target=_warm_ffmpeg, args=(logger,), daemon=True).start()
            threading.Thread(
                target=lambda: webui.app.run(host='127.0.0.1', port=port,
                                             threaded=True, use_reloader=False),
                daemon=True).start()
            _wait_ready(port)
            window.load_url(url)
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f'[!] 客户端启动失败: {e}', file=sys.stderr, flush=True)
            try:
                from wxManager.log import logger
                logger.exception('客户端启动失败')
            except Exception:
                pass
            try:
                window.load_html(_error_page(e))
            except Exception:
                pass

    threading.Thread(target=boot, daemon=True).start()
    webview.start()          # 阻塞至窗口关闭
    os._exit(0)              # 关窗即整体退出，回收所有 daemon 线程


if __name__ == '__main__':
    from multiprocessing import freeze_support
    freeze_support()
    main()
