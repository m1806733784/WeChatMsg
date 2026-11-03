## 现已支持微信4.0/4.1，[点击查看详细设计文档](https://blog.lc044.love/post/13)

<h1 align="center">我的数据我做主</h1>
<div align="center">
    <a href="https://github.com/LC044/WeChatMsg/stargazers">
        <img src="https://img.shields.io/github/stars/LC044/WeChatMsg.svg" />
    </a>
    <a href="https://memotrace.cn/" target="_blank">
        <img alt="GitHub forks" src="https://img.shields.io/github/forks/LC044/WeChatMsg?color=eb6ea5">
    </a>
    <a href="https://memotrace.cn/" target="_blank">
        <img src="https://img.shields.io/badge/WeChat-留痕-blue.svg">
    </a>
    <a target="_blank" href="https://memotrace.cn/">
        <img alt="Hits" src="https://hits.b3log.org/LC044/memotrace.svg">
    </a>
    <a href="https://memotrace.cn/" target="_blank">
        <img src="https://img.shields.io/github/license/LC044/WeChatMsg" />
    </a>
    <a href="https://github.com/LC044/WeChatMsg/releases" target="_blank">
        <img alt="GitHub release (with filter)" src="https://img.shields.io/github/v/release/LC044/WeChatMsg">
    </a>
    <a href="https://memotrace.cn/" target="_blank">
        <img alt="GitHub all releases" src="https://img.shields.io/github/downloads/LC044/WeChatMsg/total?color=3eb370">
    </a>
</div>

<div align="center">
    <a href="https://memotrace.cn/"><img src="https://memotrace.cn/img/logo%20-%20%E5%89%AF%E6%9C%AC.png" height="240"/></a>
</div>

<blockquote>
<div style="background-color: #eaf7ea; border-radius: 10px; padding: 20px; position: relative;">
  <div style="position: relative;">
    <div style="position: absolute;top: 0;bottom: 0;left: 0;width: 2px;background-color: #000000;"></div>
    <h2>前言</h2>
    <div style="text-indent: 2em;">
        <a align="center" href="https://memotrace.cn/"><img src="./doc/images/logo3.0.png"/></a>
        <p style="text-indent:2em;">我深信有意义的不是微信，而是隐藏在对话框背后的一个个<strong>深刻故事</strong>。未来，每个人都能拥有AI的陪伴，而你的数据能够赋予它有关于你过去的珍贵记忆。我希望每个人都有将自己的生活痕迹👨‍👩‍👦👚🥗🏠️🚴🧋⛹️🛌🛀留存的权利，而不是遗忘💀。</p>
        <p style="text-indent:2em;">AI的发展不仅仅是技术的提升，更是情感💞的延续。每一个对话、每一个互动都是生活中独一无二的片段，是真实而动人的情感交流。因此，我希望AI工作者们能够<strong>善用这些自己的数据</strong>，用于培训独特的、属于个体的人工智能。让<strong>个人AI成为生活中的朋友</strong>，能够理解、记录并分享我们的欢笑、泪水和成长。</p>
        <p style="text-indent:2em;">那天，AI不再是高不可攀的存在，而是融入寻常百姓家的一部分。因为<strong>每个人能拥有自己的AI</strong>，将科技的力量融入生活的方方面面。这是一场关于真情实感的革命，一场让技术变得更加人性化的探索，让我们共同见证未来的美好。</p>
        <p align="center"><strong>所以《留痕》</strong></p>
    </div>
  </div>
</div>
</blockquote>

## 全面适配微信4.1 [点击查看详细设计文档](https://blog.lc044.love/post/13)

![数据库架构设计图](./doc/images/数据库架构设计图.png)

  * 全新框架、重构底层逻辑
  * 更低的内存占用
  * 更快的导出速度
  * 支持微信4.1：密钥在内存中以 XOR 混淆存放，自动从 `Weixin.dll` 静态提取 XOR key 并还原校验
  * 仅支持微信 4.x；微信 3.x 的支持代码已封存至 `legacy/v3` 分支

## 全新的UI
  * 更简洁
  * 更流畅
  * 更友好
  * 前后端彻底分离


## 🍉功能

- 🔒️🔑🔓️Windows本地微信数据库解密（支持微信4.0/4.1，密钥自动提取）
- 仿微信 WebUI 可视化（`webui/app.py`）
  - 还原微信聊天界面：文本、图片、视频、语音（点击播放）、文件（可下载）、表情包、引用消息、拍一拍等系统消息、音视频通话、分享链接
  - 日历视图：按天查看聊天记录分布，点击跳转
  - 增量同步：手动/自动把微信新消息解密入库
