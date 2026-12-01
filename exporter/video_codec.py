"""
浏览器可播放性处理：微信 4.0 的视频普遍为 H.265/HEVC 编码，
浏览器 <video> 无法直接播放（下载后本地播放器可正常播放）。
提供探测 + ffmpeg 转码 H.264 的能力，供 WebUI 媒体接口与 HTML 导出共用。
"""
import os
import shutil
import subprocess
import tempfile
import threading

# 浏览器普遍不支持的编码（HEVC 及 Dolby Vision 封装）
_HEVC_CODECS = {'hvc1', 'hev1', 'dvh1', 'dvhe'}

_ffmpeg_path = None
_ffmpeg_checked = False
_ffmpeg_lock = threading.Lock()


def find_ffmpeg():
    """定位 ffmpeg，找不到返回 None（结果缓存）"""
    global _ffmpeg_path, _ffmpeg_checked
    with _ffmpeg_lock:
        if not _ffmpeg_checked:
            _ffmpeg_path = shutil.which('ffmpeg')
            _ffmpeg_checked = True
        return _ffmpeg_path


def probe_video_codec(path):
    """
    解析 mp4 的 moov/stsd，返回视频轨 sample entry fourcc 集合（如 {'hvc1'}）。
    解析失败返回空集合（视为不需要处理）。
    """
    try:
        with open(path, 'rb') as f:
            head = f.read(4 * 1024 * 1024)
            # 非 faststart 的 mp4 把 moov 放在文件尾部，只读头部会漏检 HEVC
            f.seek(0, os.SEEK_END)
            total = f.tell()
            if total > len(head):
                tail_len = min(4 * 1024 * 1024, total - len(head))
                f.seek(total - tail_len)
                tail = f.read(tail_len)
                codes = _walk_boxes(head)
                # 尾部段可能以巨大 mdat 开头，线性 walk 会一次跳到段末；
                # 直接定位 moov box 的魔数，从 box 起点（type 前 4 字节是 size）解析
                pos = tail.find(b'moov')
                if pos >= 4:
                    codes |= _walk_boxes(tail[pos - 4:])
                return codes
            data = head
    except OSError:
        return set()

    return _walk_boxes(data)


def _walk_boxes(data):
    def walk(off, end):
        found = set()
        while off + 8 <= end:
            size = int.from_bytes(data[off:off + 4], 'big')
            typ = data[off + 4:off + 8]
            hdr = 8
            if size == 1:  # 64 位 largesize
                if off + 16 > end:
                    break
                size = int.from_bytes(data[off + 8:off + 16], 'big')
                hdr = 16
            elif size == 0:  # 到文件末尾
                size = end - off
            if size < hdr:
                break
            if typ in (b'moov', b'trak', b'mdia', b'minf', b'stbl'):
                found |= walk(off + hdr, min(off + size, end))
            elif typ == b'stsd':
                # stsd: version/flags(4) + entry_count(4) + sample entries
                e = off + hdr + 8
                while e + 8 <= min(off + size, end):
                    es = int.from_bytes(data[e:e + 4], 'big')
                    et = data[e + 4:e + 8]
                    if es >= 8:
                        found.add(et.decode('latin1', errors='ignore'))
                    e += max(es, 8)
            off += size
        return found

    return walk(0, len(data))


def needs_transcode(path):
    """是否为浏览器无法播放、需要转码的视频"""
    return bool(probe_video_codec(path) & _HEVC_CODECS)


def transcode_to_h264(src, dst):
    """
    ffmpeg 转码为 H.264/AAC（+faststart 便于流式播放与拖动进度条）。
    成功返回 True，dst 为完整可播放文件；失败返回 False。
    """
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return False
    tmp = dst + f'.tmp{os.getpid()}_{threading.get_ident()}.mp4'
    cmd = [
        ffmpeg, '-y', '-nostdin', '-loglevel', 'error',
        '-i', src,
        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23',
        '-pix_fmt', 'yuv420p',
        '-c:a', 'aac', '-b:a', '128k',
        '-movflags', '+faststart',
        tmp,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=600)
        if r.returncode == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
            os.replace(tmp, dst)  # dst 不存在时为纯重命名；覆盖场景见下方兜底
            return True
    except BaseException:  # SystemExit 等外部拦截也兜住，不让导出线程死亡
        pass
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except BaseException:
                pass
    return False


def ensure_browser_playable(src, cache_dir=None, key=None):
    """
    返回浏览器可直接播放的文件路径：
    - 非 HEVC 或无 ffmpeg：原样返回 src
    - cache_dir 提供时：转码结果缓存为 cache_dir/key.mp4（已存在直接复用）
    - 未提供 cache_dir：转码后就地替换 src（用于导出副本）
    转码失败时返回 src（保持原行为）。
    """
    if not src or not os.path.isfile(src) or not needs_transcode(src):
        return src
    if not find_ffmpeg():
        return src
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
        dst = os.path.join(cache_dir, f'{key}.mp4')
        if os.path.isfile(dst) and os.path.getsize(dst) > 0:
            return dst
    else:
        dst = src
    # 清理历史中断残留的临时文件（进程曾被外部终止时 finally 不会执行）。
    # 注意：删除操作可能被外部安全垫片拦截并抛 SystemExit（非 Exception 子类），
    # 必须捕获 BaseException——清理失败无碍，残留文件不影响正确性。
    import glob
    for stale in glob.glob(dst + '.tmp*'):
        try:
            os.remove(stale)
        except BaseException:
            break  # 删除被拦截/失败：放弃清理，直接转码（tmp 与 dst 同名前缀不冲突）
    if transcode_to_h264(src, dst):
        return dst
    return src
