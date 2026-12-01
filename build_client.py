#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
构建流忆桌面客户端：生成图标 -> PyInstaller 打包 -> 产物复制到 install 目录。

用法（用带完整依赖的系统 Python 运行）：
    python build_client.py
"""
import os
import shutil
import subprocess
import sys

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
INSTALL_DIR = os.path.normpath(os.path.join(PROJECT_ROOT, '..', 'memoTrace-install'))
EXE_NAME = 'memotrace-client'
ICON_PATH = os.path.join(PROJECT_ROOT, 'client.ico')
BRAND_GREEN = (7, 193, 96)          # 微信绿 #07C160


def gen_icon():
    """生成绿色圆角块 + 白色"忆"的多尺寸 ico（与 WebUI favicon 同款视觉）。"""
    from PIL import Image, ImageDraw, ImageFont
    S = 1024
    img = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * 0.22),
                        fill=BRAND_GREEN + (255,))
    font = None
    for fp in (r'C:\Windows\Fonts\msyhbd.ttc', r'C:\Windows\Fonts\simhei.ttf',
               '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'):
        try:
            font = ImageFont.truetype(fp, int(S * 0.62))
            break
        except (OSError, IOError):
            continue
    if font is None:
        font = ImageFont.load_default()
    bbox = d.textbbox((0, 0), '忆', font=font)
    w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    d.text(((S - w) / 2 - bbox[0], (S - h) / 2 - bbox[1]), '忆',
           font=font, fill=(255, 255, 255, 255))
    img.save(ICON_PATH, sizes=[(256, 256), (128, 128), (64, 64),
                               (48, 48), (32, 32), (16, 16)])
    print(f'[1/3] 图标已生成: {ICON_PATH}')


def build():
    cmd = [
        sys.executable, '-m', 'PyInstaller',
        '--noconsole', '--onefile',
        '--name', EXE_NAME,
        '--icon', ICON_PATH,
        # webui/app.py 等以顶层模块名导入（import app / import bootstrap），
        # 必须把 webui 目录加入分析路径，否则打包后报 ModuleNotFoundError
        '--paths', 'webui',
        '--add-data', 'webui/templates;templates',
        '--add-data', 'webui/static;static',
        # pywebview Windows 后端（WebView2 + pythonnet）完整收集，避免漏 dll
        '--collect-all', 'webview',
        '--collect-all', 'clr_loader',
        '--collect-all', 'pythonnet',
        'client.py',
    ]
    print('[2/3] PyInstaller 打包中（约 2~5 分钟）...')
    r = subprocess.run(cmd, cwd=PROJECT_ROOT)
    if r.returncode != 0:
        sys.exit(f'打包失败，退出码 {r.returncode}')
    src = os.path.join(PROJECT_ROOT, 'dist', f'{EXE_NAME}.exe')
    if not os.path.exists(src):
        sys.exit(f'未找到产物: {src}')


def deliver():
    os.makedirs(INSTALL_DIR, exist_ok=True)
    src = os.path.join(PROJECT_ROOT, 'dist', f'{EXE_NAME}.exe')
    dst = os.path.join(INSTALL_DIR, f'{EXE_NAME}.exe')
    shutil.copy2(src, dst)
    readme = os.path.join(INSTALL_DIR, '使用说明.txt')
    with open(readme, 'w', encoding='utf-8') as f:
        f.write(f"""流忆 · 桌面客户端
====================

启动
  双击 {EXE_NAME}.exe 即可。独立窗口运行，关闭窗口即退出程序。

说明
  1. 需要微信 4.x 在本机登录后才能同步数据（与网页版一致）。
  2. 客户端自动选择空闲端口，不会与旧版 memotrace-webui.exe 的 5000 端口冲突；
     但两者共用同一份解密数据库，请勿同时运行旧版与新版。
  3. 重复启动会被拦截（单实例保护）。
  4. 首次解密数据库耗时较长，启动页会一直显示"正在初始化"，请耐心等待。
  5. 日志目录：AppData\\Local\\MemoTrace\\logs。

数据
  解密数据与网页版完全同源（AppData 下的 MemoTrace 数据根目录），
  不存在第二份数据。
""")
    print(f'[3/3] 交付完成: {dst}')
    print(f'        {readme}')


if __name__ == '__main__':
    gen_icon()
    build()
    deliver()
