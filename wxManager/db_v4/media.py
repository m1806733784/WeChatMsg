#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
@Time        : 2024/12/12 17:06 
@Author      : SiYuan 
@Email       : 863909694@qq.com 
@File        : MemoTrace-media.py 
@Description : 
"""
import os
import shutil
import sqlite3
import subprocess
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor

import pysilk

from wxManager.merge import increase_update_data, increase_data
from wxManager.model import DataBaseBase
from wxManager.log import logger


def get_ffmpeg_path():
    # 获取打包后的资源目录
    resource_dir = getattr(sys, '_MEIPASS', os.path.abspath(os.path.dirname(__file__)))

    # 构建 FFmpeg 可执行文件的路径
    ffmpeg_path = os.path.join(resource_dir, 'app', 'resources', 'data', 'ffmpeg.exe')
    if not os.path.exists(ffmpeg_path):
        # 打包路径不存在时回落到 PATH 中的 ffmpeg
        ffmpeg_path = shutil.which('ffmpeg') or ffmpeg_path
    return ffmpeg_path


class MediaDB(DataBaseBase):
    def get_media_buffer(self, server_id) -> bytes:
        sql = '''
        select voice_data
        from VoiceInfo
        where svr_id = ?
        '''
        if not self.DB:
            return b''
        # 并行查各分片（语音路由逐条调用，串行扇出是瓶颈）
        def _query(db):
            cursor = db.cursor()
            try:
                cursor.execute(sql, [server_id])
                row = cursor.fetchone()
                return row[0] if row else b''
            finally:
                cursor.close()

        with ThreadPoolExecutor(max_workers=len(self.DB)) as executor:
            for buf in executor.map(_query, self.DB):
                if buf:
                    return buf
        return b''

    def get_audio_path(self, server_id, output_dir, filename=''):
        if filename:
            return f'{output_dir}/{filename}.mp3'
        else:
            return f'{output_dir}/{server_id}.mp3'

    def get_audio(self, server_id, output_dir, filename=''):
        if not filename:
            filename = server_id
        silk_path = f"{output_dir}/{filename}.silk"
        pcm_path = f"{output_dir}/{filename}.pcm"
        mp3_path = f"{output_dir}/{filename}.mp3"
        if os.path.exists(mp3_path):
            return mp3_path
        buf = self.get_media_buffer(server_id)
        if not buf:
            return ''
        with open(silk_path, "wb") as f:
            f.write(buf)
        # open(silk_path, "wb").write()
        try:
            # silk -> pcm（原代码调用了未导入的 decode()，必 NameError）
            pcm_buf = pysilk.decode(buf, to_wav=False, sample_rate=44100)
            with open(pcm_path, 'wb') as f:
                f.write(pcm_buf)
            # 调用系统上的 ffmpeg 可执行文件
            ffmpeg_path = get_ffmpeg_path()
            if ffmpeg_path and os.path.exists(ffmpeg_path):
                # 列表参数直传，不经 shell，路径含特殊字符也安全
                cmd = [ffmpeg_path, '-loglevel', 'quiet', '-y', '-f', 's16le',
                       '-i', pcm_path, '-ar', '44100', '-ac', '1', mp3_path]
                subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
            if os.path.exists(silk_path):
                os.remove(silk_path)
            if os.path.exists(pcm_path):
                os.remove(pcm_path)
        except Exception as e:
            print(f"Error: {e}")
            logger.error(f'语音错误\n{traceback.format_exc()}')
        # 仅在转换成功时返回路径，失败返回 ''（原 finally:return 会吞异常并返回不存在的文件）
        return mp3_path if os.path.exists(mp3_path) else ''

    def merge(self, db_path):
        # todo 判断数据库对应情况
        if not (os.path.exists(db_path) or os.path.isfile(db_path)):
            print(f'{db_path} 不存在')
            return
        if not self.DB:
            shutil.copy(db_path,os.path.join(self.db_dir,self.db_file_name))
        else:
            for db in self.DB:
                cursor = db.cursor()
                try:
                    # 获取列名
                    increase_data(db_path, cursor, db, 'VoiceInfo', 'svr_id')
                    increase_data(db_path, cursor, db, 'Name2Id', 'user_name')
                    increase_update_data(db_path, cursor, db, 'Timestamp', 'timestamp')
                except sqlite3.Error:
                    print(f"数据库操作错误: {traceback.format_exc()}")
                    db.rollback()


if __name__ == '__main__':
    pass
