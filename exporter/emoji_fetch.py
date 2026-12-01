"""表情包下载/解密共享逻辑（WebUI 媒体接口与导出器共用）。

实测微信 stodownload CDN 返回的多为明文图片（即使 emotion 表存有 aes_key），
故先验明文魔数直用；仅当密文时才尝试 AES-CBC 解密（多候选 IV，按图片魔数
校验命中）。微信表情加密方案未公开，靠魔数自适配。
"""
import glob
import os
from html import unescape

_EMAGIC = (b'\x89PNG', b'GIF8', b'\xff\xd8\xff', b'RIFF', b'BM')


def looks_like_image(data: bytes) -> bool:
    return bool(data) and any(data.startswith(m) for m in _EMAGIC)


def image_ext(data: bytes) -> str:
    """按魔数定扩展名，落盘/send_file 才能给出正确 mimetype。"""
    if data.startswith(b'GIF8'):
        return 'gif'
    if data.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'webp'
    return 'png'


def fetch_emoji(url: str, aes_key: str = '') -> bytes:
    """下载表情：URL 自动还原 &amp; 转义；有密钥且密文时尝试 AES-CBC 解密。"""
    import requests as rq
    url = unescape(url or '')
    try:
        r = rq.get(url, timeout=10, headers={'User-Agent': 'Mozilla/5.0'})
        if r.status_code != 200 or not r.content:
            return b''
    except Exception:
        return b''
    data = r.content
    if looks_like_image(data):            # 明文图片，直接用
        return data
    ks = (aes_key or '').strip()
    try:
        key = bytes.fromhex(ks[:32]) if len(ks) >= 32 else None
    except ValueError:
        key = None
    if key is None:
        return b''
    from Crypto.Cipher import AES   # 延迟导入：明文图片无需 Crypto 依赖
    for iv in (key[:16], b'\x00' * 16):
        try:
            cipher = AES.new(key, AES.MODE_CBC, iv)
            pt = cipher.decrypt(data[:len(data) // 16 * 16])
        except Exception:
            continue
        if not looks_like_image(pt):
            continue
        if pt and 1 <= pt[-1] <= 16:      # 去 PKCS7 填充
            pad = pt[-1]
            if pt[-pad:] == bytes([pad]) * pad:
                pt = pt[:-pad]
        return pt
    return b''


def find_cached(cache_dir: str, name: str) -> str:
    """返回 cache_dir 下 name.{gif,png,jpg,webp} 的已有文件路径，无则 ''。"""
    for ext in ('gif', 'png', 'jpg', 'webp'):
        fp = os.path.join(cache_dir, f'{name}.{ext}')
        if os.path.isfile(fp):
            return fp
    return ''


def save_emoji(data: bytes, cache_dir: str, name: str) -> str:
    """原子落盘表情到 cache_dir/name.<ext>，返回最终路径。"""
    ext = image_ext(data)
    os.makedirs(cache_dir, exist_ok=True)
    final = os.path.join(cache_dir, f'{name}.{ext}')
    tmp = final + '.tmp'
    try:
        with open(tmp, 'wb') as f:
            f.write(data)
        os.replace(tmp, final)            # 原子落盘，避免并发读到半截文件
    except OSError:
        return ''
    return final
