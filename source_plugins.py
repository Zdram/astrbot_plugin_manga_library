"""读取漫画图书馆的「插件」：放在插件数据目录 plugins 文件夹里的 .toml 文本文件。

插件只描述规则（漫画源别名、榜单筛选、汉化标签、外部榜单等），不包含程序代码，
读取时逐项校验。一个插件写错了只跳过这个插件，并给出出错的位置，其他插件照常生效。
写法见 README 的「插件」一节。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

import regex

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 没有 tomllib，用同一套实现的 tomli
    import tomli as tomllib

from .source_adapters import (
    CodeSearch,
    FilterPick,
    PluginExtras,
    SourceAdapter,
    Toplist,
)

# 插件格式的版本。格式有不兼容的改动时加一，旧插件会提示需要更新。
PLUGIN_API = 1
PLUGIN_MAX_BYTES = 256 * 1024
TOOL_NOTE_KEYS = ("search", "subscribe", "toplist")
_FILE_NAME_RE = re.compile(r"^[\w\-. ()（）一-鿿]{1,80}\.toml$")


class PluginError(ValueError):
    """插件内容不符合格式；消息里写明出错的位置。"""


@dataclass
class PluginInfo:
    """面板上显示的一个插件。"""

    file: str
    name: str = ""
    version: str = ""
    description: str = ""
    enabled: bool = True
    error: str = ""
    sources: list[str] = field(default_factory=list)
    toplists: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "name": self.name or self.file,
            "version": self.version,
            "description": self.description,
            "enabled": self.enabled,
            "error": self.error,
            "sources": self.sources,
            "toplists": self.toplists,
        }


@dataclass
class ParsedPlugin:
    name: str
    version: str
    description: str
    adapters: list[SourceAdapter]
    extras: PluginExtras


def valid_file_name(name: str) -> bool:
    return (
        bool(_FILE_NAME_RE.fullmatch(name))
        and not name.startswith(".")
        and not PureWindowsPath(name).is_reserved()
    )


# ---------- 字段读取 ----------


def _text(table: dict, key: str, where: str, *, required: bool = False, default: str = "") -> str:
    value = table.get(key, None)
    if value is None:
        if required:
            raise PluginError(f"{where}缺少 {key}")
        return default
    if not isinstance(value, str):
        raise PluginError(f"{where}{key} 必须是文字")
    value = value.strip()
    if required and not value:
        raise PluginError(f"{where}{key} 不能为空")
    return value


def _texts(table: dict, key: str, where: str, *, numeric: bool = False) -> tuple[str, ...]:
    value = table.get(key, [])
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(
        isinstance(item, str) or (numeric and type(item) is int) for item in value
    ):
        raise PluginError(f"{where}{key} 必须是文字列表")
    return tuple(str(item).strip() for item in value if str(item).strip())


def _flag(table: dict, key: str, where: str, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise PluginError(f"{where}{key} 必须是 true 或 false")
    return value


def _number(table: dict, key: str, where: str, default: int, low: int, high: int) -> int:
    value = table.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise PluginError(f"{where}{key} 必须是 {low}–{high} 的整数")
    return value


def _tables(table: dict, key: str, where: str) -> list[dict]:
    value = table.get(key, [])
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise PluginError(f"{where}{key} 必须是表格（[[{key}]]）")
    return value


def _check_keys(table: dict, allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise PluginError(f"{where}有无法识别的项：{', '.join(unknown)}")


# ---------- 各部分 ----------

_SOURCE_KEYS = {
    "label", "source_ids", "name_exact", "name_prefix", "aliases", "features", "priority",
    "cn_tags", "excluded_tags", "prefer_translated", "trad_fallback", "simplify_cjk_query",
    "page_based", "chinese_tag_prefixes", "chinese_tag_contains", "code_search", "ranking",
}


def _name_matcher(exact: tuple[str, ...], prefixes: tuple[str, ...]):
    if not exact and not prefixes:
        return None

    def matches(label: str) -> bool:
        return label in exact or any(label.startswith(prefix) for prefix in prefixes)

    return matches


def _chinese_checker(prefixes: tuple[str, ...], contains: tuple[str, ...]):
    if not prefixes and not contains:
        return None

    def check(genres: list[str]) -> bool:
        for genre in genres:
            text = str(genre)
            if any(text.startswith(prefix) for prefix in prefixes) or any(
                word in text for word in contains
            ):
                return True
        return False

    return check


def _parse_ranking(items: list[dict], where: str) -> tuple[FilterPick, ...]:
    picks = []
    for index, item in enumerate(items, 1):
        place = f"{where}ranking 第 {index} 项的"
        _check_keys(item, {"names", "options", "by_range", "ascending"}, place)
        names = _texts(item, "names", place)
        if not names:
            raise PluginError(f"{place}names 不能为空")
        by_range = _flag(item, "by_range", place, False)
        options = _texts(item, "options", place)
        if not by_range and not options:
            raise PluginError(f"{place}需要 options，或者设 by_range = true")
        picks.append(
            FilterPick(
                names=names,
                options=options,
                by_range=by_range,
                ascending=_flag(item, "ascending", place, False),
            )
        )
    return tuple(picks)


def _parse_code_search(value: Any, where: str) -> CodeSearch | None:
    if value is None:
        return None
    place = f"{where}code_search 的"
    if not isinstance(value, dict):
        raise PluginError(f"{where}code_search 必须是表格（[source.code_search]）")
    _check_keys(value, {"prefix", "min_digits", "label", "aliases"}, place)
    prefix = _text(value, "prefix", place, required=True)
    if not re.fullmatch(r"[A-Za-z]{1,8}", prefix):
        raise PluginError(f"{place}prefix 只能是 1–8 个英文字母")
    return CodeSearch(
        prefix=prefix.upper(),
        min_digits=_number(value, "min_digits", place, 5, 3, 12),
        label=_text(value, "label", place),
        aliases=tuple(alias.lower() for alias in _texts(value, "aliases", place)),
    )


def _parse_source(item: dict, index: int, file: str) -> SourceAdapter:
    where = f"第 {index} 个 [[source]] 的"
    _check_keys(item, _SOURCE_KEYS, where)
    source_ids = _texts(item, "source_ids", where, numeric=True)
    if any(not re.fullmatch(r"-?[0-9]+", sid) for sid in source_ids):
        raise PluginError(f"{where}source_ids 只能填 Suwayomi 的数字源 ID")
    name_exact = _texts(item, "name_exact", where)
    name_prefix = _texts(item, "name_prefix", where)
    if not source_ids and not name_exact and not name_prefix:
        raise PluginError(f"{where}至少要填 source_ids、name_exact、name_prefix 中的一项")
    return SourceAdapter(
        label=_text(item, "label", where, required=True),
        source_ids=source_ids,
        name_match=_name_matcher(name_exact, name_prefix),
        aliases=_texts(item, "aliases", where),
        features=_text(item, "features", where),
        ranking=_parse_ranking(_tables(item, "ranking", where), where),
        cn_tags=_texts(item, "cn_tags", where),
        excluded_tags=_texts(item, "excluded_tags", where),
        prefer_translated=_flag(item, "prefer_translated", where, False),
        trad_fallback=_flag(item, "trad_fallback", where, True),
        simplify_cjk_query=_flag(item, "simplify_cjk_query", where, False),
        page_based=_flag(item, "page_based", where, False),
        chinese_check=_chinese_checker(
            _texts(item, "chinese_tag_prefixes", where),
            _texts(item, "chinese_tag_contains", where),
        ),
        code_search=_parse_code_search(item.get("code_search"), where),
        priority=_number(item, "priority", where, 100, 0, 10000),
        plugin=file,
    )


def _parse_toplist(item: dict, index: int, file: str) -> Toplist:
    where = f"第 {index} 个 [[toplist]] 的"
    _check_keys(
        item,
        {"name", "aliases", "description", "source", "lookup", "url_contains", "pattern", "pages", "default_page"},
        where,
    )
    pages = item.get("pages")
    if not isinstance(pages, dict) or not pages:
        raise PluginError(f"{where}pages 必须是「榜单名 = 网址」的表格，且至少一项")
    page_list = []
    for label, url in pages.items():
        try:
            target = urlsplit(url.strip() if isinstance(url, str) else "")
            if target.scheme not in ("http", "https") or not target.hostname or target.username is not None or target.port == 0:
                raise ValueError("Invalid URL")
        except ValueError as exc:
            raise PluginError(f"{where}pages 里「{label}」必须填写有效且不含登录信息的网址") from exc
        label = label.strip()
        if not label or any(name == label for name, _ in page_list):
            raise PluginError(f"{where}pages 的榜单名需非空且唯一")
        page_list.append((label, url.strip()))
    pattern_text = _text(item, "pattern", where, required=True)
    if len(pattern_text) > 2000:
        raise PluginError(f"{where}pattern 不能超过 2000 个字符")
    try:
        pattern = regex.compile(pattern_text, regex.S | regex.VERSION0)
    except (regex.error, RecursionError, OverflowError) as exc:
        raise PluginError(f"{where}pattern 不是有效的正则表达式：{exc}") from exc
    if "id" not in pattern.groupindex:
        raise PluginError(f"{where}pattern 里需要一个命名分组 (?P<id>...)")
    lookup = _text(item, "lookup", where, required=True)
    if "{id}" not in lookup:
        raise PluginError(f"{where}lookup 里需要写 {{id}}，代表条目 ID")
    default_page = _text(item, "default_page", where)
    if default_page and default_page not in dict(page_list):
        raise PluginError(f"{where}default_page 不在 pages 里")
    return Toplist(
        name=_text(item, "name", where, required=True),
        pages=tuple(page_list),
        pattern=pattern,
        source=_text(item, "source", where, required=True),
        lookup=lookup,
        url_contains=_text(item, "url_contains", where),
        aliases=_texts(item, "aliases", where),
        description=_text(item, "description", where),
        default_page=default_page or page_list[0][0],
        plugin=file,
    )


def parse_plugin(text: str, file: str) -> ParsedPlugin:
    try:
        data = tomllib.loads(text.removeprefix("\ufeff"))
    except (tomllib.TOMLDecodeError, RecursionError, ValueError) as exc:
        raise PluginError(f"文件格式不对：{exc}") from exc
    _check_keys(
        data,
        {"name", "version", "description", "api", "tag_keywords", "query_suffixes",
         "chapter_bonus", "tool_notes", "source", "toplist"},
        "",
    )
    api = data.get("api", PLUGIN_API)
    if not isinstance(api, int) or isinstance(api, bool):
        raise PluginError("api 必须是整数")
    if api < 1:
        raise PluginError("api 不能小于 1")
    if api > PLUGIN_API:
        raise PluginError(f"这个插件需要更新的漫画图书馆（插件格式 {api}，当前支持 {PLUGIN_API}）")
    notes_table = data.get("tool_notes", {})
    if not isinstance(notes_table, dict):
        raise PluginError("tool_notes 必须是表格（[tool_notes]）")
    _check_keys(notes_table, set(TOOL_NOTE_KEYS), "tool_notes 里")
    extras = PluginExtras(
        tag_keywords={word.lower() for word in _texts(data, "tag_keywords", "")},
        query_suffixes=list(_texts(data, "query_suffixes", "")),
        chapter_bonus=list(_texts(data, "chapter_bonus", "")),
        tool_notes={
            key: [_text(notes_table, key, "tool_notes 里的")]
            for key in TOOL_NOTE_KEYS
            if _text(notes_table, key, "tool_notes 里的")
        },
    )
    adapters = [
        _parse_source(item, index, file)
        for index, item in enumerate(_tables(data, "source", ""), 1)
    ]
    extras.toplists = [
        _parse_toplist(item, index, file)
        for index, item in enumerate(_tables(data, "toplist", ""), 1)
    ]
    if not any((adapters, extras.toplists, extras.tag_keywords, extras.tool_notes,
                extras.query_suffixes, extras.chapter_bonus)):
        raise PluginError("插件里没有任何内容")
    source_ids = [sid for adapter in adapters for sid in adapter.source_ids]
    if len(set(source_ids)) != len(source_ids):
        raise PluginError("同一个插件内的 source_ids 不能重复")
    return ParsedPlugin(
        name=_text(data, "name", "", default=Path(file).stem),
        version=_text(data, "version", ""),
        description=_text(data, "description", ""),
        adapters=adapters,
        extras=extras,
    )


def merge_extras(parts: list[PluginExtras]) -> PluginExtras:
    merged = PluginExtras()
    for part in parts:
        merged.tag_keywords |= part.tag_keywords
        merged.query_suffixes += [s for s in part.query_suffixes if s not in merged.query_suffixes]
        merged.chapter_bonus += [s for s in part.chapter_bonus if s not in merged.chapter_bonus]
        for key, notes in part.tool_notes.items():
            merged.tool_notes.setdefault(key, []).extend(notes)
        merged.toplists += part.toplists
    return merged


def load_plugins(
    folder: Path, disabled: set[str]
) -> tuple[list[SourceAdapter], PluginExtras, list[PluginInfo]]:
    """读取文件夹里的全部插件。按文件名顺序读取，同一个漫画源 ID 以先读到的为准。"""
    adapters: list[SourceAdapter] = []
    extras: list[PluginExtras] = []
    infos: list[PluginInfo] = []
    claimed: dict[str, str] = {}
    if not folder.is_dir():
        return adapters, merge_extras(extras), infos
    for path in sorted(folder.glob("*.toml"), key=lambda p: p.name.lower()):
        info = PluginInfo(file=path.name, enabled=path.name not in disabled)
        infos.append(info)
        try:
            if not valid_file_name(path.name) or path.is_symlink() or not path.is_file():
                raise PluginError("插件必须是有效文件名的普通 .toml 文件")
            with path.open("rb") as stream:
                raw = stream.read(PLUGIN_MAX_BYTES + 1)
            if len(raw) > PLUGIN_MAX_BYTES:
                raise PluginError(f"文件超过 {PLUGIN_MAX_BYTES // 1024} KB")
            parsed = parse_plugin(raw.decode("utf-8-sig"), path.name)
        except (PluginError, OSError, UnicodeDecodeError) as exc:
            info.error = str(exc)[:300]
            continue
        info.name, info.version, info.description = parsed.name, parsed.version, parsed.description
        info.sources = [adapter.label for adapter in parsed.adapters]
        info.toplists = [toplist.name for toplist in parsed.extras.toplists]
        if not info.enabled:
            continue
        clash = next(
            (
                (sid, claimed[sid])
                for adapter in parsed.adapters
                for sid in adapter.source_ids
                if sid in claimed
            ),
            None,
        )
        if clash:
            info.error = f"源 ID {clash[0]} 已由 {clash[1]} 提供，这个插件没有生效"
            continue
        for adapter in parsed.adapters:
            for sid in adapter.source_ids:
                claimed[sid] = path.name
        adapters += parsed.adapters
        extras.append(parsed.extras)
    return adapters, merge_extras(extras), infos
