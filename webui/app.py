#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
留痕 WebUI —— 仿微信界面的聊天记录可视化、同步与导出
  浏览：左侧会话列表 + 右侧聊天窗口，支持文本/图片/语音/视频/文件/表情/引用等
  同步：检测微信登录状态；手动/自动增量同步（解密+WAL合并+原子替换+连接热重载）
  日历：按天查看哪些日期有聊天记录，点击日期跳转
  导出：CSV / TXT / JSON 同步下载；HTML(含媒体 zip) 后台任务 + 轮询下载
数据库访问：DBPool 连接池，每个请求独占实例并发读（见 db_pool.py）
数据来源：已解密数据库（数据根目录/<wxid>/db_storage，见 config.py）
"""
import csv
import io
import json
import os
import shutil
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
import zipfile
from datetime import date, datetime, timedelta

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

import bootstrap
from bootstrap import OUT_ROOT
from db_pool import DBPool

from flask import Flask, Response, abort, jsonify, render_template, request, send_file
from urllib.parse import urlsplit

from wxManager import Me, MessageType
from wxManager.log import logger
from wxManager.decrypt.decrypt_dat import decode_dat_v4
from exporter.exporter import decode_audio_to_mp3
from exporter.exporter_html import HtmlExporter
from exporter.video_codec import ensure_browser_playable
from exporter.config import FileType
from sync_engine import sync_databases, wechat_running, has_changes

# 打包 exe 时模板/静态资源在 sys._MEIPASS 根下（见 build-exe.yml 的 --add-data）
_FROZEN = getattr(sys, 'frozen', False)
_BASE_DIR = sys._MEIPASS if _FROZEN else os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__,
            template_folder=os.path.join(_BASE_DIR, 'templates'),
            static_folder=os.path.join(_BASE_DIR, 'static'))

_LOCAL_HOSTS = {'127.0.0.1', 'localhost', '[::1]', '::1'}


def _host_only(netloc):
    """从 Host/Origin 的 netloc 提取主机名（兼容 IPv6: [::1]:5000 -> ::1）"""
    netloc = (netloc or '').lower()
    if netloc.startswith('['):
        return netloc.split(']')[0].lstrip('[')
    return netloc.split(':')[0]


@app.before_request
def _local_api_guard():
    """本地 API 来源校验：
    - Host 必须是本机（防 DNS rebinding：恶意域名解析到 127.0.0.1 借浏览器访问）
    - 带 Origin/Referer 的请求（浏览器跨站请求必带其一）必须是本机页面发出，
      防止任意网页用 <img>/<form> 触发导出、弹文件夹选择框等副作用接口
    无 Origin/Referer 的裸请求（curl、本机程序）不拦截——本工具威胁模型是浏览器侧。"""
    if not request.path.startswith('/api/'):
        return None
    if _host_only(request.host) not in _LOCAL_HOSTS:
        return jsonify({'error': '拒绝访问：非本机来源'}), 403
    origin = request.headers.get('Origin', '')
    referer = request.headers.get('Referer', '')
    if origin or referer:
        try:
            src_host = _host_only(urlsplit(origin or referer).netloc)
        except ValueError:
            return jsonify({'error': '拒绝访问：来源非法'}), 403
        if src_host not in _LOCAL_HOSTS:
            return jsonify({'error': '拒绝访问：非本机页面发起'}), 403
    return None


SYNC_LOCK = threading.Lock()  # 防止并发同步

# 微信登录状态检测：psutil 全量扫进程较重，30 秒内复用缓存结果；
# 前端轮询状态接口时到期自动重检（等效每 30 秒检测一次），手动检测走 force
WX_CHECK_INTERVAL = 30
_wx_status = {'running': None, 'ts': 0.0}
# 账号切换状态机：登录态 false→true 时置 need_check，后台核对当前登录账号
_account_state = {'need_check': False, 'switching': False, 'error': None}
_wx_check_lock = threading.Lock()


def get_wechat_running(force: bool = False) -> bool:
    now = time.time()
    with _wx_check_lock:
        if not (force or _wx_status['running'] is None) \
                and now - _wx_status['ts'] < WX_CHECK_INTERVAL:
            return _wx_status['running']
        prev = _wx_status['running']
        running = wechat_running()
        _wx_status['running'] = running
        _wx_status['ts'] = time.time()
        if prev is False and running:
            _account_state['need_check'] = True  # 重新登录：需核对是否换了账号
        return running

DB_POOL = None         # DBPool，init_database 里创建
CACHE_DIR = ''         # 媒体解密缓存根目录
EXPORT_DIR = ''        # 导出产物根目录
ME_WXID = ''
DB_DIR = ''            # 解密数据库目录（热重载用）

# 同步运行时状态（settings 持久化到磁盘）
SYNC = {
    'running': False,
    'auto': False,          # 自动同步开关
    'interval': 60,         # 自动同步间隔（秒）
    'sync_gh': True,        # 是否同步公众号新消息（关闭后保留已同步历史，不再更新）
    'last_sync': 0,         # 上次同步时间戳
    'last_result': None,    # {changed, skipped, sessions:[{name,range}], error}
    'export_dir': '',       # 导出根目录（UI 可设；空 = 默认 OUT_ROOT/{wxid}/导出UI）
    'auto_clean': False,    # 导出成功后自动清理工作目录中间文件（zip 成品保留）
}
SETTINGS_FILE = ''

# 联系人名缓存（会话列表批量取名，避免每个会话一次单查）
_NAME_TTL = 30.0
_NAME_CACHE = {'ts': 0.0, 'map': {}}

# HTML 后台导出任务表 {id: job}
EXPORT_JOBS = {}
_EXPORT_LOCK = threading.Lock()

# 媒体解密缓存的候选扩展名（decode_dat_v4 落盘后缀全集）
_CACHE_EXTS = ('jpg', 'png', 'gif', 'bmp', 'webp', 'wxgf')


# ---------------------------------------------------------------- 初始化
def _load_settings():
    global SETTINGS_FILE
    SETTINGS_FILE = os.path.join(OUT_ROOT, ME_WXID, 'webui_settings.json')
    # auto 开关不做持久化：程序启动默认手动同步，需要自动时在界面开启
    SYNC['auto'] = False
    if os.path.isfile(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, encoding='utf-8') as f:
                s = json.load(f)
            SYNC['interval'] = max(15, int(s.get('interval', 60)))
            SYNC['sync_gh'] = bool(s.get('sync_gh', True))
            SYNC['last_sync'] = float(s.get('last_sync', 0))
            SYNC['last_result'] = s.get('last_result')
            SYNC['export_dir'] = str(s.get('export_dir', '') or '')
            SYNC['auto_clean'] = bool(s.get('auto_clean', False))
        except Exception:
            pass


def _save_settings():
    try:
        with open(SETTINGS_FILE, 'w', encoding='utf-8') as f:
            json.dump({'interval': SYNC['interval'], 'sync_gh': SYNC['sync_gh'],
                       'last_sync': SYNC['last_sync'], 'last_result': SYNC['last_result'],
                       'export_dir': SYNC['export_dir'],
                       'auto_clean': SYNC['auto_clean'],
                       }, f, ensure_ascii=False)
    except OSError:
        pass


def _export_root():
    """导出根目录：UI 设置的路径优先，未设置用默认 OUT_ROOT/{wxid}/导出UI"""
    return SYNC.get('export_dir') or EXPORT_DIR


def init_database():
    global DB_POOL, CACHE_DIR, EXPORT_DIR, ME_WXID, DB_DIR
    wxid, db_dir = bootstrap.init_account(OUT_ROOT)
    me = Me()
    if not getattr(me, 'wx_dir', ''):
        raise RuntimeError('info.json 缺少 wx_dir，请先运行 run_memotrace.py')
    ME_WXID, DB_DIR = wxid, db_dir
    DB_POOL = DBPool(lambda: bootstrap.open_database(db_dir))

    CACHE_DIR = os.path.join(OUT_ROOT, wxid, 'media_cache')
    EXPORT_DIR = os.path.join(OUT_ROOT, wxid, '导出UI')
    os.makedirs(os.path.join(CACHE_DIR, 'image'), exist_ok=True)
    os.makedirs(os.path.join(CACHE_DIR, 'voice'), exist_ok=True)
    os.makedirs(EXPORT_DIR, exist_ok=True)
    _load_settings()
    # 预热 4.1 图片解密 key（MMKV 离线派生，写入磁盘缓存供多进程子进程使用）
    from wxManager.decrypt.decrypt_dat import get_v2_keys
    keys = get_v2_keys()
    if not keys:
        print('[!] 警告：未能从 MMKV 派生图片解密 key，图片可能无法显示')
    else:
        print(f'[i] 图片解密 key 已派生（{len(keys)} 个候选）')
    print(f'[i] 账号 {wxid} 数据库已连接')


def _do_account_check():
    """后台核对当前登录账号：换了账号则重绑数据源。

    已解密过的新账号直接切换（秒切）；全新账号现场提取密钥并解密（约十几秒）。
    由 /api/sync/status 在 need_check 置位时触发（switching 已由调用方原子置位）。
    """
    global DB_POOL, CACHE_DIR, EXPORT_DIR, ME_WXID, DB_DIR
    try:
        if SYNC['running']:
            return  # 正在同步：保留 need_check，下次轮询重试
        from wxManager.decrypt import get_info_v4
        infos = get_info_v4()
        target = next((i for i in infos if i.wxid), None)
        if target is None:
            _account_state['need_check'] = False
            return
        if target.wxid == ME_WXID:
            _account_state['need_check'] = False
            print('[i] 账号核对完成：登录账号未变化')
            return
        new_wxid = target.wxid
        db_dir = os.path.join(OUT_ROOT, new_wxid, 'db_storage')
        if not os.path.isfile(os.path.join(db_dir, 'contact', 'contact.db')):
            print(f'[i] 检测到新账号 {new_wxid}，正在解密数据（首次约十几秒）...')
            db_dir = bootstrap.ensure_decrypted(OUT_ROOT)
        else:
            print(f'[i] 检测到账号切换: {ME_WXID} -> {new_wxid}，加载已有数据')
            bootstrap.setup_me(new_wxid, db_dir)
        # 数据就绪：等旧连接池在途请求归还，再整体切换数据源
        new_pool = DBPool(lambda: bootstrap.open_database(db_dir))
        with DB_POOL.exclusive():
            pass
        DB_POOL = new_pool
        ME_WXID, DB_DIR = new_wxid, db_dir
        CACHE_DIR = os.path.join(OUT_ROOT, new_wxid, 'media_cache')
        EXPORT_DIR = os.path.join(OUT_ROOT, new_wxid, '导出UI')
        os.makedirs(os.path.join(CACHE_DIR, 'image'), exist_ok=True)
        os.makedirs(os.path.join(CACHE_DIR, 'voice'), exist_ok=True)
        os.makedirs(EXPORT_DIR, exist_ok=True)
        _load_settings()                       # 新账号各自的设置/同步指纹
        _NAME_CACHE['ts'] = 0.0                # 联系人名缓存按账号失效
        _NAME_CACHE['map'] = {}
        SYNC['last_result'] = None             # 旧账号的同步结果不再展示
        _account_state['need_check'] = False
        print(f'[i] 已切换到账号 {new_wxid}')
    except Exception as e:
        _account_state['error'] = str(e)
        _account_state['need_check'] = False
        print(f'[!] 账号核对/切换失败: {e}')
    finally:
        _account_state['switching'] = False


# ---------------------------------------------------------------- 同步
def _sessions_snapshot(database):
    """{username: last_timestamp}，用于对比同步前后哪些会话有更新"""
    try:
        return {s[0]: s[4] for s in database.get_session() if s[0]}
    except Exception:
        return {}


def _contact_names(database) -> dict:
    """{username: (remark, nick_name)}，带 TTL 缓存"""
    now = time.time()
    if now - _NAME_CACHE['ts'] > _NAME_TTL:
        try:
            _NAME_CACHE['map'] = database.get_contact_name_map() or {}
            _NAME_CACHE['ts'] = now
        except Exception:
            pass
    return _NAME_CACHE['map']


def _name_of(names: dict, username: str) -> str:
    remark, nickname = names.get(username, ('', ''))
    return remark or nickname or username


def _fmt_range(ts1, ts2):
    f1, f2 = '%m-%d %H:%M', '%m-%d %H:%M'
    if ts1 and datetime.fromtimestamp(ts1).date() == datetime.fromtimestamp(ts2).date():
        f2 = '%H:%M'
    a = datetime.fromtimestamp(ts1).strftime(f1) if ts1 else '—'
    b = datetime.fromtimestamp(ts2).strftime(f2)
    return f'{a} ~ {b}'


# 会话类型：微信 4.0 的 SessionTable.type 恒为 0，无法用于区分，只能按会话 ID 规则判定
KIND_LABELS = [('contact', '好友'), ('chatroom', '群聊'), ('gh', '公众号'), ('system', '系统通知')]
_SYSTEM_USERS = {'notifymessage', 'qqmail', 'brandsessionholder', 'brandservicesessionholder'}


def _session_kind(username: str) -> str:
    if username.startswith('gh_'):
        return 'gh'
    if username.endswith('@chatroom'):
        return 'chatroom'
    if username in _SYSTEM_USERS:
        return 'system'
    return 'contact'


def do_sync(manual=False):
    """增量同步：等在用连接归还 -> 关闭全部连接 -> 解密变更库(含WAL) -> 原子替换 -> 新建连接"""
    with SYNC_LOCK:
        if SYNC['running']:
            return {'running': True, 'last_result': SYNC['last_result']}
        SYNC['running'] = True
    result = {'error': None}
    try:
        if not wechat_running():
            logger.warning('同步中止：未检测到微信进程（若微信实际在运行，属检测误报，请查 logs）')
            result['error'] = '未检测到微信，请先在本机登录微信'
            SYNC['last_result'] = result
            return result
        wx_dir = Me().wx_dir
        if not has_changes(wx_dir, OUT_ROOT, ME_WXID):
            # 无变更：不动连接，避免打断正在进行的请求
            result['changed'] = 0
            result['skipped'] = 0
            result['sessions'] = []
            result['has_update'] = False
            SYNC['last_sync'] = time.time()
            SYNC['last_result'] = result
            _save_settings()
            return result
        with DB_POOL.checkout() as database:
            before = _sessions_snapshot(database)
        with DB_POOL.exclusive():  # 等全部请求结束并关闭连接后再替换文件
            try:
                r = sync_databases(wx_dir, OUT_ROOT, ME_WXID, sync_gh=SYNC['sync_gh'])
            except Exception as e:
                r = {'changed': [], 'skipped': 0, 'error': f'{e}'}
        _NAME_CACHE['ts'] = 0  # 联系人可能有更新
        with DB_POOL.checkout() as database:
            after = _sessions_snapshot(database)
            names = _contact_names(database)

        result['changed'] = len(r.get('changed') or [])
        result['skipped'] = r.get('skipped', 0)
        result['skipped_files'] = r.get('skipped_files') or []
        result['error'] = r.get('error')
        # 会话级变化：哪些聊天更新了、覆盖的时间段
        sessions = []
        for username, new_ts in after.items():
            old_ts = before.get(username)
            if not new_ts or (old_ts and new_ts <= old_ts):
                continue
            if not SYNC['sync_gh'] and username.startswith('gh_'):
                continue  # 公众号同步已关闭：会话时间戳变了但没有新消息可读，不展示
            if username in _EMPTY_CONTAINER_USERS:
                continue  # 空白容器：其内容已由各 gh_ 公众号会话单独承载，不重复计入
            sessions.append({
                'username': username,
                'name': _name_of(names, username),
                'kind': _session_kind(username),
                'range': _fmt_range(old_ts or new_ts, new_ts),
                'ts': new_ts,
                'is_new': old_ts is None,
            })
        sessions.sort(key=lambda x: -x['ts'])
        result['sessions'] = sessions[:50]
        # 有聊天更新的联系人数（会话级），不受上面列表 50 条截断影响
        result['sessions_total'] = len(sessions)
        # 按类型分类计数（好友/群聊/公众号/系统通知），同样不受 50 条截断影响
        result['kinds'] = {k: sum(1 for s in sessions if s['kind'] == k) for k, _ in KIND_LABELS}
        result['has_update'] = bool(sessions) or result['changed'] > 0
        SYNC['last_sync'] = time.time()
        SYNC['last_result'] = result
        _save_settings()
        return result
    finally:
        SYNC['running'] = False
        _save_settings()


def _auto_sync_loop():
    """自动同步：每 3 秒探测开关，但按 SYNC['interval']（秒）控制实际同步节奏。"""
    while True:
        try:
            interval = max(15, int(SYNC.get('interval') or 60))
            due = time.time() - SYNC['last_sync'] >= interval
            if SYNC['auto'] and not SYNC['running'] and due:
                do_sync()
        except Exception as e:
            try:
                logger.warning('自动同步循环异常: %s', e)
            except Exception:
                pass
        time.sleep(3)


@app.route('/api/sync/status')
def api_sync_status():
    running = get_wechat_running()
    # 重新登录（false→true）后核对账号；switching 原子置位防止重复起线程
    if _account_state['need_check'] and not _account_state['switching']:
        _account_state['switching'] = True
        threading.Thread(target=_do_account_check, daemon=True).start()
    return jsonify({
        'wechat_running': running,
        'me_wxid': ME_WXID,
        'switching': _account_state['switching'],
        'account_error': _account_state['error'],
        'running': SYNC['running'],
        'auto': SYNC['auto'],
        'interval': SYNC['interval'],
        'sync_gh': SYNC['sync_gh'],
        'last_sync': SYNC['last_sync'],
        'last_result': SYNC['last_result'],
        'export_dir': _export_root(),
        'auto_clean': SYNC['auto_clean'],
        'me': {'wxid': ME_WXID, 'name': getattr(Me(), 'name', '') or ME_WXID},
    })


@app.route('/api/sync', methods=['POST'])
def api_sync():
    r = do_sync(manual=True)
    return jsonify(r)


@app.route('/api/wechat/check', methods=['POST'])
def api_wechat_check():
    """手动触发微信登录状态检测（绕过 30 秒缓存）"""
    return jsonify({'wechat_running': get_wechat_running(force=True)})


@app.route('/api/sync/settings', methods=['POST'])
def api_sync_settings():
    data = request.get_json(silent=True) or {}
    if 'auto' in data:
        SYNC['auto'] = bool(data['auto'])
    if 'interval' in data:
        try:
            SYNC['interval'] = max(15, int(data['interval']))
        except (TypeError, ValueError):
            pass
    if 'sync_gh' in data:
        SYNC['sync_gh'] = bool(data['sync_gh'])
    if 'auto_clean' in data:
        SYNC['auto_clean'] = bool(data['auto_clean'])
    if 'export_dir' in data:
        # 导出根目录：空串恢复默认；非法/不可创建的路径静默拒绝（返回值会带回生效值）
        d = str(data.get('export_dir') or '').strip().strip('"')
        if not d:
            SYNC['export_dir'] = ''
        else:
            try:
                d = os.path.abspath(os.path.expanduser(d))
                os.makedirs(d, exist_ok=True)
                SYNC['export_dir'] = d
            except OSError:
                pass
    _save_settings()
    return jsonify({'auto': SYNC['auto'], 'interval': SYNC['interval'], 'sync_gh': SYNC['sync_gh'],
                    'export_dir': _export_root(), 'auto_clean': SYNC['auto_clean']})


@app.route('/api/calendar')
def api_calendar():
    u = request.args.get('u', '')
    with DB_POOL.checkout() as database:
        try:
            dates = database.get_messages_calendar(u) or []
        except Exception:
            dates = []
    return jsonify({'dates': dates})


# ---------------------------------------------------------------- 序列化
def serialize_message(msg, username):
    t = msg.type
    # 群聊按每条消息的发送者取头像；单聊自己发的消息取本人头像，
    # 否则统一取 talker_id（对方）
    if msg.is_chatroom():
        avatar_id = msg.sender_id
    elif msg.is_sender and ME_WXID:
        avatar_id = ME_WXID
    else:
        avatar_id = msg.talker_id
    m = {
        'id': str(msg.server_id),
        'sort_seq': msg.sort_seq,
        'type_id': int(t),
        'type': MessageType.name(t),
        'is_sender': bool(msg.is_sender),
        'time': msg.str_time,
        'timestamp': msg.timestamp,
        'sender': msg.display_name or msg.sender_id,
        'sender_id': msg.sender_id,
        'avatar': f'/api/avatar/{avatar_id}',
    }
    u = f'u={username}'

    if t == MessageType.Text:
        m['text'] = msg.content
    elif t == MessageType.Quote:
        m['text'] = msg.content
        try:
            q = msg.quote_message
            if q.type == MessageType.Quote:
                m['quote'] = {'sender': q.display_name, 'text': q.content}
            else:
                m['quote'] = {'sender': q.display_name, 'text': q.to_text()[:500]}
        except Exception:
            m['quote'] = None
    elif t == MessageType.Image:
        m['img'] = f'/api/media/image/{msg.server_id}?{u}&t=raw'
        m['thumb'] = f'/api/media/image/{msg.server_id}?{u}&t=thumb'
    elif t == MessageType.Video:
        m['video'] = f'/api/media/video/{msg.server_id}?{u}'
        m['thumb'] = f'/api/media/video/{msg.server_id}?{u}&t=thumb'
        m['duration'] = getattr(msg, 'duration', 0)
        m['video_ok'] = os.path.isfile(os.path.join(Me().wx_dir, getattr(msg, 'path', '') or 'x'))
    elif t == MessageType.Audio:
        m['voice'] = f'/api/media/voice/{msg.server_id}?{u}'
        m['duration'] = getattr(msg, 'duration', 0)
        m['voice_text'] = getattr(msg, 'audio_text', '') or ''
    elif t == MessageType.File:
        m['file_name'] = msg.file_name
        try:
            m['file_size'] = msg.get_file_size()
        except Exception:
            m['file_size'] = f'{msg.file_size} B'
        m['download'] = f'/api/media/file/{msg.server_id}?{u}'
    elif t == MessageType.Emoji:
        # 表情统一走后端接口：CDN 外链会过期且部分资源 AES 加密，
        # 直接挂 <img> 会显示不出；由接口负责下载/解密/缓存
        m['img'] = f'/api/media/emoji/{msg.server_id}?{u}'
    elif t in (MessageType.LinkMessage, MessageType.LinkMessage2, MessageType.LinkMessage4,
               MessageType.LinkMessage5, MessageType.LinkMessage6):
        m['title'] = getattr(msg, 'title', '')
        m['href'] = getattr(msg, 'href', '')
        m['desc'] = getattr(msg, 'description', '')
    else:
        try:
            m['text'] = (msg.to_text() or '')[:600]
        except Exception:
            m['text'] = f'[{m["type"]}]'
    return m


def is_system_like(t):
    return t in (MessageType.System, MessageType.Pat, MessageType.Voip)


# ---------------------------------------------------------------- 页面与基础 API
@app.route('/')
def index():
    return render_template('index.html')


# 微信内部容器会话：本身不存储消息（内容分散在各 gh_ 品牌公众号名下，
# 那些会话会单独列出且可正常打开），容器自身打开必然空白，故不在列表展示
_EMPTY_CONTAINER_USERS = {'brandsessionholder', 'brandservicesessionholder'}


@app.route('/api/sessions')
def api_sessions():
    out = []
    if not get_wechat_running():
        # 微信未登录：接口层直接清空会话列表（隐私保护，磁盘解密数据保留，
        # 重新登录后自动恢复；换账号则由后台核对任务切换数据源）
        return jsonify(out)
    with DB_POOL.checkout() as database:
        sessions = database.get_session()
        names = _contact_names(database)
    for s in sessions:
        username = s[0]
        if not username or username in _EMPTY_CONTAINER_USERS:
            continue
        last_timestamp = s[4]
        summary = s[5] or ''
        out.append({
            'username': username,
            'name': _name_of(names, username),
            'avatar': f'/api/avatar/{username}',
            'time': datetime.fromtimestamp(last_timestamp).strftime('%m/%d') if last_timestamp else '',
            'ts': last_timestamp,
            'summary': summary[:60],
            'is_chatroom': username.endswith('@chatroom'),
        })
    return jsonify(out)


@app.route('/api/avatar/<wxid>')
def api_avatar(wxid):
    buf = b''
    with DB_POOL.checkout() as database:
        try:
            buf = database.get_avatar_buffer(wxid) or b''
        except Exception:
            pass
    if buf:
        return Response(buf, mimetype='image/png')
    # 兜底：灰色占位头像（内嵌 SVG）
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80">'
           '<rect width="80" height="80" rx="8" fill="#c8c9cd"/>'
           '<circle cx="40" cy="31" r="15" fill="#fff"/>'
           '<path d="M14 70c3-16 14-24 26-24s23 8 26 24z" fill="#fff"/></svg>')
    return Response(svg, mimetype='image/svg+xml')


@app.route('/api/messages')
def api_messages():
    username = request.args.get('u', '')
    if not get_wechat_running():
        # 微信未登录：消息正文一并清空（与会话列表同口径）
        return jsonify({'messages': [], 'has_more': False, 'next_before': 0,
                        'has_more_new': False, 'next_after': 0})
    try:
        num = min(int(request.args.get('num', 50)), 200)
    except ValueError:
        num = 50
    before = request.args.get('before', '')
    after = request.args.get('after', '')
    day = request.args.get('date', '')

    def _to_int(v, default=0):
        try:
            return int(v)
        except (TypeError, ValueError):
            return default

    day_lower = day_upper = None
    if day:  # 日历跳转：日期边界与聊天日历同口径（create_time，秒级）
        try:
            d = datetime.strptime(day, '%Y-%m-%d')
            day_lower = int(d.timestamp())
            day_upper = int((d + timedelta(days=1)).timestamp())
        except ValueError:
            pass

    if after:  # 向下翻页：按 sort_seq 全序顺延（与微信展示顺序一致，跨日无缝续读）
        cursor = _to_int(after)
        with DB_POOL.checkout() as database:
            msgs, next_after = database.get_messages_after(username, cursor, num)
        next_before, has_more, has_more_new = 0, False, next_after != 0
    else:  # 初始加载 / 向上翻页：取游标之前（时间更早）的消息
        cursor = _to_int(before)
        if day_lower is not None:
            # 选中日内（create_time 口径，与日历一致）取游标之前的消息
            with DB_POOL.checkout() as database:
                msgs, bk, _fw = database.get_messages_by_day(username, day_lower, day_upper, num, cursor)
            if len(msgs) < num:
                # 当日取尽：自动越界续取更早日期的消息（游标仍按 sort_seq 衔接，不重不漏）
                need = num - len(msgs)
                with DB_POOL.checkout() as database:
                    more, bk2, _fw2 = database.get_messages_by_day(username, 0, day_lower, need, cursor)
                msgs += more
                bk = bk2 if len(more) == need else 0
            next_before = bk
            # 向下游标 = 已取消息中最大的 sort_seq + 1，向下滚动时按展示顺序无缝顺延到后续日期
            next_after = msgs[0].sort_seq + 1 if msgs else 0
        else:
            with DB_POOL.checkout() as database:
                msgs, next_before = database.get_messages_by_num(username, cursor or 2 ** 62, num)
            next_after = 0
        has_more, has_more_new = next_before != 0, False

    msgs.sort(key=lambda m: m.sort_seq)  # 统一按时间正序输出
    data = [serialize_message(x, username) for x in msgs]
    return jsonify({
        'messages': data,
        'has_more': has_more,
        'next_before': next_before,
        'has_more_new': has_more_new,
        'next_after': next_after,
    })


# ---------------------------------------------------------------- 媒体
def _get_message(database, username, sid):
    msg = database.get_message_by_server_id(username, int(sid))
    if msg is None:
        abort(404, '消息不存在（可能未包含在该账号数据库中）')
    return msg


def _cached_media(out_dir: str, name: str) -> str:
    """按已知扩展名直查缓存，避免每次请求 os.listdir 扫全目录"""
    for ext in _CACHE_EXTS:
        path = os.path.join(out_dir, f'{name}.{ext}')
        if os.path.isfile(path):
            return path
    return ''


@app.route('/api/media/image/<sid>')
def media_image(sid):
    username = request.args.get('u', '')
    kind = request.args.get('t', 'raw')
    with DB_POOL.checkout() as database:
        msg = _get_message(database, username, sid)
    src_rel = getattr(msg, 'thumb_path', '') if kind == 'thumb' else getattr(msg, 'path', '')
    if not src_rel:
        abort(404, '图片文件缺失（可能未下载）')
    src = os.path.join(Me().wx_dir, src_rel)
    out_dir = os.path.join(CACHE_DIR, 'image')
    name = f'{kind}_{sid}'
    cached = _cached_media(out_dir, name)
    if cached:
        return send_file(cached, max_age=86400)
    with DB_POOL.checkout() as database:
        try:
            out = decode_dat_v4(Me().xor_key, src, out_dir, name)
        except Exception:
            out = ''
    if not out or not os.path.isfile(out):
        abort(404, '图片解密失败或文件不存在')
    return send_file(out, max_age=86400)


from exporter.emoji_fetch import (fetch_emoji as _fetch_emoji,
                                  image_ext as _emoji_ext,
                                  find_cached as _emoji_cached,
                                  save_emoji as _save_emoji)

import re as _re
_EMOJI_MD5_RE = _re.compile(r'^[0-9a-fA-F]{32}$')


def _emoji_key(md5: str, sid) -> str:
    """统一缓存键：合法 md5 用 md5，否则回退 sid（预下载与在线请求必须一致）。"""
    return md5 if _EMOJI_MD5_RE.match(md5 or '') else f'sid_{sid}'


@app.route('/api/media/emoji/<sid>')
def media_emoji(sid):
    try:
        int(sid)                       # sid 必须是数字，避免异常 500
    except (TypeError, ValueError):
        abort(404, '无效的消息 ID')
    username = request.args.get('u', '')
    with DB_POOL.checkout() as database:
        msg = _get_message(database, username, sid)
        md5 = getattr(msg, 'md5', '') or ''
        xml_url = getattr(msg, 'url', '') or ''
        aes_key = cdn_url = ''
        if md5:
            try:
                info = database.emotion_db.get_emoji_info(md5) or {}
                aes_key = info.get('aes_key') or ''
                cdn_url = info.get('cdn_url') or ''
            except Exception:
                pass
    url = cdn_url or xml_url
    if url:
        from html import unescape
        url = unescape(url)               # XML 里取出的链接带 &amp;，需还原
    if not url:
        abort(404, '表情无可用来源（本地无记录且 XML 无链接）')
    out_dir = os.path.join(CACHE_DIR, 'emoji')
    name = f'e_{_emoji_key(md5, sid)}'   # md5 经校验，杜绝路径穿越
    cached = _cached_media(out_dir, name)
    if cached:
        return send_file(cached, max_age=86400)
    data = _fetch_emoji(url, aes_key)
    if not data:
        abort(404, '表情下载或解密失败（CDN 可能已过期）')
    final = _save_emoji(data, out_dir, name)
    if final and os.path.isfile(final):
        return send_file(final, max_age=86400)
    # 落盘失败（目录只读等）：用内存响应，避免 send_file 指向不存在的文件
    return send_file(io.BytesIO(data), mimetype='image/' + _emoji_ext(data),
                     max_age=86400)


# ─── 全量预下载表情包 ───
EMOJI_PREFETCH = {'running': False, 'total': 0, 'done': 0,
                  'ok': 0, 'skip': 0, 'fail': 0}
_EMOJI_PREFETCH_LOCK = threading.Lock()


def _emoji_prefetch_worker():
    """遍历全部会话的表情消息，逐个下载/解密并缓存到 media_cache/emoji。
    DB 只在前半段（枚举+查 emotion 表）占用，下载阶段不占连接池。"""
    try:
        with DB_POOL.checkout() as database:
            tasks = []
            seen = set()
            for s in database.get_session():
                u = s[0] if isinstance(s, (tuple, list)) else s['username']
                try:
                    msgs = database.get_messages(u, (0, 2 ** 62))
                except Exception:
                    continue
                for m in msgs:
                    if int(getattr(m, 'type', 0) or 0) != int(MessageType.Emoji):
                        continue
                    md5 = getattr(m, 'md5', '') or ''
                    key = _emoji_key(md5, m.server_id)   # 与在线接口统一缓存键
                    if key in seen:
                        continue
                    seen.add(key)
                    aes = cdn = ''
                    if md5:
                        try:
                            info = database.emotion_db.get_emoji_info(md5) or {}
                            aes = info.get('aes_key') or ''
                            cdn = info.get('cdn_url') or ''
                        except Exception:
                            pass
                    tasks.append((key, cdn or (getattr(m, 'url', '') or ''), aes))
        EMOJI_PREFETCH.update(total=len(tasks), done=0, ok=0, skip=0, fail=0)
        out_dir = os.path.join(CACHE_DIR, 'emoji')
        logger.info('表情包预下载开始，共 %d 个', len(tasks))
        done_cnt = [0]
        lock = threading.Lock()

        def _one(task):
            key, url, aes = task
            try:
                if _emoji_cached(out_dir, f'e_{key}'):
                    with lock:
                        EMOJI_PREFETCH['skip'] += 1
                    return
                data = _fetch_emoji(url, aes) if url else b''
                ok = bool(data) and bool(_save_emoji(data, out_dir, f'e_{key}'))
                with lock:
                    if ok:
                        EMOJI_PREFETCH['ok'] += 1
                    else:
                        EMOJI_PREFETCH['fail'] += 1
            finally:
                with lock:
                    done_cnt[0] += 1
                    EMOJI_PREFETCH['done'] = done_cnt[0]

        with ThreadPoolExecutor(max_workers=8) as pool:
            for _ in pool.map(_one, tasks):
                pass
        logger.info('表情包预下载结束：新下 %d / 已有 %d / 失败 %d / 共 %d',
                    EMOJI_PREFETCH['ok'], EMOJI_PREFETCH['skip'],
                    EMOJI_PREFETCH['fail'], EMOJI_PREFETCH['total'])
    except Exception as e:
        logger.exception('表情包预下载异常: %s', e)
    finally:
        EMOJI_PREFETCH['running'] = False


@app.route('/api/emoji/prefetch', methods=['POST'])
def emoji_prefetch_start():
    with _EMOJI_PREFETCH_LOCK:          # 检查+置位原子化，防并发双击启动两个 worker
        if EMOJI_PREFETCH['running']:
            return jsonify({'ok': False, 'msg': '已在进行中'})
        EMOJI_PREFETCH.update(running=True, total=0, done=0, ok=0, skip=0, fail=0)
        threading.Thread(target=_emoji_prefetch_worker, daemon=True).start()
    return jsonify({'ok': True})


@app.route('/api/emoji/prefetch/status')
def emoji_prefetch_status():
    return jsonify(EMOJI_PREFETCH)


def _video_thumb_file(msg):
    """视频封面实际落盘名与 db 记录常不一致：依次尝试多个候选"""
    wx_dir = Me().wx_dir
    cands = []
    tp = getattr(msg, 'thumb_path', '') or ''
    p = getattr(msg, 'path', '') or ''
    if tp:
        cands.append(tp)
    if p:
        stem = os.path.splitext(p)[0]
        cands.append(stem + '_thumb.jpg')
        cands.append(stem + '.jpg')
    for c in cands:
        fp = os.path.join(wx_dir, c)
        if os.path.isfile(fp):
            return fp
    return ''


@app.route('/api/media/video/<sid>')
def media_video(sid):
    username = request.args.get('u', '')
    kind = request.args.get('t', 'raw')
    with DB_POOL.checkout() as database:
        msg = _get_message(database, username, sid)
    if kind == 'thumb':
        src = _video_thumb_file(msg)
        if not src:
            abort(404, '封面不存在')
        out_dir = os.path.join(CACHE_DIR, 'image')
        name = f'vthumb_{sid}'
        cached = _cached_media(out_dir, name)
        if cached:
            return send_file(cached, max_age=86400)
        try:
            out = decode_dat_v4(Me().xor_key, src, out_dir, name)
        except Exception:
            out = ''
        if out and os.path.isfile(out):
            return send_file(out, max_age=86400)
        abort(404)
    src = os.path.join(Me().wx_dir, getattr(msg, 'path', '') or '')
    if not os.path.isfile(src):
        abort(404, '视频文件缺失（可能未下载）')
    # 微信视频多为 H.265/HEVC，浏览器 <video> 播不了：有 ffmpeg 时转码 H.264 并缓存
    out_dir = os.path.join(CACHE_DIR, 'video')
    name = f'v_{sid}_{int(os.path.getmtime(src))}'
    playable = ensure_browser_playable(src, out_dir, name)
    if request.args.get('dl'):
        # 手动下载：直接给原文件，本地播放器无编码限制
        dl_name = os.path.basename(getattr(msg, 'path', '') or f'{sid}.mp4') or f'{sid}.mp4'
        return send_file(src, mimetype='video/mp4', as_attachment=True, download_name=dl_name)
    return send_file(playable, mimetype='video/mp4', conditional=True)


@app.route('/api/media/voice/<sid>')
def media_voice(sid):
    username = request.args.get('u', '')
    out_dir = os.path.join(CACHE_DIR, 'voice')
    mp3 = os.path.join(out_dir, f'{sid}.mp3')
    if not os.path.isfile(mp3):
        with DB_POOL.checkout() as database:
            msg = _get_message(database, username, sid)
            buf = database.get_media_buffer(msg.server_id) or b''
        if not buf:
            abort(404, '语音数据缺失')
        out = decode_audio_to_mp3(buf, out_dir, str(sid))
        if not out or not os.path.isfile(out):
            abort(500, '语音转码失败')
    return send_file(mp3, mimetype='audio/mpeg', max_age=86400)


@app.route('/api/media/file/<sid>')
def media_file(sid):
    username = request.args.get('u', '')
    with DB_POOL.checkout() as database:
        msg = _get_message(database, username, sid)
    src = os.path.join(Me().wx_dir, getattr(msg, 'path', '') or '')
    if not os.path.isfile(src):
        abort(404, '文件缺失（可能未下载）')
    return send_file(src, as_attachment=True,
                     download_name=getattr(msg, 'file_name', None) or os.path.basename(src))


# ---------------------------------------------------------------- 导出
def _time_range(args):
    """导出时间范围：自定义 start/end（YYYY-MM-DD，含端日）优先，否则按 days 天数。
    返回 (start, end) 日期二元组（end 为次日零点，与 days 语义一致），None 表示全部。"""
    start_s, end_s = args.get('start', ''), args.get('end', '')
    if start_s and end_s:
        try:
            d1 = datetime.strptime(start_s, '%Y-%m-%d').date()
            d2 = datetime.strptime(end_s, '%Y-%m-%d').date()
            if d1 > d2:
                d1, d2 = d2, d1
            return (d1, d2 + timedelta(days=1))
        except ValueError:
            pass  # 日期非法则回落到天数模式
    days = args.get('days', 30)
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = 30
    if days <= 0:
        return None
    end = date.today() + timedelta(days=1)
    return (end - timedelta(days=days), end)


def _range_dates(args, username):
    """导出范围的实体日期 (起始日, 结束日)（含两端，date 对象），用于目录与 zip 命名。
    自定义 start/end 优先；days=N -> 结束日（今天）往前推 N 天；
    全部 -> 该联系人最早~最晚消息的真实日期。"""
    start_s, end_s = args.get('start', ''), args.get('end', '')
    if start_s and end_s:
        try:
            d1 = datetime.strptime(start_s, '%Y-%m-%d').date()
            d2 = datetime.strptime(end_s, '%Y-%m-%d').date()
            return (d1, d2) if d1 <= d2 else (d2, d1)
        except ValueError:
            pass  # 日期非法则回落到天数模式
    try:
        days = int(args.get('days', 30))
    except (TypeError, ValueError):
        days = 30
    today = date.today()
    if days > 0:
        return (today - timedelta(days=days), today)
    with DB_POOL.checkout() as database:
        rng = database.get_message_time_range(username)
    if not rng:
        return (today, today)
    return (datetime.fromtimestamp(rng[0]).date(), datetime.fromtimestamp(rng[1]).date())


def _contact_folder(username):
    """工作目录用的联系人文件夹名：{备注/昵称}({微信号})，已过滤非法字符"""
    with DB_POOL.checkout() as database:
        contact = database.get_contact_by_username(username)
    name = (contact.remark or contact.nickname or username) if contact else username
    safe = ''.join(c for c in name if c not in '\\/:*?"<>|') or username
    return f'{safe}({username})', safe


def _messages_rows(username, time_range):
    with DB_POOL.checkout() as database:
        messages = database.get_messages(username, time_range)
    rows = []
    for msg in messages:
        try:
            content = msg.to_text()
        except Exception:
            content = f'[{MessageType.name(msg.type)}]'
        rows.append({
            'time': msg.str_time,
            'sender': msg.display_name or msg.sender_id,
            'direction': '发送' if msg.is_sender else '接收',
            'type': MessageType.name(msg.type),
            'content': str(content).replace('\n', ' '),
        })
    return rows


def _prune_export_jobs(keep=20):
    """只保留最近 keep 个任务记录（zip 文件不删），正在运行的任务绝不剔除。"""
    if len(EXPORT_JOBS) <= keep:
        return
    # 从最旧的开始挑可剔除项；running/queued 的任务被前端轮询依赖，必须保留
    for jid in list(EXPORT_JOBS):
        if len(EXPORT_JOBS) <= keep:
            break
        job = EXPORT_JOBS[jid]
        if job.get('status') in ('running', 'queued'):
            continue
        EXPORT_JOBS.pop(jid, None)


# 这些扩展名本身已压缩，zip 打包用 STORED 直拷（大聊天记录打包提速一个量级）
_ZIP_STORED_EXT = {'.mp4', '.mov', '.avi', '.mkv', '.jpg', '.jpeg', '.png', '.gif',
                   '.webp', '.bmp', '.mp3', '.m4a', '.aac', '.wav', '.zip', '.7z',
                   '.rar', '.gz', '.pdf', '.docx', '.xlsx', '.pptx', '.epub'}

_STALE_AFTER = 15 * 60  # 心跳超过 15 分钟未刷新视为任务死亡（线程被外部终止时不会留下 traceback）


def _clean_stale_html(work, name):
    """新导出启动前，清理上次运行遗留的 HTML/数据文件。
    导出器不覆盖同名文件而是递增编号（普总(1).html、普总(2).html…），失败重导会在
    工作目录里攒下多个 304KB 的空骨架，并被打进成品 zip。按联系人命名模式精确匹配。"""
    import re
    html_root = os.path.join(work, '聊天记录')
    if not os.path.isdir(html_root):
        return
    pat = re.compile(rf'^{re.escape(name)}(?:\(\d+\))?\.html(?:\.json)?$')
    n = 0
    for d in os.listdir(html_root):
        dd = os.path.join(html_root, d)
        if not os.path.isdir(dd):
            continue
        for fn in os.listdir(dd):
            if pat.match(fn):
                try:
                    os.remove(os.path.join(dd, fn))
                    n += 1
                except BaseException:  # 删除被拦截/文件被占用：跳过，不影响本次导出
                    break
    if n:
        print(f'[i] 已清理历史遗留 HTML {n} 个: {work}', flush=True)


def _clean_work_dir(job, work, zpath, out_dir):
    """导出成功后按设置清理中间工作目录（zip 成品保留，失败/未开开关则保留以复用媒体）。
    安全闸：zip 必须存在且非空；输出目录不得位于工作目录内；只删本次任务的 work。"""
    try:
        if not (os.path.isfile(zpath) and os.path.getsize(zpath) > 0):
            job['clean_note'] = 'zip 校验未通过，保留中间文件'
            return
        try:
            if os.path.commonpath([os.path.abspath(out_dir), os.path.abspath(work)]) \
                    == os.path.abspath(work):
                job['clean_note'] = '输出目录位于工作目录内，跳过清理'
                return
        except ValueError:  # 不同盘符无法求公共路径，视为安全
            pass
        size = sum(os.path.getsize(os.path.join(r, f))
                   for r, _, fs in os.walk(work) for f in fs)
        shutil.rmtree(work, ignore_errors=True)
        if os.path.isdir(work):
            job['clean_note'] = '中间文件清理未完成（可能被占用）'
            logger.warning('导出工作目录清理未完成: %s', work)
        else:
            gb = size / 1024 ** 3
            job['clean_note'] = f'已清理中间文件 {gb:.1f} GB' if gb >= 0.1 \
                else f'已清理中间文件 {size / 1024 ** 2:.0f} MB'
            logger.info('导出成功，已清理工作目录（%.2f GB）: %s', gb, work)
    except BaseException as e:  # SystemExit 等外部拦截也不能让清理破坏任务状态
        job['clean_note'] = f'清理失败: {type(e).__name__}'
        logger.error('清理导出工作目录失败: %s\n%s', work, traceback.format_exc())


def _run_html_export(job_id, username, contact, time_range, start_d, end_d, out_dir, legacy_work):
    """后台线程：完整 HTML 导出（含媒体）并打包 zip。用独立数据库实例，不占请求池。
    工作目录：导出UI/{联系人(微信号)}/{起始-结束}/（覆盖复用）；
    zip 落盘到 out_dir（默认 {联系人(微信号)}/output/），命名 {联系人}_{起始-结束}.zip"""
    job = EXPORT_JOBS[job_id]
    job['beat'] = time.time()  # 心跳：进度回调/打包阶段定期刷新，供僵尸任务检测
    database = None
    try:
        name = contact.remark or contact.nickname or username
        safe_name = ''.join(c for c in name if c not in '\\/:*?"<>|') or username
        folder = f'{safe_name}({username})'
        tag = f'{start_d:%Y%m%d}-{end_d:%Y%m%d}'
        work = os.path.join(_export_root(), folder, tag)  # 固定目录，覆盖复用
        if not os.path.isdir(work) and legacy_work and os.path.isdir(legacy_work):
            # 旧版扁平目录（{联系人}_{范围}）整体改名到新分层位置，9GB 级媒体免重拷
            os.makedirs(os.path.dirname(work), exist_ok=True)
            try:
                os.rename(legacy_work, work)
            except OSError:
                pass
        database = bootstrap.open_database(DB_DIR)
        _clean_stale_html(work, name)  # 清掉上次失败/成功留下的旧编号骨架，成品不再混入垃圾
        # 挂进度回调（0~1 -> 1~99 整数百分比），供悬浮框实时展示
        job['contact'] = name
        job['progress'] = 1
        exporter = HtmlExporter(database, contact, output_dir=work,
                                type_=FileType.HTML, time_range=time_range,
                                progress_callback=lambda p: job.update(
                                    progress=min(99, max(1, round(p * 100))),
                                    beat=time.time()))
        exporter.emoji_cache_dir = os.path.join(CACHE_DIR, 'emoji')  # 复用已预下载的表情
        exporter.start()
        job.update(progress=99, beat=time.time())  # 导出完成，进入打包阶段
        html_root = os.path.join(work, '聊天记录')
        html_dirs = [os.path.join(html_root, d) for d in os.listdir(html_root)] \
            if os.path.isdir(html_root) else []
        if not html_dirs:
            raise RuntimeError('HTML 导出未产生结果')
        src_dir = html_dirs[0]
        # zip 按「联系人_起始-结束.zip」命名，输出到所选路径（默认 联系人文件夹/output/）
        os.makedirs(out_dir, exist_ok=True)
        zname = f'{safe_name}_{tag}.zip'
        zpath = os.path.join(out_dir, zname)
        if os.path.exists(zpath):
            try:
                os.remove(zpath)
            except BaseException:  # 旧包删不掉就换名写，保证本次导出不中断
                zpath = os.path.join(out_dir, f'{safe_name}_{tag}_{int(time.time())}.zip')
        # 视频/图片等已是压缩格式，DEFLATED 毫无收益还拖慢大聊天记录的打包（9GB 需十几分钟）；
        # 仅存储（STORED）IO 直拷，其余文本类照常压缩；打包期间保持心跳
        file_no = 0
        with zipfile.ZipFile(zpath, 'w', zipfile.ZIP_DEFLATED) as zf:
            for root, _, files in os.walk(src_dir):
                for fn in files:
                    fp = os.path.join(root, fn)
                    ext = os.path.splitext(fn)[1].lower()
                    zf.write(fp, os.path.relpath(fp, src_dir),
                             compress_type=zipfile.ZIP_STORED
                             if ext in _ZIP_STORED_EXT else zipfile.ZIP_DEFLATED)
                    file_no += 1
                    if file_no % 500 == 0:
                        job['beat'] = time.time()
        job.update(status='done', zip=zpath, filename=zname, out=out_dir)
        if SYNC.get('auto_clean'):
            _clean_work_dir(job, work, zpath, out_dir)
    except BaseException as e:  # SystemExit 等外部拦截也要落到任务状态，不能无声消失
        job.update(status='error', error=f'{type(e).__name__}: {e}')
        logger.error('导出任务异常 [%s]: %s', type(e).__name__, e, exc_info=not isinstance(e, SystemExit))
    finally:
        if database is not None:
            try:
                database.close()
            except Exception:
                pass


@app.route('/api/export/start')
def api_export_start():
    """启动 HTML 后台导出，返回任务 id（前端轮询 progress）。
    时间范围：start/end（YYYY-MM-DD）自定义，或 days 预设；
    out：zip 输出目录，缺省为 导出根目录/{联系人(微信号)}/output/"""
    username = request.args.get('u', '')
    time_range = _time_range(request.args)
    start_d, end_d = _range_dates(request.args, username)
    with DB_POOL.checkout() as database:
        contact = database.get_contact_by_username(username)
        if contact is None:
            abort(404, '联系人不存在')
    folder, safe_name = _contact_folder(username)
    # zip 输出目录：前端可选，缺省为 联系人文件夹/output/
    out_dir = str(request.args.get('out', '') or '').strip().strip('"')
    if out_dir:
        out_dir = os.path.abspath(os.path.expanduser(out_dir))
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError:
            abort(400, '导出路径不可用')
    else:
        out_dir = os.path.join(_export_root(), folder, 'output')
    # 旧版扁平工作目录（{联系人}_{范围}）迁移候选：整体改名到新分层结构，媒体免重拷
    legacy = None
    try:
        days = int(request.args.get('days', 30))
    except (TypeError, ValueError):
        days = 30
    if not (request.args.get('start') and request.args.get('end')):
        old_tag = '全部' if days <= 0 else f'{days}天'
        for root in {EXPORT_DIR, _export_root()}:
            cand = os.path.join(root, f'{safe_name}_{old_tag}')
            if os.path.isdir(cand):
                legacy = cand
                break
    import secrets
    job_id = f'{int(time.time() * 1000)}_{username[-8:]}_{secrets.token_hex(3)}'  # 随机后缀防快速重复点击碰撞
    job = {'status': 'running', 'error': None, 'name': username, 'filename': '', 'zip': '',
           'progress': 0, 'beat': time.time(),
           'contact': getattr(contact, 'remark', '') or getattr(contact, 'nickname', '') or username}
    with _EXPORT_LOCK:
        EXPORT_JOBS[job_id] = job
        _prune_export_jobs()
    threading.Thread(target=_run_html_export,
                     args=(job_id, username, contact, time_range, start_d, end_d, out_dir, legacy),
                     daemon=True).start()
    return jsonify({'id': job_id})


@app.route('/api/export/progress')
def api_export_progress():
    """带 id：查单个任务；不带 id：返回全部任务（悬浮框聚合轮询，一次请求看所有导出）"""
    job_id = request.args.get('id', '')
    if job_id:
        job = EXPORT_JOBS.get(job_id)
        if job is None:
            abort(404, '任务不存在')
        return jsonify({k: job.get(k) for k in ('status', 'error', 'name', 'filename')})
    jobs = []
    for jid, j in EXPORT_JOBS.items():
        if j.get('status') == 'running' and time.time() - j.get('beat', 0) > _STALE_AFTER:
            # 心跳停更 15 分钟：导出线程已无声死亡（如被杀毒软件/系统中断），如实标记失败
            j.update(status='error', error='导出线程已停止响应（可能被外部程序终止），请重新导出；'
                                           '已导出的媒体文件会自动复用，重导速度较快')
        jobs.append({'id': jid, **{k: j.get(k)
                                   for k in ('status', 'error', 'contact', 'filename', 'progress',
                                             'zip', 'clean_note')}})
    return jsonify(jobs)


_PICK_DIR_LOCK = threading.Lock()


@app.route('/api/export/pickdir')
def api_export_pickdir():
    """弹出本机原生「选择文件夹」对话框（WebUI 服务与浏览器同一台机器，对话框直接呈现给用户）。
    返回 {dir: 选中路径或 ''}；同一时刻只允许一个对话框。"""
    if not _PICK_DIR_LOCK.acquire(blocking=False):
        return jsonify({'dir': '', 'error': '已有一个选择窗口未关闭'})
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)   # 避免被浏览器窗口挡住
        try:
            path = filedialog.askdirectory(initialdir=_export_root(), title='选择导出位置')
        finally:
            root.destroy()
        return jsonify({'dir': path or ''})
    except Exception as e:
        return jsonify({'dir': '', 'error': f'无法打开文件夹选择器: {e}'}), 500
    finally:
        _PICK_DIR_LOCK.release()


@app.route('/api/export/download')
def api_export_download():
    job = EXPORT_JOBS.get(request.args.get('id', ''))
    if job is None or job.get('status') != 'done' or not os.path.isfile(job.get('zip', '')):
        abort(404, '文件不存在或任务未完成')
    return send_file(job['zip'], as_attachment=True, download_name=job['filename'],
                     mimetype='application/zip')


@app.route('/api/export')
def api_export():
    """CSV / TXT / JSON 同步导出（HTML 请走 /api/export/start 后台任务）。
    时间范围：start/end（YYYY-MM-DD）自定义，或 days 预设"""
    username = request.args.get('u', '')
    fmt = (request.args.get('fmt') or 'csv').lower()
    time_range = _time_range(request.args)

    with DB_POOL.checkout() as database:
        names = _contact_names(database)
    name = _name_of(names, username)
    safe_name = ''.join(c for c in name if c not in '\\/:*?"<>|') or username

    if fmt == 'members':
        # 群成员列表导出（仅群聊）
        if not username.endswith('@chatroom'):
            abort(400, '群成员导出仅支持群聊会话')
        with DB_POOL.checkout() as database:
            members = database.get_chatroom_members(username)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(['wxid', '群昵称', '昵称'])
        for wxid, p in sorted(members.items(), key=lambda kv: kv[0]):
            writer.writerow([wxid, p.remark, p.nickname])
        data = io.BytesIO(buf.getvalue().encode('utf-8-sig'))
        return send_file(data, as_attachment=True, download_name=f'{safe_name}_群成员_{stamp}.csv',
                         mimetype='text/csv')

    if fmt in ('csv', 'txt', 'json'):
        rows = _messages_rows(username, time_range)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        if fmt == 'csv':
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(['时间', '发送者', '方向', '类型', '内容'])
            writer.writerows((r['time'], r['sender'], r['direction'], r['type'], r['content'])
                             for r in rows)
            data = io.BytesIO(buf.getvalue().encode('utf-8-sig'))
            return send_file(data, as_attachment=True, download_name=f'{safe_name}_{stamp}.csv',
                             mimetype='text/csv')
        if fmt == 'txt':
            lines = [f"[{r['time']}] {r['sender']}({r['direction']}) [{r['type']}]: {r['content']}"
                     for r in rows]
            data = io.BytesIO('\n'.join(lines).encode('utf-8'))
            return send_file(data, as_attachment=True, download_name=f'{safe_name}_{stamp}.txt',
                             mimetype='text/plain')
        if fmt == 'json':
            data = io.BytesIO(json.dumps(rows, ensure_ascii=False, indent=1).encode('utf-8'))
            return send_file(data, as_attachment=True, download_name=f'{safe_name}_{stamp}.json',
                             mimetype='application/json')

    abort(400, f'不支持的导出格式: {fmt}（HTML 请使用 /api/export/start）')


if __name__ == '__main__':
    from multiprocessing import freeze_support
    freeze_support()
    import webbrowser

    # ── 线程级防护：导出线程曾被外部无声终止且不留 traceback，这里布下"黑匣子" ──
    import faulthandler
    from wxManager.log import logger as _guard_logger

    def _thread_excepthook(args):
        # 任何线程未捕获的异常都写进日志文件（默认只打 stderr，后台运行时会丢）
        _guard_logger.error('线程异常退出 [%s]: %s: %s',
                            getattr(args.thread, 'name', '?'),
                            args.exc_type.__name__, args.exc_value,
                            exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    threading.excepthook = _thread_excepthook

    def _fh_log_path():
        # 落在与项目日志同目录（AppData/Local/MemoTrace/logs），找不到就退回项目根
        try:
            from wxManager.log import logger as _lg
            for h in _lg.handlers:
                if hasattr(h, 'baseFilename'):
                    return os.path.join(os.path.dirname(h.baseFilename), 'faulthandler.log')
        except Exception:
            pass
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'faulthandler.log')

    try:
        _fh_file = open(_fh_log_path(), 'a', encoding='utf-8', buffering=1)
        faulthandler.dump_traceback_later(300, repeat=True, file=_fh_file)  # 每 5 分钟全线程栈快照
    except Exception:
        pass

    def _warm_ffmpeg():
        """服务启动即预热一次 ffmpeg 子进程：两次导出线程无声死亡都发生在
        导出线程内首次 spawn ffmpeg 的时刻，把第一次放在启动时的无害环境里。"""
        try:
            from exporter.video_codec import find_ffmpeg
            import subprocess as _sp
            ff = find_ffmpeg()
            if ff:
                _sp.run([ff, '-version'], capture_output=True, timeout=30)
                _guard_logger.info('ffmpeg 预热完成: %s', ff)
        except Exception as e:
            _guard_logger.warning('ffmpeg 预热失败: %s', e)

    threading.Thread(target=_warm_ffmpeg, daemon=True).start()

    init_database()
    threading.Thread(target=_auto_sync_loop, daemon=True).start()
    port = int(os.environ.get('MEMOTRACE_WEBUI_PORT', 5000))
    url = f'http://127.0.0.1:{port}'
    print(f'[i] 留痕 WebUI 启动: {url}')
    threading.Timer(1.5, webbrowser.open, args=[url]).start()
    app.run(host='127.0.0.1', port=port, threaded=True, use_reloader=False)
