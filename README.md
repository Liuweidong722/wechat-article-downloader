# 微信公众号文章下载器 · 免密钥安全版

> 原作者：**AI科技男发布**　|　基线版本：v5.1.12　|　本仓库：`v5.1.12-lite`

一个本地运行的微信公众号文章归档工具：粘贴文章链接或合集链接，批量导出 **HTML / Word / PDF / Markdown / TXT / MHTML**，同时维护本地 SQLite 文章库。

**本仓库只收录不需要微信密钥的功能。** 原项目中的代理抓包、Cookie 解密、微信进程内存扫描、缓存凭证提取等模块（以及依赖它们的"整号历史采集 / 订阅监听"入口）均未收录，仓库也不会改动系统代理、安装证书或读取微信登录态。

## 能做什么

| 模块 | 说明 |
| --- | --- |
| 单篇 / 批量下载 | 一行一个链接，自动识别短链与带 `__biz` 的长链接，去重后进入下载队列 |
| 微信浏览记录导入 | 读取本机微信内置浏览器的访问记录，列出打开过的公众号文章，勾选后批量下载 |
| 合集 / 专栏下载 | 含 `album_id` / `cur_album_id` 的合集链接，无需密钥即可解析并批量下载 |
| 文章库 | 本地 SQLite 记录下载历史，可按关键词筛选、一键导出 Excel / CSV |
| 六种导出格式 | HTML 保留原版式；Word / PDF 自排版；Markdown / TXT 便于语料整理；MHTML 单文件归档 |
| 图片与多媒体 | 正文图本地化按顺序编号，webp 自动转 PNG；评论、音频、视频可选 |
| MCP 服务 | 内置 `http://127.0.0.1:4545/mcp`（Streamable HTTP），AI 客户端可直接调用下载能力 |
| 界面 | pywebview 桌面窗口，白天 / 夜间主题，设置自动记忆 |

## 快速开始

```bash
git clone https://github.com/Liuweidong722/wechat-article-downloader.git
cd wechat-article-downloader
python -m venv .venv
# Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app/main.py
```

> 需要 Windows + Python 3.10 以上；`pywebview` 在 Windows 上使用 Edge WebView2 运行时（多数 Win10/11 已内置）。

打包为单机 exe（可选）：

```bash
pip install pyinstaller
pyinstaller --noconfirm --windowed --name WeChatDownloader --add-data "app/web;app/web" app/main.py
```

## 从微信浏览记录导入的原理

电脑版微信的内置浏览器基于 Chromium，你在微信里点开过的每一篇公众号文章都会写进本地访问记录。本工具直接读取这份 SQLite 记录并列出标题与链接，**不联网取列表、不需要任何凭证、不修改系统设置**。只列出本机微信打开过的文章；没打开过的不会出现。

## MCP 工具

设置页勾选"启动 MCP 服务（4545）"后，在支持 MCP 的客户端中添加 `http://127.0.0.1:4545/mcp`：

| 工具 | 作用 |
| --- | --- |
| `download_article` | 下载单篇；传合集链接会自动展开 |
| `list_album` | 只解析合集，返回标题清单 |
| `download_album` | 下载整个合集，可用 `limit` 限制篇数 |
| `list_wechat_history` | 列出本机微信浏览记录中的文章 |
| `download_wechat_history` | 按关键词 / 条数或指定链接批量下载 |
| `export_article_data` | 导出 CSV / XLSX |
| `job_status` | 查询异步任务进度 |

## 与本仓库刻意不包含的功能

原项目的"按公众号采集整号历史"和"订阅更新监听"依赖从微信侧获取的 `key` / `pass_ticket` / `wap_sid2` 等登录凭证。微信 4.x 起这些值不再出现在可见链接中，相关采集链路本身也不稳定，本仓库将其整体移除（包括实现代码），只保留免密钥路径。

## 目录结构

```
app/
  main.py           pywebview 入口
  api.py            前端桥接层 / 任务调度
  config.py         配置与路径
  core/
    wxparse.py      文章页解析、链接归一化
    wxhistory.py    微信浏览记录扫描
    history.py      合集接口（无需密钥）
    taskq.py        下载队列
    exporter.py     多格式导出
    pdfwriter.py    内置 PDF 排版引擎
    db.py           文章库
    mcp.py          MCP Streamable HTTP 服务
  web/              前端 HTML / CSS / JS
docs/使用说明.md     详细使用说明
```

## 合规与免责声明

本软件仅用于**技术学习与个人资料归档**。使用者应自行承担因下载、传播内容产生的全部责任，尊重原作者版权，下载内容请在 24 小时内删除，不得用于商业用途。请勿使用本工具批量抓取超出个人合理使用范围的内容，或绕过平台的访问限制。