- 导出数据
  - 导出联系人（CSV）✅
  - 解密后的 sqlite 数据库✅
  - HTML✅（媒体打包 zip，支持自定义起止日期）
    - 文本、图片、视频、语音、文件、系统消息、分享链接、合并转发、转账、小程序、视频号
    - 表情包（导出时自动下载到本地，离线可看）、引用消息（可跳转定位原文）、音视频通话、位置分享、名片
    - 支持时间轴跳转
    - 分享链接、小程序支持超链接跳转
  - CSV / TXT / JSON ✅（WebUI 一键导出）
  - 群成员导出（CSV）✅（WebUI 一键导出）
  - Word / Excel / Markdown ✅（命令行调用导出器）
- ⚠️ 待完善
  - WebUI 暂不支持渲染：转账、合并转发、小程序、音乐/视频号卡片
  - 朋友圈导出、PDF 导出：仅保留接口定义，未适配微信 4.x

## 源码运行

环境要求：Windows 10/11，微信 4.x 已登录，Python 3.10+

**1. 安装依赖**

```bash
pip install -r requirements.txt          # 核心依赖（解密/导出）
pip install -r requirements-web.txt      # WebUI 依赖（flask、uiautomation）
```

**2. 数据输出目录（可选）**

默认输出到 `~/Documents/MemoTrace`，可通过以下任一方式指定：

* 环境变量 `MEMOTRACE_DATA_DIR`
* 仓库根目录 `config_local.json`：`{"data_root": "D:\\Files\\WeChatFiles\\MemoTrace_数据"}`

**3. 启动 WebUI（推荐）**

```bash
python webui/app.py
```

浏览器打开 `http://127.0.0.1:5000`，功能：

* 仿微信界面浏览聊天记录：文本/图片/语音/视频/文件/表情包/引用消息，点击日期的日历视图
* 增量同步：检测微信登录状态，手动或自动（默认间隔 60 秒）把新消息解密入库
* 导出：CSV / TXT / JSON 同步下载；HTML（含图片/语音/视频媒体，打包 zip）后台任务下载，支持自定义起止日期

**4. 一键命令行流程**

```bash
python run_memotrace.py
```

提取密钥（支持微信 4.1）→ 解密当前账号全部数据库 → 导出最近 30 天会话 HTML；可重复运行，已有解密数据自动跳过。

**5. 更多**

* [使用示例](./example/README.md)
* [开发者手册](./doc/开发者手册.md)
* [AI聊天（大模型微调指南）](./doc/MemoAI/readme.md)
* 单元测试：`python -m pytest tests/`

# 🏆致谢

<details>

* PC微信工具:[https://github.com/xaoyaoo/PyWxDump](https://github.com/xaoyaoo/PyWxDump)
* PyQt组件库:[https://github.com/PyQt5/CustomWidgets](https://github.com/PyQt5/CustomWidgets)
* 得力小助手:[ChatGPT](https://chat.openai.com/)

</details>

---
> \[!IMPORTANT]
> 
> 声明：该项目有且仅有一个目的：“留痕”——我的数据我做主，前提是“我的数据”其次才是“我做主”，禁止任何人以任何形式将其用于任何非法用途，对于使用该程序所造成的任何后果，所有创作者不承担任何责任🙄<br>
> 该软件不能找回删除的聊天记录，任何企图篡改微信聊天数据的想法都是无稽之谈。<br>
> 本项目所有功能均建立在”前言“的基础之上，基于该项目的所有开发者均不能接受任何有悖于”前言“的功能需求，违者后果自负。<br>
> 如果该项目侵犯了您或您产品的任何权益，请联系我删除<br>
> 软件贩子勿扰，违规违法勿扰，二次开发请务必遵守开源协议

[![Star History Chart](https://api.star-history.com/svg?repos=LC044/WeChatMsg&type=Date)](https://star-history.com/?utm_source=bestxtools.com#LC044/WeChatMsg&Date)

# 🎄温馨提示

如果您在使用该软件的过程中

* 发现新的bug
* 有新的功能诉求
* 操作比较繁琐
* 觉得UI不够美观
* 等其他给您造成困扰的地方

请提起[issue](https://github.com/LC044/WeChatMsg/issues)，我将尽快为您解决问题

# License

WeChatMsg is licensed under [MIT](./LICENSE).

Copyright © 2022-2024 by SiYuan.
