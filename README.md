<div align="center">

<img src="logo.png" width="120" alt="漫画图书馆 logo">

# 漫画图书馆

**astrbot_plugin_manga_library**

<img src="https://count.getloli.com/@astrbot-plugin-manga-library?name=astrbot-plugin-manga-library&theme=booru-jaypee&padding=6&offset=0&align=top&scale=1&pixelated=1&darkmode=auto" alt="visitors">

在聊天里搜漫画、看热榜、在线读、下章节、追更新 —— 由你自己的 Suwayomi 驱动的 AstrBot 漫画插件

[![AstrBot Plugin](https://img.shields.io/badge/AstrBot-Plugin-1b5e4a?style=flat-square)](https://github.com/AstrBotDevs/AstrBot)
[![Version](https://img.shields.io/badge/version-v1.5.0-b93928?style=flat-square)](https://github.com/Zdram/astrbot_plugin_manga_library)
[![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Suwayomi](https://img.shields.io/badge/backend-Suwayomi--Server-6b4fbb?style=flat-square)](https://github.com/Suwayomi/Suwayomi-Server)
[![License](https://img.shields.io/badge/license-AGPL--3.0-blue?style=flat-square)](LICENSE)

[功能](#-功能一览) · [预览](#-效果预览) · [快速开始](#-快速开始) · [聊天用法](#-聊天用法) · [AI 工具](#-ai-工具) · [配置](#%EF%B8%8F-配置项) · [常见问题](#-常见问题)

</div>

---

## ✨ 功能一览

| | 功能 | 说明 |
| :---: | --- | --- |
| 🔍 | **多维搜索** | 按标题、标签、作者、画师或 JM 号搜索；支持「换一批」自动去重 |
| 🌐 | **全局搜索** | 并发查询所有漫画源，优先让每个有结果的源都露面 |
| 🔥 | **热榜** | 禁漫天堂 / 哔咔漫画 / 拷贝漫画的日、周、月榜，以及 E-Hentai / ExHentai 热榜 |
| 📖 | **在线阅读** | 按批次发送页面，支持上一页 / 下一页 / 上一话 / 下一话 |
| 📥 | **章节下载** | 输出 PDF、ZIP 或图片，多章节可合并为一个文件 |
| 🈶 | **汉化优先** | 同一话有多个版本时自动选汉化版，也可用章节 ID 精确指定 |
| 📚 | **书架** | 查看、维护书架，或从书架里随机抽几部 |
| 🔔 | **订阅追更** | 订阅作品、标签或画师，后台定时检查并主动推送新章节，发送失败下次重试 |
| 🎴 | **漫画卡片** | 搜索结果、目录、书架、订阅以图片卡片展示；「古典」「橱窗」两种样式，封面可柔化、墨印或隐去 |
| 🖥️ | **管理面板** | 「藏书阁」侧边栏面板：调整设置、预览卡片、查看阅读进度、立即巡查订阅、管理订阅 |

插件自动读取当前 Suwayomi 提供的漫画源，支持按源搜索和全局搜索。安装或移除扩展后，在插件管理面板点击「刷新状态」，或在聊天里问「有哪些漫画源」，即可查看新列表。禁漫天堂、哔咔漫画、拷贝漫画和 E 站有专门的搜索或热榜优化，其他源使用 Suwayomi 提供的搜索和热门列表。

## 📸 效果预览

<div align="center">

<img src="docs/images/card-styles.jpg" width="820" alt="同一组搜索结果的古典样式与橱窗样式卡片">

<sub>搜索结果卡片：左为「古典」样式，右为「橱窗」样式。</sub>

<br><br>

<img src="docs/images/chapter-directory.jpg" width="680" alt="古典样式章节目录卡片的首页和续页">

<sub>章节目录卡片：左为首页（含漫画信息），右为续页。</sub>

<br><br>

<img src="docs/images/cover-modes.jpg" width="680" alt="同一封面的原色、柔和、墨印、隐去四种处理">

<sub>封面处理：原色 / 柔和 / 墨印 / 隐去，两种样式通用。</sub>

</div>

示例均为插件实际渲染的卡片，作品来自拷贝漫画。目录直接显示漫画源提供的章名，按话数排列，同一话的其它汉化版紧跟在正文之后，可通过右侧的章节 ID 区分和精确选择。

「古典」是纸张风格，底色可自定义；「橱窗」用深色底，把封面放大做主角，适合封面颜色鲜艳的作品。如果觉得封面太抢眼，可以用「柔和」或「墨印」压低色彩，或者用「隐去」换成竖排书名扉页。

## 🚀 快速开始

### 1. 准备 Suwayomi

部署一个 AstrBot 能访问到的 [Suwayomi Server](https://github.com/Suwayomi/Suwayomi-Server)，并在其中安装你需要的漫画源扩展。

### 2. 安装插件

- **插件市场 / 链接安装：** 在 AstrBot「插件」页，用仓库地址 `https://github.com/Zdram/astrbot_plugin_manga_library` 安装
- **ZIP 安装：** 在 GitHub 下载 ZIP，然后在 AstrBot 中上传
- **手动安装：** 把源码放到 `data/plugins/astrbot_plugin_manga_library/`，确保 `metadata.yaml` 和 `main.py` 直接位于该目录下，再重载插件

依赖（`httpx`、`Pillow`）会通过 `requirements.txt` 自动安装。

### 3. 填写配置

打开插件配置或侧边栏的「漫画图书馆」面板，至少填写：

| 配置 | 说明 |
| --- | --- |
| Suwayomi 服务地址 | 默认 `http://127.0.0.1:4567` |
| 认证方式 | `none` / `basic` / `jwt`，见[认证方式](#认证方式) |
| 默认漫画源 | 未指定源时搜索用的源 |

> [!TIP]
> 地址是从 **AstrBot 进程所在的网络** 去访问的。如果 AstrBot 和 Suwayomi 在不同的 Docker 容器里，填 Suwayomi 的服务名和端口，例如 `http://suwayomi:4567`。

### 4. 启用并开始使用

给当前会话启用插件和对应的 LLM 工具，然后直接用自然语言跟 Bot 说话即可。漫画卡片默认开启，可在「卡片展示 → 使用漫画卡片」关闭。

> [!NOTE]
> 已在 **AstrBot 4.29.4 + Python 3.12** 下验证。卡片在本机绘制，需要可用的中日韩字体：Windows 可直接用系统字体，Linux 建议安装 Noto CJK。

## 💬 聊天用法

本插件以 LLM 工具的形式工作，**不需要记命令**，像下面这样说就行：

| 想做什么 | 可以这样说 |
| --- | --- |
| 跨源搜索 | 在所有漫画源搜《深蓝图书馆》，给我 6 条结果 |
| 标签 / 画师 | 搜奇幻标签 · 找这个画师的汉化作品，再换一批 |
| JM 号 | 搜 JM1459800 |
| 热榜 | 看禁漫天堂本周热榜 |
| 查看章节 | 列出第 2 部的章节目录 → 目录下一页 |
| 在线阅读 | 在线看第 2 部的第一话 → 下一页 / 下一话 |
| 下载 | 把第 2 部第一话下成 PDF |
| 书架 | 看看我的书架 · 从书架随机抽 5 部 |
| 订阅 | 订阅第 2 部 · 订阅奇幻标签 · 查看订阅 · 马上检查更新 |

<details>
<summary><b>📋 行为细节（点击展开）</b></summary>

<br>

**搜索**
- 默认返回 6 条，明确说数量时按你说的来，上限 20 条
- 全局搜索时各源并发查询，先让每个有结果的源各展示一条，再按「每源上限」补齐，总数仍受本次搜索条数限制
- `JM1459800` 或纯数字 `1459800` 会自动切到禁漫源，小写 `jm` 会自动转大写

**章节目录**
- 首页最多 10 条并附带漫画信息，续页每页最多 13 条
- 首次打开和每次翻页最多发两页，编号跨页连续
- 直接显示漫画源提供的章名；源里没有章名时用话数补上，话数也没有时显示「未命名章节」
- 有话数的章节按话数排序，同一话的不同版本各自保留目录编号和章节 ID
- 计数会区分话数和目录记录，例如「26 话 · 35 条记录」

**阅读与下载**
- 在线阅读默认每批 12 页，可在「阅读与下载」调整为 1–20 页。QQ 私聊和群聊每批发送一条合并转发，点开后按顺序查看图片
- 图片模式下，章节超过 15 页会先问你：继续发图、转 PDF，还是转 ZIP
- 多章节下载默认合并为一个 PDF（ZIP 按章节分目录）

**订阅**
- 作品、标签、画师订阅都在发送成功后才把更新记为已检查，发送失败的更新会在下次检查时重试
- 手动检查和后台巡查会协调同一条订阅，不会同时重复推送
- 关闭自动推送时，未推送的更新会一直保留，可以说「马上检查更新」手动检查并发送

**卡片**
- 卡片由本机 Pillow 绘制，每张搜索或书架卡片最多 6 部，长列表自动分页
- 开启「群聊隐去封面」后，群聊卡片不显示封面，也不会下载封面；私聊仍按「封面处理」显示
- 卡片绘制或发送失败时自动回退为文字
- 查看书架或随机抽取时，关闭卡片会直接收到编号文字列表，也可以回复编号来阅读或下载

</details>

## 🤖 AI 工具

| 工具 | 用途 |
| --- | --- |
| `suwayomi_search` | 搜索漫画或查看热榜，返回可继续选择的编号 |
| `suwayomi_download` | 查看章节目录、指定章节版本，或下载 PDF / ZIP / 图片 |
| `suwayomi_read` | 在线阅读，支持翻页和翻话 |
| `suwayomi_library` | 查看、随机抽取和维护书架 |
| `suwayomi_subscribe` | 管理作品、标签和画师订阅，手动检查更新 |
| `suwayomi_sources` | 列出漫画源或切换默认源（切换结果会持久保存） |
| `suwayomi_ehtop` | 查看 E-Hentai / ExHentai 热榜 |

## ⚙️ 配置项

所有配置都可以在 AstrBot 插件配置页或「漫画图书馆」管理面板中修改，两边保存的内容会互相同步。

### 认证方式

| 模式 | 需要填写 |
| --- | --- |
| `none` | 只填地址 |
| `basic` | 用户名 + 密码 |
| `jwt` | JWT Token；留空则用用户名 + 密码自动登录并缓存 |

<details>
<summary><b>📋 完整配置列表（点击展开）</b></summary>

<br>

**连接**

| 配置键 | 默认值 | 说明 |
| --- | --- | --- |
| `suwayomi_url` | `http://127.0.0.1:4567` | Suwayomi 服务地址 |
| `suwayomi_auth_mode` | `none` | 认证方式 |
| `suwayomi_auth_username` | — | Basic / JWT 用户名 |
| `suwayomi_auth_password` | — | Basic / JWT 密码 |
| `suwayomi_auth_token` | — | JWT Token（可选） |
| `request_timeout` | `30` | 请求超时（秒） |

**搜索**

| 配置键 | 默认值 | 说明 |
| --- | --- | --- |
| `default_source` | `禁漫天堂` | 默认漫画源。可在管理面板选择，或填源名、源 ID。所选源不可用时，使用当前可用源 |
| `search_limit` | `6` | 默认返回条数（上限 20） |
| `global_search_per_source` | `3` | 全局搜索时每个源最多取几本 |
| `seen_ids_max` | `3000` | 「换一批」去重记录上限 |

**阅读与下载**

| 配置键 | 默认值 | 说明 |
| --- | --- | --- |
| `download_format` | `pdf` | 默认格式：`pdf` / `zip` / `image` |
| `image_threshold` | `15` | 图片模式超过该页数时先询问 |
| `images_per_message` | `5` | 图片模式每条消息的图片数 |
| `read_batch_pages` | `12` | 在线阅读默认每批发送页数，范围 1–20 |
| `download_concurrency` | `4` | 页面下载并发数（上限 8） |
| `batch_merge_default` | `true` | 多章节默认合并下载 |

**订阅**

| 配置键 | 默认值 | 说明 |
| --- | --- | --- |
| `subscription_check_interval` | `30` | 检查间隔（分钟），启动后会先立即检查一次 |
| `subscription_push_enabled` | `true` | 是否自动推送更新 |

**卡片**

| 配置键 | 默认值 | 说明 |
| --- | --- | --- |
| `result_cards_enabled` | `true` | 是否使用漫画卡片 |
| `card_style` | `古典` | 卡片样式：`古典` / `橱窗` |
| `card_cover_mode` | `原色` | 封面处理：`原色` / `柔和` / `墨印` / `隐去` |
| `card_hide_cover_in_group` | `false` | 群聊隐去封面；开启后群聊卡片不显示封面，私聊不受影响 |
| `card_badge_color` | `#f4efe6` | 卡片底色，仅用于古典样式（橱窗使用固定深色底） |
| `card_badge_text_color` | `#b93928` | 序号与强调色，两种样式通用 |

</details>

## 🖥️ 管理面板

从 AstrBot 侧边栏打开「漫画图书馆」。面板做成了「藏书阁」的样子：左侧书脊是八个入口，切换时会翻页。顶部显示 Suwayomi 连接状态，以及书架、漫画源、订阅和待处理任务的统计。

| 书脊 | 内容 |
| --- | --- |
| 馆务 | 连接与认证：服务地址、认证方式、请求超时 |
| 检索 | 漫画搜索：默认漫画源（从 Suwayomi 读取的下拉列表）、搜索条数、查重设置 |
| 借阅 | 阅读与下载设置；旁边列出正在阅读的会话和等待选择格式的下载，可以「结束会话」或「撤下」待选记录 |
| 通告 | 订阅推送设置；旁边显示上次与下次巡查、最近推送记录，也可以点「立即检查」马上巡查一次 |
| 书卡 | 卡片展示设置；旁边实时预览搜索结果、章节目录和订阅更新卡片，可切换私聊 / 群聊场景、套用预设配色、点开看原尺寸 |
| 书目 / 画师 / 标签 | 作品、画师、标签三类订阅，按会话分组，可逐条删除 |

改动的设置项会标出「已改」，可以先在预览里看效果再保存，也可以撤销或恢复默认。认证密码和 Token 已保存时留空即保持不变。

## 💾 数据与备份

订阅、状态和临时文件都存放在插件数据目录。备份或迁移时，保留下面两处即可：

```
data/config/astrbot_plugin_manga_library_config.json   # 插件配置
data/plugin_data/astrbot_plugin_manga_library/         # 订阅、状态、封面缓存、临时文件
```

## ❓ 常见问题

<details>
<summary><b>连不上 Suwayomi？</b></summary>

<br>

先确认地址是从 AstrBot 所在环境能访问到的。AstrBot 跑在 Docker 里时，`127.0.0.1` 指的是容器自己，需要改成宿主机 IP 或 Suwayomi 的容器服务名。如果 Suwayomi 开了认证，记得把认证方式和账号一起填上。

</details>

<details>
<summary><b>卡片上的中文显示成方块？</b></summary>

<br>

系统里缺少中日韩字体。Linux 下安装 Noto CJK 字体（如 `fonts-noto-cjk`）后重载插件即可。

</details>

<details>
<summary><b>开启了卡片，但收到的还是文字？</b></summary>

<br>

卡片绘制或发送失败时插件会自动回退为文字。请检查 Pillow 是否安装成功、字体是否可用，以及 AstrBot 日志中的报错。

</details>

<details>
<summary><b>订阅没有收到推送？</b></summary>

<br>

确认「订阅更新自动推送」已开启。通知发送失败会在下次检查时重试。关闭自动推送时，待推送的更新会保留，也可以对 Bot 说「马上检查更新」手动检查和发送，或在管理面板「通告」页点击「立即检查」。

旧版本在发送失败时可能已把更新记为已检查，这部分更新无法自动识别和补发。

</details>

<details>
<summary><b>封面太花哨，不想在群里显示？</b></summary>

<br>

在「卡片展示」里把「封面处理」改成「柔和」或「墨印」可以压低色彩，改成「隐去」则完全不显示封面。只想在群聊隐藏时，打开「群聊隐去封面」即可，私聊照常显示。管理面板的「书卡」页可以切到群聊场景预览效果。

</details>

<details>
<summary><b>同一话有好几个版本，怎么选我想要的那个？</b></summary>

<br>

插件默认优先汉化版。章节目录里每一行右侧都有章节 ID，直接告诉 Bot「下载章节 ID 9116」这样就能精确选择。

</details>

## 🙏 致谢

- [Suwayomi-Server](https://github.com/Suwayomi/Suwayomi-Server) —— 漫画后端
- [AstrBot](https://github.com/AstrBotDevs/AstrBot) —— 机器人框架
- [httpx](https://github.com/encode/httpx) · [Pillow](https://github.com/python-pillow/Pillow)

## 📄 许可证

本项目使用 [GNU AGPL-3.0](LICENSE) 许可证。
