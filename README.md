# 漫画图书馆

漫画图书馆是 AstrBot 的 Suwayomi 插件。你可以在聊天里搜索漫画、查看书架、在线阅读、下载章节和追更，也可以在 AstrBot 管理面板里配置插件和管理订阅。

## 快速开始

1. 准备可从 AstrBot 访问的 Suwayomi Server，并在 Suwayomi 中安装所需的漫画源。 [Suwayomi Server](https://github.com/Suwayomi/Suwayomi-Server)
2. 在 AstrBot 的「插件」页安装本仓库。私有仓库可以先在 GitHub 下载 ZIP，再从 AstrBot 上传安装。手动安装时，将源码放在 `data/plugins/astrbot_plugin_manga_library/`，确保 `metadata.yaml` 与 `main.py` 直接位于该目录下，然后加载插件。
3. 打开「漫画图书馆」，填写 Suwayomi 地址、认证方式和默认漫画源。地址从 AstrBot 进程的网络环境访问。如果两者分属不同容器，可填写 Suwayomi 服务名和端口。
4. 给当前会话启用插件和对应的 LLM 工具。想在聊天中收到图片卡片时，打开「卡片展示 → 使用漫画卡片」。

在 AstrBot 4.29.4、Python 3.12 环境下验证。卡片在本机绘制，需要 Pillow 和可用的中日韩字体。Windows 可使用系统字体，Linux 可安装 Noto CJK 字体。

## 聊天怎么用

| 想做什么 | 可以这样说 |
| --- | --- |
| 跨源搜索 | 在所有漫画源搜《深蓝图书馆》，给我 6 条结果 |
| 标签和画师 | 搜奇幻标签。或者找这个画师的汉化作品，再换一批 |
| 热榜 | 看禁漫天堂本周热榜 |
| 查看章节 | 列出第 2 部的章节目录。再说「目录下一页」 |
| 在线阅读或下载 | 在线看第 2 部的第一话。或者把第 2 部第一话下成 PDF |
| 书架 | 看看我的书架。从书架随机抽 5 部 |
| 订阅 | 订阅第 2 部。或者订阅奇幻标签、查看订阅、马上检查更新 |

搜索默认返回 6 条。全局搜索并发查询各源，优先让有结果的源各展示一条，再按每源上限补齐，总条数仍受本次搜索数量限制。支持标题、标签、作者、画师和 JM 号。

章节目录首页最多显示 10 条并展示漫画信息，续页每页最多 13 条。首次打开和翻页每次最多发两页，章节编号跨页连续。同一话有多个版本时会优先选汉化版，也可以用目录中的章节 ID 精确选择。下载支持 PDF、ZIP 和图片，在线阅读默认每批发送 5 页。

## 卡片预览

搜索结果、章节目录、书架、随机抽取和订阅卡片使用同一套本机绘制样式。每张搜索或书架列表最多显示 6 部，长列表自动拆页。可在管理面板调整卡片底色和序号颜色。

![搜索结果和章节目录示例](docs/images/search-and-chapters.png)

![随机抽取、章节更新和批量订阅示例](docs/images/library-and-subscriptions.png)

## 管理面板

从 AstrBot 侧边栏打开「漫画图书馆」，可以查看连接、书架和订阅统计，调整搜索、阅读下载、推送与卡片设置，也能按会话逐条删除作品、画师和标签订阅。下面的图片使用示例数据。

![漫画图书馆管理面板示例](docs/images/dashboard.png)

| 认证方式 | 配置 |
| --- | --- |
| `none` | 地址即可 |
| `basic` | 用户名和密码 |
| `jwt` | JWT Token，或用于自动登录的用户名和密码 |

订阅默认每 30 分钟检查一次。关闭自动推送后，仍可手动检查更新。面板保存的设置会同步到插件配置。备份或迁移时，可同时保留 `data/config/astrbot_plugin_manga_library_config.json` 和 `data/plugin_data/astrbot_plugin_manga_library/`。订阅、状态和临时文件都位于插件数据目录。

## AI 工具

| 工具 | 用途 |
| --- | --- |
| `suwayomi_search` | 搜索漫画或查看热榜，返回可继续选择的编号 |
| `suwayomi_download` | 查看章节目录、指定章节版本或下载 PDF、ZIP 和图片 |
| `suwayomi_read` | 在线阅读，支持翻页和翻话 |
| `suwayomi_library` | 查看、随机抽取和维护书架 |
| `suwayomi_subscribe` | 管理漫画、标签和画师订阅，手动检查更新 |
| `suwayomi_sources` | 列出漫画源或切换默认源 |
| `suwayomi_ehtop` | 查看 E-Hentai / ExHentai 热榜 |

## 来源和许可证

本插件在 FFFold 的 Suwayomi 插件基础上修改。漫画图书馆维护了本机卡片、章节分页、阅读、订阅管理和 WebUI。 [上游仓库 · © Fold](https://github.com/FFFold/astrbot_plugin_suwayomi_server)

代码使用 [GNU AGPL-3.0](LICENSE)。README 中的封面和示例记录为演示素材。
