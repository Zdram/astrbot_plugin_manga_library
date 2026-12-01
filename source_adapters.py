"""漫画源适配：描述某家漫画源与通用流程不同的地方。

主插件本身不内置任何漫画源的专门适配。适配由「插件」文件提供（见 source_plugins.py），
放在插件数据目录的 plugins 文件夹里。没有适配的漫画源走通用流程：
用 Suwayomi 的搜索和热门列表取结果，按通用的汉化标签判断中文作品，按话数显示章节。

这个文件只描述规则，不访问网络，也不依赖 AstrBot。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from regex import Pattern

# 所有漫画源共用的汉化标签片段：作品标签里含有其中之一，就算中文作品。
CN_TAG_TOKENS: tuple[str, ...] = (
    "中文",
    "汉化",
    "漢化",
    "简体",
    "簡體",
    "繁体",
    "繁體",
)

_PAGE_COUNT_DESCRIPTION_RE = re.compile(r"页数/长度：\s*(\d+)")

# 热榜范围在筛选项里的常见写法，按日/周/月（1/2/3）排列；越靠前越优先。
RANGE_WORDS: dict[int, tuple[str, ...]] = {
    1: ("今天", "今日", "24小时", "24小時", "日榜", "每日", "日"),
    2: ("这周", "本周", "這週", "本週", "7天", "周榜", "週榜", "每周", "周", "週"),
    3: ("本月", "30天", "月榜", "每月", "月"),
}


@dataclass(frozen=True)
class FilterPick:
    """在漫画源的筛选项里按名称找到一项，并选中其中一个选项。

    扩展更新后筛选项的位置可能变化，所以按名称和选项文字查找，不写死位置。
    """

    # 筛选项名称，与其中任意一个完全相同即可。
    names: tuple[str, ...]
    # 要选中的选项：先找文字完全相同的，再找包含这些文字的。
    options: tuple[str, ...] = ()
    # 选项随热榜范围变化（今天/这周/本月），这时不看 options。
    by_range: bool = False
    # 排序筛选项的方向。
    ascending: bool = False


@dataclass(frozen=True)
class CodeSearch:
    """按作品编号直接查询。

    带前缀的数字（前缀不分大小写）一律算编号；不带前缀时，
    至少 min_digits 位纯数字才算编号。
    """

    prefix: str
    min_digits: int
    # 编号的叫法，用在提示里，例如「XX 号」。
    label: str = ""
    # 搜索类型的别名：用户或 AI 用这些词指定按编号搜索。
    aliases: tuple[str, ...] = ()

    def normalize(self, keyword: Any) -> str | None:
        """单个编号：返回规范写法（前缀大写），不是编号时返回 None。"""
        text = str(keyword or "").strip()
        if re.fullmatch(rf"{re.escape(self.prefix)}\d+", text, re.IGNORECASE):
            return self.prefix + text[len(self.prefix) :]
        if re.fullmatch(rf"\d{{{self.min_digits},}}", text):
            return self.prefix + text
        return None

    def split(self, keyword: Any) -> list[str]:
        """一串编号（逗号、空格、顿号等分隔）：全部是编号时返回规范列表，否则返回空列表。"""
        text = str(keyword or "").strip()
        if not text:
            return []
        parts = [part for part in re.split(r"[,，、;\s]+", text) if part]
        codes: list[str] = []
        for part in parts:
            matched = re.fullmatch(
                rf"(?:{re.escape(self.prefix)})?(\d{{{self.min_digits},}})",
                part,
                re.IGNORECASE,
            )
            if not matched:
                return []
            codes.append(self.prefix + matched.group(1))
        return codes

    def describe(self) -> str:
        return f"{self.prefix}+数字或纯 {self.min_digits} 位以上数字"

    @property
    def display_name(self) -> str:
        return self.label or f"{self.prefix} 号"


@dataclass(frozen=True)
class SourceAdapter:
    """一家漫画源的专门优化。除 label 外都是可选项，没填就按通用流程处理。"""

    # 插件里显示的名称，也是这家源在搜索结果里的来源名。
    label: str
    # 对应的 Suwayomi 源 ID。识别、排序和热榜筛选按 ID 进行。
    source_ids: tuple[str, ...] = ()
    # 没有固定 ID 的同系源（例如按语言拆开的多个源）按名称识别。
    name_match: Callable[[str], bool] | None = None
    # 用户可以用来指代这家源的叫法。
    aliases: tuple[str, ...] = ()
    # 面板「源目录」里显示的专门适配说明。
    features: str = ""
    # 日/周/月热榜：用空关键词加这些筛选项搜索。不填时热榜用源站的热门列表。
    ranking: tuple[FilterPick, ...] = ()
    # 这家源额外的汉化标签片段，与 CN_TAG_TOKENS 合并使用。
    cn_tags: tuple[str, ...] = ()
    # 带这些标签片段的作品一律不显示。
    excluded_tags: tuple[str, ...] = ()
    # 汉化作品排在前面，未汉化的作品在来源后标「（未汉化）」。
    prefer_translated: bool = False
    # 搜不到时，把简体搜索词换成繁体再搜一次。
    trad_fallback: bool = True
    # 搜索词含中文时，先把繁体和标点归一成简体再发给源站。
    simplify_cjk_query: bool = False
    # 一部作品就是一章，计数显示页数而不是话数，目录按源站原顺序。
    page_based: bool = False
    # 画师搜索判断中文作品的方法；不填时用汉化标签判断。
    chinese_check: Callable[[list[str]], bool] | None = None
    # 作品编号查询。
    code_search: CodeSearch | None = None
    # 排列顺序：数字小的排在前面。
    priority: int = 100
    # 提供这项适配的插件文件名。
    plugin: str = ""

    def matches_id(self, source_id: Any) -> bool:
        return str(source_id) in self.source_ids

    def matches_label(self, label: Any) -> bool:
        text = str(label or "")
        return text == self.label or bool(self.name_match and self.name_match(text))


@dataclass(frozen=True)
class Toplist:
    """插件提供的外部榜单：读取一个网页，按规则取出条目，再到指定漫画源里找到对应作品。"""

    name: str
    pages: tuple[tuple[str, str], ...]  # (榜单页名称, 网址)
    pattern: Pattern[str]  # 命名分组 id 必填，title、rank 可选
    source: str  # 用来找作品的漫画源（名称、别名或 ID）
    lookup: str  # 在该源搜索的关键词，{id} 换成条目 ID
    url_contains: str = ""  # 搜索结果里优先挑网址包含这段文字的，{id} 换成条目 ID
    aliases: tuple[str, ...] = ()
    description: str = ""
    default_page: str = ""
    plugin: str = ""

    def page_url(self, page: str) -> tuple[str, str]:
        wanted = str(page or "").strip() or self.default_page
        for label, url in self.pages:
            if label == wanted:
                return label, url
        return self.pages[0]


@dataclass
class PluginExtras:
    """插件提供的、与具体漫画源无关的附加内容。"""

    # 额外的常用标签词：用户的搜索词全是这些词时，按标签搜索。
    tag_keywords: set[str] = field(default_factory=set)
    # 搜索词末尾可以去掉的词，例如「XX漫画」里的「漫画」。
    query_suffixes: list[str] = field(default_factory=list)
    # 同一话有多个版本时，章节名或汉化组含这些文字的版本优先。
    chapter_bonus: list[str] = field(default_factory=list)
    # 追加到 AI 工具说明的文字：工具名 -> 段落列表。
    tool_notes: dict[str, list[str]] = field(default_factory=dict)
    toplists: list[Toplist] = field(default_factory=list)


_adapters: tuple[SourceAdapter, ...] = ()
_extras = PluginExtras()


def install(adapters: Iterable[SourceAdapter], extras: PluginExtras) -> None:
    """换上一组新的适配（读取插件后调用）。"""
    global _adapters, _extras
    _adapters = tuple(sorted(adapters, key=lambda adapter: adapter.priority))
    _extras = extras


def current_adapters() -> tuple[SourceAdapter, ...]:
    return _adapters


def current_extras() -> PluginExtras:
    return _extras


def adapter_by_id(
    source_id: Any, adapters: Iterable[SourceAdapter] | None = None
) -> SourceAdapter | None:
    pool = _adapters if adapters is None else adapters
    return next((adapter for adapter in pool if adapter.matches_id(source_id)), None)


def adapter_by_label(
    label: Any, adapters: Iterable[SourceAdapter] | None = None
) -> SourceAdapter | None:
    pool = _adapters if adapters is None else adapters
    return next((adapter for adapter in pool if adapter.matches_label(label)), None)


def read_page_count(manga: dict) -> int | None:
    """按页计数的作品：优先取 Suwayomi 作品 meta 里的 pageCount，其次详情描述里的页数。"""
    meta = manga.get("meta")
    if isinstance(meta, list):
        for item in meta:
            if isinstance(item, dict) and str(item.get("key") or "") == "pageCount":
                try:
                    return int(str(item.get("value")))
                except (TypeError, ValueError):
                    pass
    matched = _PAGE_COUNT_DESCRIPTION_RE.search(str(manga.get("description") or ""))
    return int(matched.group(1)) if matched else None


def _option_index(values: list[Any], words: Iterable[str]) -> int | None:
    texts = [_filter_text(value) for value in values]
    words = tuple(_filter_text(word) for word in words)
    for word in words:
        if word in texts:
            return texts.index(word)
    for word in words:
        if len(word) < 2:
            continue
        for index, text in enumerate(texts):
            if re.search((r"(?<![0-9])" if word[0].isdigit() else "") + re.escape(word), text):
                return index
    return None


def _filter_text(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value)).strip().casefold()


def resolve_filters(
    picks: Iterable[FilterPick], filters: list[dict], range_value: int
) -> list[dict] | None:
    """按漫画源实际的筛选项列表，把 FilterPick 换成 Suwayomi 的筛选改动；有一项找不到就返回 None。

    filters 是 Suwayomi 返回的筛选项，每项含 type（SelectFilter、SortFilter 等）、name 和 values。
    """
    changes: list[dict] = []
    used: set[int] = set()
    for pick in picks:
        names = {_filter_text(name) for name in pick.names}
        words = RANGE_WORDS.get(range_value, RANGE_WORDS[1]) if pick.by_range else pick.options
        for position, item in enumerate(filters):
            kind = item.get("type")
            if position in used or kind not in ("SelectFilter", "SortFilter"):
                continue
            if _filter_text(item.get("name") or "") not in names:
                continue
            index = _option_index(item.get("values") or [], words)
            if index is None:
                continue
            if kind == "SelectFilter":
                changes.append({"position": position, "selectState": index})
            else:
                changes.append(
                    {"position": position, "sortState": {"index": index, "ascending": pick.ascending}}
                )
            used.add(position)
            break
        else:
            return None
    return changes
