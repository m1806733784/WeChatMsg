#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
@Time        : 2024/12/12 18:10 
@Author      : SiYuan 
@Email       : 863909694@qq.com 
@File        : MemoTrace-emoji_parser.py 
@Description : 
"""
import base64
import binascii
import re
import traceback

import xmltodict
from xml.parsers.expat import ExpatError
from google.protobuf.json_format import MessageToDict
from google.protobuf.message import DecodeError

from wxManager.log import logger
from wxManager.parser.util.protocbuf import emoji_desc_pb2


def parser_emoji(xml_content):
    result = {
        'md5': 0,
        'url': '',
        'width': 0,
        'height': 0,
        'desc': ''
    }

    def extract_msg(text):
        # 正则已匹配完整 <msg>...</msg>，直接返回，不要再包一层造成嵌套
        match = re.search(r'(<msg>.*?</msg>)', text)
        return match.group(0) if match else ''

    # 只转义裸 &，避免把已有的 &amp; 变成 &amp;amp;（二次转义破坏合法 XML）
    xml_content = re.sub(r'&(?!(?:amp|lt|gt|quot|#)\b)', '&amp;', xml_content.strip())
    xml_dict = {}
    try:
        xml_dict = xmltodict.parse(xml_content)
    except (ExpatError, ValueError, TypeError, KeyError, AttributeError):
        try:
            xml_content = extract_msg(xml_content)
            xml_dict = xmltodict.parse(xml_content)
        except (ExpatError, ValueError, TypeError, KeyError, AttributeError):
            pass
    try:
        emoji_dic = xml_dict.get('msg', {}).get('emoji', {})
        if not emoji_dic:
            # 微信 4.x：表情包以 appmsg(type=8) 形式存储，md5 在 appattach/emoticonmd5 里，
            # url 需调用方通过 emotion 库按 md5 兜底获取
            appmsg = xml_dict.get('msg', {}).get('appmsg', {}) or {}
            if str(appmsg.get('type', '')) == '8':
                appattach = appmsg.get('appattach', {}) or {}
                result = {
                    'md5': appattach.get('emoticonmd5', ''),
                    'url': '',
                    'width': 0,
                    'height': 0,
                    'desc': appmsg.get('title', '') or '',
                }
                return result
        if '@androidmd5' in emoji_dic:
            md5 = emoji_dic.get('@androidmd5', '')
        else:
            md5 = emoji_dic.get('@md5', '')
        # logger.error(xml_dict)
        desc_bs64 = emoji_dic.get('@desc', '')
        desc = ''
        if desc_bs64:
            # 逆天微信，竟然把protobuf数据用base64编码后放入xml里
            desc_bytes_proto = base64.b64decode(desc_bs64)
            message = emoji_desc_pb2.EmojiDescData()
            # 解析二进制数据
            message.ParseFromString(desc_bytes_proto)
            dict_output = MessageToDict(message)
            for item in dict_output.get('descItem', []):
                desc = item.get('desc', '')
                if desc:
                    break
        result = {
            'md5': md5,
            'url': emoji_dic.get('@cdnurl', ''),
            'width': emoji_dic.get('@width', 0),
            'height': emoji_dic.get('@height', 0),
            'desc': desc,
        }
    except (ExpatError, DecodeError, binascii.Error, ValueError, TypeError,
            KeyError, IndexError, AttributeError):
        logger.error(traceback.format_exc())
        logger.error(xml_content)
    return result


if __name__ == '__main__':
    pass
