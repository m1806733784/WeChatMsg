import copy
import html
import json
import math
import os
import shutil
import time
from concurrent import futures as futures_mod
from concurrent.futures import ThreadPoolExecutor
from wxManager.decrypt.decrypt_dat import batch_decode_image_multiprocessing
from wxManager.log import logger
from wxManager.model import MessageType, Me
from exporter.exporter import ExporterBase, copy_files, decode_audios, get_new_filename, download_emojis
from exporter.emoji_fetch import find_cached
from exporter.video_codec import ensure_browser_playable, needs_transcode

icon_files = {
    'DOCX': ['doc', 'docx'],
    'XLS': ['xls', 'xlsx'],
    'CSV': ['csv'],
    'TXT': ['txt'],
    'ZIP': ['zip', '7z', 'rar'],
    'PPT': ['ppt', 'pptx'],
    'PDF': ['pdf'],
}


class HtmlExporter(ExporterBase):

    def export(self):
        print(f"【开始导出 HTML {self.contact.remark}】")
        f_name = '.html'
        safe_remark = ''.join(c for c in (self.contact.remark or '') if c not in '\\/:*?"<>|') or 'contact'
        filename = os.path.join(self.origin_path, f'{safe_remark}{f_name}')
        filename = get_new_filename(filename)
        # 获取当前脚本的目录
        current_dir = os.path.dirname(os.path.abspath(__file__))
        # 构建要读取的文件路径
        file_path = os.path.join(current_dir, 'resources', 'template.html')
        shutil.copytree(os.path.join(current_dir, 'resources', 'emoji'), os.path.join(self.origin_path, 'emoji'),dirs_exist_ok=True)
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()
            html_head, html_end = content.split('/*注意看这是分割线*/')
        f = open(filename, 'w', encoding='utf-8')
        # remark 含 <、> 等字符时会破坏 HTML 结构，必须转义
        _safe_remark = html.escape(self.contact.remark)
        html_head = html_head.replace("<title>出错了</title>", f"<title>{_safe_remark}</title>")
        html_head = html_head.replace("<p id=\"title\">出错了</p>", f"<p id=\"title\">{_safe_remark}</p>")
        # avatar_urls, avatar_paths = self.get_avatar_urls()
        avatar_urls = []
        avatar_paths = []
        html_head = html_head.replace("{{avatarPaths}}", json.dumps(avatar_paths))
        html_head = html_head.replace("{{avatarUrls}}", json.dumps(avatar_urls)).replace('{{wxid}}',
                                                                                         f'"{self.contact.wxid}"')
        f.write(html_head)
        messages = self.database.get_messages(self.contact.wxid, time_range=self.time_range)

        # QMe().save_avatar(self.origin_path + '/avatar/' + Me().wxid + '.png')
        # self.contact.save_avatar(self.origin_path + '/avatar/' + self.contact.wxid + '.png')
        date_id_map = {}
        timelineData = {}
        PageTimeline = {}
        server_id_Page = {}
        server_id_Idx = {}

        AllIndex = []
        ImageIndex = []
        FileIndex = []
        LinkIndex = []
        MusicIndex = []
        TransferIndex = []
        MiniProgramIndex = []
        VideoNumberIndex = []
        dateDataMap = {}
        i = 0
        itemsPerPage = 100
        num = 1
        html_json = []
        image_tasks = []
        video_tasks = []
        file_tasks = []
        audio_tasks = []
        emoji_tasks = []    # [(url, 输出目录, md5)]
        emoji_refs = []     # [(html_json 下标, 消息对象)]，下载完成后回写本地路径
        image_dir = os.path.join(self.origin_path, 'image')
        video_dir = os.path.join(self.origin_path, 'video')
        audio_dir = os.path.join(self.origin_path, 'voice')
        file_dir = os.path.join(self.origin_path, 'file')
        total_steps = len(messages)
        select_msg_cnt = 0  # 要导出的消息数量
        msg_index = 0

        def parser_merged(merged_message):
            for msg in merged_message.messages:
                type_ = msg.type
                if type_ == MessageType.Image:
                    msg.set_file_name()
                    image_tasks.append(
                        (
                            os.path.join(Me().wx_dir, msg.path),
                            os.path.join(image_dir, msg.str_time[:7]),
                            msg.file_name
                        )
                    )
                    image_tasks.append(
                        (
                            os.path.join(Me().wx_dir, msg.thumb_path),
                            os.path.join(image_dir, msg.str_time[:7]),
                            msg.file_name + '_t'
                        )
                    )
                    msg.path = f"./image/{msg.str_time[:7]}/{msg.file_name}"
                    msg.thumb_path = f"./image/{msg.str_time[:7]}/{msg.file_name + '_t'}"
                elif type_ == MessageType.File:
                    origin_file_path = os.path.join(Me().wx_dir, msg.path)
                    file_tasks.append(
                        (
                            origin_file_path,
                            os.path.join(file_dir, msg.str_time[:7]),
                            ''
                        )
                    )
                    msg.path = f'./file/{msg.str_time[:7]}/{os.path.basename(origin_file_path)}'
                elif type_ == MessageType.Video:
                    msg.set_file_name()
                    video_tasks.append(
                        (
                            os.path.join(Me().wx_dir, msg.path),
                            os.path.join(video_dir, msg.str_time[:7]),
                            msg.file_name
                        )
                    )
                    ext = os.path.basename(msg.path).split('.')[-1]
                    msg.path = f'./video/{msg.str_time[:7]}/{msg.file_name}.{ext}'
                elif type_ == MessageType.MergedMessages:
                    parser_merged(msg)

        for index, message in enumerate(messages):
            if not self._is_running:
                break
            if index and index % 1000 == 0:
                self.update_progress_callback(index / total_steps)
            type_ = message.type
            if not self.is_selected(message):
                continue
            server_id = message.server_id
            if type_ == MessageType.Image:
                ImageIndex.append(msg_index)
                message.set_file_name()
                image_tasks.append(
                    (
                        os.path.join(Me().wx_dir, message.path),
                        os.path.join(image_dir, message.str_time[:7]),
                        message.file_name
                    )
                )
                image_tasks.append(
                    (
                        os.path.join(Me().wx_dir, message.thumb_path),
                        os.path.join(image_dir, message.str_time[:7]),
                        message.file_name + '_t'
                    )
                )
                message.path = f"./image/{message.str_time[:7]}/{message.file_name}"
                message.thumb_path = f"./image/{message.str_time[:7]}/{message.file_name + '_t'}"
            elif type_ == MessageType.File:
                FileIndex.append(msg_index)
                origin_file_path = os.path.join(Me().wx_dir, message.path)
                file_tasks.append(
                    (
                        origin_file_path,
                        os.path.join(file_dir, message.str_time[:7]),
                        ''
                    )
                )
                if os.path.isfile(origin_file_path):
                    message.path = f'./file/{message.str_time[:7]}/{os.path.basename(origin_file_path)}'
            elif type_ == MessageType.Video:
                ImageIndex.append(msg_index)
                message.set_file_name()
                video_tasks.append(
                    (
                        os.path.join(Me().wx_dir, message.path),
                        os.path.join(video_dir, message.str_time[:7]),
                        message.file_name
                    )
                )
                ext = os.path.basename(message.path).split('.')[-1]
                message.path = f'./video/{message.str_time[:7]}/{message.file_name}.{ext}'
            elif type_ == MessageType.Audio:
                message.set_file_name()
                audio_tasks.append(
                    (
                        self.database.get_media_buffer(message.server_id, self.contact.is_public()),
                        os.path.join(audio_dir, message.str_time[:7]),
                        message.file_name
                    )
                )
                message.path = f'./voice/{message.str_time[:7]}/{message.file_name + ".mp3"}'
            elif type_ == MessageType.Emoji:
                # 表情包：导出时下载到本地，离线也能看；md5 为空则用 server_id 命名。
                # 来源优先级：emotion 库 cdn_url > XML url（均需 unescape）；
                # WebUI 已缓存（media_cache/emoji/e_<md5>.*）的直接复用，不重复下载
                emoji_name = message.md5 or f'emoji_{message.server_id}'
                xml_url = message.url or ''
                aes_key = cdn_url = ''
                if message.md5:
                    try:
                        info = self.database.emotion_db.get_emoji_info(message.md5) or {}
                        aes_key = info.get('aes_key') or ''
                        cdn_url = info.get('cdn_url') or ''
                    except Exception:
                        pass
                reuse = ''
                if message.md5 and getattr(self, 'emoji_cache_dir', ''):
                    reuse = find_cached(self.emoji_cache_dir, f'e_{message.md5}')
                if reuse:
                    try:
                        os.makedirs(os.path.join(self.origin_path, 'emoji'), exist_ok=True)
                        shutil.copyfile(reuse, os.path.join(
                            self.origin_path, 'emoji',
                            f'{emoji_name}.{os.path.splitext(reuse)[1].lstrip(".")}'))
                    except OSError:
                        emoji_tasks.append((cdn_url or xml_url,
                                            os.path.join(self.origin_path, 'emoji'),
                                            emoji_name, aes_key))
                else:
                    emoji_tasks.append((cdn_url or xml_url,
                                        os.path.join(self.origin_path, 'emoji'),
                                        emoji_name, aes_key))
                emoji_refs.append((len(html_json), emoji_name))
            elif type_ == MessageType.LinkMessage or type_ == MessageType.LinkMessage2 or type_ == MessageType.LinkMessage4 or type_ == MessageType.LinkMessage5 or type_ == MessageType.LinkMessage6:
                LinkIndex.append(msg_index)
            elif type_ == MessageType.Music:
                MusicIndex.append(msg_index)
            elif type_ == MessageType.Transfer:
                TransferIndex.append(msg_index)
            elif type_ == MessageType.Applet or type_ == MessageType.Applet2:
                MiniProgramIndex.append(msg_index)
            elif type_ == MessageType.WeChatVideo:
                VideoNumberIndex.append(msg_index)
            elif type_ == MessageType.MergedMessages:
                parser_merged(message)
            msg_index += 1
            is_select = True
            html_json.append(message.to_json())
            if is_select:
                select_msg_cnt += 1
                # 把时间戳转换为格式化时间
                str_time = message.str_time
                # 2024-01-01
                year = str_time[:4]
                month = int(str_time[5:7])
                curpage = math.ceil(select_msg_cnt / itemsPerPage)
                if str_time[:10] not in date_id_map:
                    date_id_map[str_time[:10]] = str(server_id)
                if str_time[:10] not in dateDataMap:
                    dateDataMap[str_time[:10]] = [curpage, str(server_id)]

                if year not in timelineData:
                    timelineData[year] = {}
                if month not in timelineData[year]:
                    timelineData[year][month] = []
                    timelineData[year][month].append(curpage)
                    timelineData[year][month].append(str(server_id))

                if curpage not in PageTimeline:
                    PageTimeline[curpage] = {}
                    PageTimeline[curpage]['year'] = year
                    PageTimeline[curpage]['month'] = month

                server_id_Page[str(server_id)] = curpage
                server_id_Idx[str(server_id)] = select_msg_cnt - 1

        # print(image_tasks)
        # print(file_tasks)
        # print(video_tasks)
        # print(audio_tasks)
        logger.info('解析图片')
        # 使用多进程，导出所有图片
        batch_decode_image_multiprocessing(Me().xor_key, image_tasks)
        print('开始复制文件')
        logger.info(f'开始复制{len(video_tasks + file_tasks)}')
        # 使用多线程，复制文件、视频到导出文件夹
        copy_files(video_tasks + file_tasks)
        # 微信视频多为 H.265/HEVC，浏览器无法播放：转码为 H.264（就地替换导出副本）。
        # 并行执行（IO+ffmpeg 子进程为主）；单个失败只跳过该视频，不中断整体导出。
        if video_tasks:
            logger.info(f'检查视频编码（共 {len(video_tasks)} 个，HEVC 将转码为 H.264）')

            def _transcode_one(v_src, v_dir, v_name):
                if v_name:
                    v_ext = os.path.basename(v_src).split('.')[-1]
                    v_dst = os.path.join(v_dir, f'{v_name}.{v_ext}')
                else:
                    v_dst = os.path.join(v_dir, os.path.basename(v_src))
                if not os.path.isfile(v_dst):
                    return
                try:
                    if needs_transcode(v_dst):  # 只记录真正要 ffmpeg 转码的文件（历史死点在此）
                        logger.info(f'需转码 H.265→H.264: {v_dst}')
                    ensure_browser_playable(v_dst)
                except BaseException as e:
                    # SystemExit（外部删除守卫）不继承 Exception，必须显式兜住：
                    # 单个视频失败只跳过，绝不拖垮整个导出线程
                    logger.warning(f'视频转码失败（已跳过，不影响导出）[{type(e).__name__}]: {v_dst}')

            trans_done = 0
            with ThreadPoolExecutor(max_workers=4) as pool:
                futs = [pool.submit(_transcode_one, *t) for t in video_tasks]
                for fut in futures_mod.as_completed(futs):
                    trans_done += 1
                    fut.result()
                    # 心跳逐条刷新：最坏情况 = 单个视频的转码时长（ffmpeg 有 10 分钟超时，
                    # 小于 WebUI 僵尸检测的 15 分钟阈值，不会再误报）
                    self.update_progress_callback(0.99)
                    if trans_done % 100 == 0:
                        logger.info(f'视频转码进度 {trans_done}/{len(video_tasks)}')
            logger.info(f'视频转码完成 {trans_done}/{len(video_tasks)}')
        print('开始导出语音')
        logger.info('开始导出语音')
        decode_audios(audio_tasks)

        AllIndex = list(range(len(html_json)))

        # 表情包下载完成后，把能下到本地的路径回写进 html_json
        if emoji_tasks:
            logger.info(f'开始下载表情包 {len(emoji_tasks)} 个')
            download_emojis(emoji_tasks)
        emoji_out_dir = os.path.join(self.origin_path, 'emoji')
        for idx, name in emoji_refs:
            for ext in ('gif', 'png', 'jpg', 'webp'):
                if os.path.isfile(os.path.join(emoji_out_dir, f'{name}.{ext}')):
                    html_json[idx]['path'] = f'./emoji/{name}.{ext}'
                    break

        replace_map = {
            "{{timelineData}}": timelineData,
            "{{PageTimeline}}": PageTimeline,
            "{{server_id_Page}}": server_id_Page,
            "{{server_id_Idx}}": server_id_Idx,
            "{{dateDataMap}}": dateDataMap,
            "{{AllIndex}}": AllIndex,
            "{{ImageIndex}}": ImageIndex,
            "{{FileIndex}}": FileIndex,
            "{{LinkIndex}}": LinkIndex,
            "{{MusicIndex}}": MusicIndex,
            "{{TransferIndex}}": TransferIndex,
            "{{MiniProgramIndex}}": MiniProgramIndex,
            "{{VideoNumberIndex}}": VideoNumberIndex
        }

        def dict_to_js(dic: dict):
            for key, value in dic.items():
                if isinstance(value, str):
                    if value.startswith('http'):
                        # URL 不做 HTML 转义，但仍要阻断 </script> 截断
                        dic[key] = value.replace('</', '<\\/')
                    else:
                        dic[key] = html.escape(value)
                elif isinstance(value, dict):
                    dic[key] = dict_to_js(value)
            return dic

        print('开始字符串转义')
        logger.info('开始字符串转义')
        # 字符串转义，防止JS出现语法错误
        html_data = []
        for item in copy.deepcopy(html_json):
            html_data.append(dict_to_js(item))

        # </ 转义为 <\/：消息内容含 </script> 时不会截断 <script> 块（JSON 字符串内合法）
        f.write(json.dumps(html_data, ensure_ascii=False, indent=4).replace('</', '<\\/'))
        for key, value in replace_map.items():
            html_end = html_end.replace(key, json.dumps(value).replace('</', '<\\/'))

        f.write(html_end)
        f.close()

        with open(filename + '.json', 'w', encoding='utf-8') as f:
            json.dump(html_json, f, ensure_ascii=False, indent=4)

        self.update_progress_callback(1)
        print(f"【完成导出 HTML {self.contact.remark}】{len(messages)}")
        self.finish_callback(self.exporter_id)
