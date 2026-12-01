import asyncio
import base64
import hashlib
import html
import inspect
import io
import ipaddress
import json
import math
import random
import re
import shutil
import socket
import threading
import time
import unicodedata
import urllib.parse
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import AsyncExitStack, ExitStack, contextmanager
from functools import wraps
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from uuid import uuid4
from weakref import WeakValueDictionary

import httpx
from PIL import Image as PILImage
from pydantic import Field
from pydantic.dataclasses import dataclass as pydantic_dataclass

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageEventResult
from astrbot.api.message_components import File as AstrFile
from astrbot.api.message_components import Image, Node, Nodes, Plain
from astrbot.api.star import Context, Star, StarTools
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import FunctionTool, ToolExecResult
from astrbot.core.astr_agent_context import AstrAgentContext

from .comic_cards import (
    CHAPTER_CONTINUATION_PAGE_SIZE,
    CHAPTER_FIRST_PAGE_SIZE,
    PAPER,
    RED,
    WORKS_PER_CARD,
    render_chapter_cards,
    render_collection_cards,
    render_search_cards,
    render_subscription_notice,
)
from .source_adapters import (
    CN_TAG_TOKENS,
    PluginExtras,
    SourceAdapter,
    Toplist,
    adapter_by_id,
    adapter_by_label,
    current_adapters,
    current_extras,
    install,
    read_page_count,
    resolve_filters,
)
from .source_plugins import (
    PLUGIN_MAX_BYTES,
    PluginError,
    load_plugins,
    parse_plugin,
    valid_file_name,
)
from .state_store import read_json_object, write_json_object
from .suwayomi_client import ConnectionSettings, SuwayomiClient

try:
    from quart import request
except Exception:
    request = None

_PLUGIN_NAME = "astrbot_plugin_manga_library"
PAGE_API_PREFIX = f"/{_PLUGIN_NAME}/page"
_plugin_context: Context | None = None
_plugin_config: Any = None
_dashboard_settings: dict[str, Any] = {}
_dashboard_lock = threading.RLock()

_client: SuwayomiClient | None = None
_state_lock = threading.RLock()


# 每个会话最近的搜索结果与章节列表，供 suwayomi_download 按编号解析。
_recent_search_results: dict[str, list[dict]] = {}
_recent_chapters: dict[str, dict] = {}
_pending_jobs: dict[str, dict] = {}
_reading_sessions: dict[str, dict] = {}
_subscription_lock = threading.RLock()
_subscription_check_locks: WeakValueDictionary[tuple[str, str, str], asyncio.Lock] = (
    WeakValueDictionary()
)
_search_state_lock = threading.Lock()
_subscription_task: asyncio.Task | None = None
# 管理面板：订阅检查状态（内存）与“立即检查”唤醒。
_subscription_wakeup: asyncio.Event | None = None
_subscription_loop_ref: asyncio.AbstractEventLoop | None = None
_subscription_status: dict[str, Any] = {
    "running": False,
    "queued": False,
    "last_started": None,
    "last_finished": None,
    "next_at": None,
    "checked": 0,
    "pushed": 0,
    "pending": 0,
    "error": "",
    "progress": None,
    "quiet_until": None,
    "manual": False,
}
_PUSH_LOG_MAX = 20
# 检查或推送失败的订阅（内存），成功一次后移除。
_subscription_failures: dict[str, dict[str, Any]] = {}
_SUBSCRIPTION_FAILURES_MAX = 50
_subscription_checkpoints: dict[str, dict] = {}
_saved_subscription_checkpoints: set[str] = set()

# 标签抓取池：每个“源/标签”最多保留 3 个池，跨会话按 LRU 淘汰。
_TAG_POOL_PAGES = 5
_TAG_POOL_MAX = 3

# 画师抓取池：与标签池分开存储，顺序取批、中文优先，最多保留 3 个。
_ARTIST_POOL_PAGES = 5
_ARTIST_POOL_MAX = 3

# manga id -> 章节列表缓存，避免同一部漫画反复 fetch。
_CHAPTER_CACHE_TTL = 300
_chapter_cache: dict[int, tuple[float, dict]] = {}
_cache_lock = threading.Lock()
_cache_generation = 0
_sources_cache: dict[str, Any] = {"ts": None, "list": []}

# 热榜统一入口：日榜=过去24小时/今天，周榜=过去7天/这周，月榜=过去30天/本月。
_RANGE_VALUES = {"day": 1, "week": 2, "month": 3}
_RANGE_ALIASES = {
    "day": ("日", "日榜", "今天", "今日", "过去24小时", "24小时"),
    "week": ("周", "周榜", "这周", "本周", "过去7天", "7天"),
    "month": ("月", "月榜", "本月", "过去30天", "30天"),
}

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36 Edg/151.0.0.0"
)

_CHAPTER_PAGES_PER_MESSAGE = 2
_SYNOPSIS_MAX_CHARS = 150
_UPDATE_CARD_MAX_CHAPTERS = 24
_TAG_SUBSCRIPTION_BATCH_SIZE = 10

_STATUS_EMOJI = {
    "ONGOING": "连载中",
    "COMPLETED": "已完结",
    "LICENSED": "已授权",
    "PUBLISHING_FINISHED": "已完结",
    "CANCELLED": "已停刊",
    "ON_HIATUS": "休刊中",
    "UNKNOWN": "未知",
}

_HTML_TAG_RE = re.compile(r"<[^>]*>")
_BLOCK_TAG_RE = re.compile(
    r"<\s*(?:br|/?p|/?div|/?li|/?section|/?article|/?h[1-6]|/?ul|/?ol|/?blockquote)\b[^>]*>",
    re.IGNORECASE,
)
_SCRIPT_STYLE_RE = re.compile(
    r"<\s*(script|style)\b[^>]*>.{0,4096}?<\s*/\s*\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_PLACEHOLDER_DESC_RE = re.compile(
    r"^\s*(?:叙述|简介|描述|剧情|剧情简介|概要|Synopsis|Description)\s*[:：]\s*$",
    re.IGNORECASE,
)


def _directory_status_text(status: Any) -> str:
    """卡片上的作品状态：已知状态转中文，未知或无法识别时不显示。"""
    key = str(status or "").upper()
    return _status_text(key) if key in _STATUS_EMOJI and key != "UNKNOWN" else ""


def _status_text(status: str) -> str:
    return _STATUS_EMOJI.get(status or "UNKNOWN", "未知")


def _cfg(key: str, default: Any) -> Any:
    settings = _dashboard_settings
    if key in settings:
        return settings[key]
    cfg = _plugin_config
    if cfg is None:
        return default
    if isinstance(cfg, dict):
        return cfg.get(key, default)
    return getattr(cfg, key, default) or default


def _cfg_bool(key: str, default: bool) -> bool:
    value = _cfg(key, default)
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _seen_ids_max() -> int:
    try:
        return max(100, int(_cfg("seen_ids_max", 3000) or 3000))
    except (TypeError, ValueError):
        return 3000


def _card_color(value: Any, default: str) -> str:
    v = str(value or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", v):
        return v
    return default


def _badge_color() -> str:
    return _card_color(_cfg("card_badge_color", PAPER), PAPER)


def _badge_text_color() -> str:
    return _card_color(_cfg("card_badge_text_color", RED), RED)


_CARD_STYLE_NAMES = {"古典": "classic", "橱窗": "showcase", "classic": "classic", "showcase": "showcase"}
_COVER_MODE_NAMES = {
    "原色": "original",
    "柔和": "soft",
    "墨印": "ink",
    "隐去": "hidden",
    "original": "original",
    "soft": "soft",
    "ink": "ink",
    "hidden": "hidden",
}


def _is_group_session(session: str | None) -> bool:
    parts = str(session or "").split(":")
    return len(parts) >= 3 and bool(re.search(r"group|guild|channel", parts[1], re.I))


def _card_options(session: str | None = None, style: Any = None, cover_mode: Any = None) -> dict[str, str]:
    """卡片样式与封面处理；群聊且开启“群聊隐去封面”时一律隐去封面。"""
    style_name = _CARD_STYLE_NAMES.get(str(style or _cfg("card_style", "古典") or "").strip(), "classic")
    mode = _COVER_MODE_NAMES.get(str(cover_mode or _cfg("card_cover_mode", "原色") or "").strip(), "original")
    if (
        session
        and _is_group_session(session)
        and _cfg_bool(
            "card_hide_cover_in_group", _CONF_DEFAULTS["card_hide_cover_in_group"]
        )
    ):
        mode = "hidden"
    return {"style": style_name, "cover_mode": mode}


def _data_dir() -> Path:
    d = StarTools.get_data_dir(_PLUGIN_NAME)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _downloads_dir() -> Path:
    d = _data_dir() / "downloads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _state_path() -> Path:
    return _data_dir() / "state.json"


def _read_state() -> dict:
    with _state_lock:
        return read_json_object(_state_path())


def _write_state(patch: dict) -> None:
    with _state_lock:
        state = _read_state()
        state.update(patch)
        write_json_object(_state_path(), state)


_CONFIG_SCHEMA = read_json_object(
    Path(__file__).with_name("_conf_schema.json"), encoding="utf-8-sig"
)
_CONF_DEFAULTS = {key: field["default"] for key, field in _CONFIG_SCHEMA.items()}
_DASHBOARD_SECRET_KEYS = frozenset({"suwayomi_auth_password", "suwayomi_auth_token"})
_DASHBOARD_CONNECTION_KEYS = _DASHBOARD_SECRET_KEYS | {
    "suwayomi_url", "suwayomi_auth_mode", "suwayomi_auth_username"
}


def _result_cards_enabled() -> bool:
    return _cfg_bool("result_cards_enabled", _CONF_DEFAULTS["result_cards_enabled"])


def _load_dashboard_settings() -> None:
    global _dashboard_settings
    state = _read_state()
    stored = state.get("dashboard_settings")
    if isinstance(stored, dict):
        _dashboard_settings = dict(stored)
    else:
        _dashboard_settings = {}


def _coerce_dashboard_value(key: str, value: Any) -> Any:
    field_type = _CONFIG_SCHEMA[key]["type"]
    if field_type == "bool":
        if isinstance(value, bool):
            return value
        return str(value or "").strip().lower() in ("1", "true", "yes", "on")
    if field_type == "int":
        try:
            number = int(value)
        except (TypeError, ValueError, OverflowError):
            return _CONF_DEFAULTS[key]
        return max(1, min(20, number)) if key == "read_batch_pages" else number
    if field_type == "string":
        text = str(value or "")
        return text if key in _DASHBOARD_SECRET_KEYS else text.strip()
    if field_type == "text":
        return str(value or "").strip()
    return value


def _dashboard_snapshot() -> dict[str, Any]:
    snap = {}
    for key, default in _CONF_DEFAULTS.items():
        value = _cfg(key, default)
        if key in _DASHBOARD_SECRET_KEYS:
            snap[key] = ""
            snap[f"{key}_set"] = bool(value)
        else:
            snap[key] = value
    return snap


def _plugin_config_file() -> Path:
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path

        base = Path(get_astrbot_data_path())
    except Exception:
        base = _data_dir().parent.parent
    return base / "config" / f"{_PLUGIN_NAME}_config.json"


def _sync_dashboard_to_plugin_config(cleaned: dict) -> int:
    """把面板保存的值同步写回 AstrBot 插件配置，让配置页与面板保持一致。"""
    if not cleaned:
        return 0
    saved = 0
    path = _plugin_config_file()
    try:
        if not path.exists():
            return 0
        data = read_json_object(path, encoding="utf-8-sig")
        data.update(cleaned)
        saved = len(cleaned)
        write_json_object(path, data, encoding="utf-8-sig")
    except Exception as exc:
        logger.warning("suwayomi: 同步面板配置到插件配置失败: %s", exc)
        return 0
    cfg = _plugin_config
    if isinstance(cfg, dict):
        for key, value in cleaned.items():
            cfg[key] = value
    elif cfg is not None:
        try:
            for key, value in cleaned.items():
                setattr(cfg, key, value)
        except Exception:
            pass
    return saved


def _restore_plugin_config_defaults() -> int:
    """把面板管理范围内的插件配置键恢复为默认值（认证密钥除外），并同步内存。"""
    path = _plugin_config_file()
    restored = 0
    try:
        data = read_json_object(path, encoding="utf-8-sig")
        for key, default in _CONF_DEFAULTS.items():
            if key in _DASHBOARD_SECRET_KEYS:
                continue
            data[key] = default
            restored += 1
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json_object(path, data, encoding="utf-8-sig")
    except Exception as exc:
        logger.warning("suwayomi: 恢复默认设置失败: %s", exc)
        return 0
    cfg = _plugin_config
    if isinstance(cfg, dict):
        for key, default in _CONF_DEFAULTS.items():
            if key not in _DASHBOARD_SECRET_KEYS:
                cfg[key] = default
    elif cfg is not None:
        try:
            for key, default in _CONF_DEFAULTS.items():
                if key not in _DASHBOARD_SECRET_KEYS:
                    setattr(cfg, key, default)
        except Exception:
            pass
    return restored


def _dashboard_save_settings(updates: dict, action: str = "") -> tuple[bool, str]:
    global _cache_generation, _dashboard_settings
    with _dashboard_lock:
        previous_connection = _connection_settings()
        if action in ("reset", "reset_defaults"):
            state_patch = {"dashboard_settings": {}}
            if action == "reset_defaults":
                state_patch["default_source"] = None
            _write_state(state_patch)
            _dashboard_settings = {}
            if action == "reset_defaults":
                restored = _restore_plugin_config_defaults()
                message = (
                    f"已恢复默认设置（同步插件配置 {restored} 项；认证密钥保持不变）。"
                )
            else:
                message = "已清除管理面板保存的全部配置覆盖。"
        else:
            if not isinstance(updates, dict):
                return False, "设置格式不正确。"
            cleaned = {
                key: _coerce_dashboard_value(key, value)
                for key, value in updates.items()
                if key in _CONF_DEFAULTS
                and (key not in _DASHBOARD_SECRET_KEYS or str(value or "") != "")
            }
            if not cleaned:
                return False, "没有可保存的配置项。"
            if "card_style" in cleaned and cleaned["card_style"] not in _CARD_STYLE_NAMES:
                return False, "无法识别卡片样式。"
            if "card_cover_mode" in cleaned and cleaned["card_cover_mode"] not in _COVER_MODE_NAMES:
                return False, "无法识别封面处理方式。"
            if "subscription_quiet_hours" in cleaned:
                quiet_text = str(cleaned["subscription_quiet_hours"] or "").strip()
                if quiet_text:
                    window = _parse_quiet_hours(quiet_text)
                    if window is None:
                        return False, "免打扰时段的格式应为 23:00-08:00，开始和结束不能相同；留空表示不启用。"
                    start, end = window
                    quiet_text = f"{start // 60:02d}:{start % 60:02d}-{end // 60:02d}:{end % 60:02d}"
                cleaned["subscription_quiet_hours"] = quiet_text
            if _DASHBOARD_CONNECTION_KEYS.intersection(cleaned):
                base_url = cleaned.get(
                    "suwayomi_url", previous_connection.base_url
                ).rstrip("/")
                mode = cleaned.get(
                    "suwayomi_auth_mode", previous_connection.auth_mode
                ).lower()
                username = cleaned.get(
                    "suwayomi_auth_username", previous_connection.username
                )
                try:
                    next_url = httpx.URL(base_url)
                except httpx.InvalidURL:
                    next_url = httpx.URL()
                if next_url.scheme not in ("http", "https") or not next_url.host:
                    return False, "请填写有效的 Suwayomi 服务地址。"
                if mode not in ("none", "basic", "jwt"):
                    return False, "无法识别 Suwayomi 认证方式。"
                try:
                    same_address = next_url == httpx.URL(previous_connection.base_url)
                except httpx.InvalidURL:
                    same_address = False
                if not same_address or (mode, username) != (
                    previous_connection.auth_mode,
                    previous_connection.username,
                ):
                    password = cleaned.get("suwayomi_auth_password", "")
                    token = cleaned.get("suwayomi_auth_token", "").strip()
                    if mode == "basic" and not (username and password):
                        return False, "连接信息已更改，请填写当前 Suwayomi 的用户名和密码后再保存。"
                    if mode == "jwt" and not (token or (username and password)):
                        return False, "连接信息已更改，请填写当前 Suwayomi 的 Token，或用户名和密码后再保存。"
                    cleaned.update(
                        suwayomi_auth_password=password, suwayomi_auth_token=token
                    )
            settings = {**_dashboard_settings, **cleaned}
            state_patch = {"dashboard_settings": settings}
            if "default_source" in cleaned:
                state_patch["default_source"] = None
            _write_state(state_patch)
            _dashboard_settings = settings
            synced = _sync_dashboard_to_plugin_config(cleaned)
            message = (
                f"已保存 {len(cleaned)} 项面板配置并同步到插件配置（{synced} 项）。"
            )
        if previous_connection != _connection_settings():
            with _cache_lock:
                _chapter_cache.clear()
                _sources_cache["ts"] = None
                _server_info_cache.update(at=0.0, data=None, connection=None)
                _cache_generation += 1
        return True, message


def _dashboard_source_entry(source: dict, library_by_source: dict[str, int] | None) -> dict:
    sid = str(source["id"])
    label = _source_label(source)
    adapter = _adapter_for_source(source)
    feature = adapter.features if adapter else ""
    ranking = _ranking_status.get(sid)
    return {
        "id": sid,
        "label": label,
        "lang": str(source.get("lang") or ""),
        "adapted": bool(feature),
        "features": feature,
        # 最近一次热榜是否认出了日/周/月榜单筛选；还没查过热榜时为 None。
        "ranking": None if ranking is None else ranking["ok"],
        "ranking_note": ranking["filters"] if ranking else "",
        "library": library_by_source.get(sid, 0) if library_by_source is not None else None,
    }


def _dashboard_search_memory() -> dict[str, Any]:
    """「换一批」查重记录的用量：标签搜索共用一份，画师搜索每位画师各一份。"""
    state = _read_state()
    tag_seen = state.get("seen_ids")
    tag_pools = state.get("tag_pools")
    artist_seen = state.get("artist_seen_ids")
    artist_sizes = (
        [len(ids) for ids in artist_seen.values() if isinstance(ids, list)]
        if isinstance(artist_seen, dict)
        else []
    )
    return {
        "cap": _seen_ids_max(),
        "tag_seen": len(tag_seen) if isinstance(tag_seen, list) else 0,
        "tag_pools": len(tag_pools) if isinstance(tag_pools, dict) else 0,
        "artist_pools": len(artist_sizes),
        "artist_seen": sum(artist_sizes),
        "artist_seen_max": max(artist_sizes, default=0),
    }


def _dashboard_clear_search_memory() -> tuple[bool, str]:
    """清空标签与画师搜索的查重记录和候选池；订阅自己的已见记录不受影响。"""
    with _search_state_lock, _state_lock:
        memory = _dashboard_search_memory()
        if not any(memory[key] for key in ("tag_seen", "tag_pools", "artist_pools", "artist_seen")):
            return True, "查重记录本来就是空的。"
        _write_state(
            {"tag_pools": {}, "seen_ids": [], "artist_pools": {}, "artist_seen_ids": {}}
        )
    return True, "已清空查重记录，下次「换一批」会从头开始。"


def _connection_error_text(exc: BaseException) -> str:
    """把常见的网络异常翻成看得懂的中文，原始信息附在后面。"""
    raw = str(exc).strip() or exc.__class__.__name__
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403):
            return f"服务器拒绝了认证（HTTP {code}）"
        if code == 404:
            return "地址能访问，但找不到 /api/graphql（HTTP 404）"
        return f"服务器返回 HTTP {code}"
    if isinstance(exc, httpx.ConnectTimeout):
        return "连接超时，服务器没有响应"
    if isinstance(exc, (httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout, TimeoutError)):
        return "请求超时"
    if isinstance(exc, httpx.ConnectError):
        lowered = raw.lower()
        if "ssl" in lowered or "certificate" in lowered:
            return f"SSL 握手失败：{raw[:100]}"
        if "refused" in lowered or "10061" in lowered or "errno 111" in lowered:
            return "连接被拒绝，端口上没有服务在监听"
        if "name" in lowered or "resolve" in lowered or "getaddrinfo" in lowered or "11001" in lowered:
            return "域名解析失败，找不到这个主机"
        return f"无法连接：{raw[:100]}"
    if isinstance(exc, json.JSONDecodeError) or "Expecting value" in raw:
        return "返回的不是 JSON，这个地址可能不是 Suwayomi"
    return raw[:160]


def _connection_hint(url: str, error: str, auth_mode: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if "拒绝了认证" in error:
        if auth_mode == "none":
            return "Suwayomi 开启了认证，请把认证方式改成 basic 或 jwt 并填上账号。"
        return "检查用户名、密码或 Token 是否正确；jwt 模式下 Token 留空会用账号密码自动登录。"
    if "连接被拒绝" in error or "超时" in error:
        if host in ("127.0.0.1", "localhost", "::1"):
            return "AstrBot 在 Docker 里运行时，127.0.0.1 指的是容器自己，请改用宿主机 IP 或 Suwayomi 的容器服务名。"
        return "确认 Suwayomi 已启动，端口正确，且 AstrBot 所在的网络能访问到它。"
    if "域名解析" in error:
        return "检查主机名拼写；Docker 里请填同一网络内的服务名。"
    if "SSL" in error:
        return "如果 Suwayomi 没有配置 HTTPS，请把地址改成 http://。"
    if "404" in error or "不是 JSON" in error:
        return "地址只填到端口即可，例如 http://127.0.0.1:4567，不要带 /api 等路径。"
    return ""


def _dashboard_test_connection(payload: Any) -> dict[str, Any]:
    """用面板里正在填写的值测试连接，同一地址和账号才复用已保存的认证。"""
    payload = payload if isinstance(payload, dict) else {}
    saved = _connection_settings()
    url = str(payload.get("suwayomi_url") or "").strip().rstrip("/") or saved.base_url
    mode = str(payload.get("suwayomi_auth_mode") or saved.auth_mode or "none").strip().lower()
    try:
        timeout = max(3, min(int(payload.get("request_timeout") or _request_timeout()), 20))
    except (TypeError, ValueError):
        timeout = 10
    steps: list[dict[str, Any]] = []

    def step(key: str, label: str, ok: bool, started: float, detail: str = "", hint: str = "") -> bool:
        steps.append({
            "key": key, "label": label, "ok": ok,
            "ms": round((time.monotonic() - started) * 1000),
            "detail": detail, "hint": hint,
        })
        return ok

    def skip(*rest: tuple[str, str]) -> None:
        for key, label in rest:
            steps.append({"key": key, "label": label, "ok": None, "ms": None, "detail": "前一步未通过，跳过", "hint": ""})

    later = [("auth", "登录认证"), ("graphql", "GraphQL 接口"), ("sources", "漫画源")]
    started = time.monotonic()
    try:
        target = httpx.URL(url)
    except httpx.InvalidURL:
        target = httpx.URL()
    if target.scheme not in ("http", "https") or not target.host:
        step("address", "服务地址", False, started, "地址格式不对", "请填写完整地址，例如 http://127.0.0.1:4567。")
        skip(*later)
        return {"passed": False, "steps": steps, "url": url}
    try:
        same_endpoint = target == httpx.URL(saved.base_url) and mode == saved.auth_mode
    except httpx.InvalidURL:
        same_endpoint = False
    username = str(
        payload.get("suwayomi_auth_username", saved.username if same_endpoint else "") or ""
    ).strip()
    reuse_auth = same_endpoint and username == saved.username
    new_password = str(payload.get("suwayomi_auth_password") or "")
    token = str(payload.get("suwayomi_auth_token") or "").strip()
    password = new_password or (saved.password if reuse_auth and not token else "")
    if reuse_auth and not token and not new_password:
        token = saved.token
    settings = ConnectionSettings(url, mode, username, password, token)
    if target.path not in ("", "/"):
        hint_path = "地址只填到端口即可，不要带路径。"
    else:
        hint_path = ""
    client = SuwayomiClient(_UA, follow_redirects=False)
    try:
        try:
            response = client._http.get(url, timeout=timeout)
            step("address", "服务地址", True, started, f"已连上（HTTP {response.status_code}）", hint_path)
        except Exception as exc:
            error = _connection_error_text(exc)
            step("address", "服务地址", False, started, error, _connection_hint(url, error, mode))
            skip(*later)
            return {"passed": False, "steps": steps, "url": url}

        started = time.monotonic()
        if mode == "basic" and (not username or (not reuse_auth and not password)):
            step("auth", "登录认证", False, started, "需要 Basic 登录凭据", "填写当前服务的 Suwayomi 用户名和密码。")
            skip(*later[1:])
            return {"passed": False, "steps": steps, "url": url}
        if mode == "jwt" and not (token or (username and password)):
            step("auth", "登录认证", False, started, "需要 JWT 登录凭据", "填写当前服务的 Token，或填写用户名和密码自动登录。")
            skip(*later[1:])
            return {"passed": False, "steps": steps, "url": url}
        try:
            data = client.graphql(settings, "query { aboutServer { name version buildType } }", {}, timeout)
        except Exception as exc:
            error = _connection_error_text(exc)
            if "认证" in error or "JWT" in str(exc) or "login" in str(exc).lower() or "unauthorized" in str(exc).lower():
                step("auth", "登录认证", False, started, error, _connection_hint(url, "拒绝了认证", mode))
                skip(*later[1:])
            else:
                step("auth", "登录认证", True, started, "未被拒绝" if mode != "none" else "未启用认证")
                step("graphql", "GraphQL 接口", False, started, error, _connection_hint(url, error, mode))
                skip(*later[2:])
            return {"passed": False, "steps": steps, "url": url}
        auth_text = {"none": "未启用认证", "basic": f"Basic 认证通过（{username}）", "jwt": "JWT 认证通过"}.get(mode, "通过")
        step("auth", "登录认证", True, started, auth_text)
        about = ((data.get("data") or {}).get("aboutServer")) or {}
        step("graphql", "GraphQL 接口", True, started,
             " ".join(str(about.get(k) or "") for k in ("name", "version", "buildType")).strip() or "可以使用")

        started = time.monotonic()
        try:
            data = client.graphql(settings, "query { sources { nodes { id } } }", {}, timeout)
            count = len(((data.get("data") or {}).get("sources") or {}).get("nodes") or [])
            step("sources", "漫画源", count > 0, started,
                 f"读到 {count} 个漫画源" if count else "没有可用的漫画源",
                 "" if count else "在 Suwayomi 里安装漫画源扩展后再试。")
        except Exception as exc:
            step("sources", "漫画源", False, started, _connection_error_text(exc))
    finally:
        client.close()
    current = reuse_auth and password == saved.password and token == saved.token
    return {"passed": all(s["ok"] for s in steps), "steps": steps, "url": url, "saved": current}


_server_info_cache: dict[str, Any] = {"at": 0.0, "data": None, "connection": None}


def _version_tuple(text: str) -> tuple[int, ...]:
    numbers = re.findall(r"\d+", str(text or ""))
    return tuple(int(n) for n in numbers[:4])


def _dashboard_server_info(refresh: bool = False) -> dict[str, Any]:
    """Suwayomi 版本、可用更新与扩展更新。各项分开查询，一项失败不影响其他项。"""
    with _dashboard_lock, _cache_lock:
        connection = _connection_settings()
        generation = _cache_generation
        if (
            not refresh
            and _server_info_cache["data"]
            and _server_info_cache["connection"] == connection
            and time.monotonic() - _server_info_cache["at"] < 600
        ):
            return {**_server_info_cache["data"], "cached": True}
    info: dict[str, Any] = {"checked_at": time.time(), "errors": {}}
    try:
        about_response = _gql(
            "query { aboutServer { name version buildType buildTime github } }",
            timeout=15,
            connection=connection,
        )
        about = (about_response.get("data") or {}).get("aboutServer") or {}
        build_time = about.get("buildTime")
        try:
            build_time = float(build_time) / (1000 if float(build_time) > 1e11 else 1)
        except (TypeError, ValueError):
            build_time = None
        info["about"] = {
            "name": str(about.get("name") or "Suwayomi"),
            "version": str(about.get("version") or ""),
            "build_type": str(about.get("buildType") or ""),
            "build_time": build_time,
            "github": str(about.get("github") or ""),
        }
    except Exception as exc:
        info["errors"]["about"] = _connection_error_text(exc)
    try:
        update_response = _gql(
            "query { checkForServerUpdates { channel tag url } }",
            timeout=20,
            connection=connection,
        )
        updates = (update_response.get("data") or {}).get("checkForServerUpdates") or []
        current = info.get("about", {})
        rows = []
        for item in updates if isinstance(updates, list) else []:
            tag = str(item.get("tag") or "")
            channel = str(item.get("channel") or "")
            same_channel = not current.get("build_type") or channel.lower() == current["build_type"].lower()
            newer = bool(current.get("version")) and same_channel and _version_tuple(tag) > _version_tuple(current["version"])
            rows.append({"channel": channel, "tag": tag, "url": str(item.get("url") or ""), "newer": newer})
        info["updates"] = rows
    except Exception as exc:
        info["errors"]["updates"] = _connection_error_text(exc)
    try:
        nodes = (
            (_gql(
                "query { extensions(condition: { isInstalled: true }) "
                "{ nodes { pkgName name versionName lang hasUpdate isObsolete } } }",
                timeout=15,
                connection=connection,
            ).get("data") or {}).get("extensions") or {}
        ).get("nodes") or []
        info["extensions"] = {
            "installed": len(nodes),
            "updates": [
                {"name": str(n.get("name") or n.get("pkgName") or ""), "version": str(n.get("versionName") or ""), "lang": str(n.get("lang") or "")}
                for n in nodes if n.get("hasUpdate")
            ],
            "obsolete": [str(n.get("name") or n.get("pkgName") or "") for n in nodes if n.get("isObsolete")],
        }
    except Exception as exc:
        info["errors"]["extensions"] = _connection_error_text(exc)
    with _dashboard_lock, _cache_lock:
        if generation != _cache_generation or _connection_settings() != connection:
            raise RuntimeError("Suwayomi 连接已更改，请重新检查服务器信息。")
        if "about" in info:
            _server_info_cache.update(at=time.monotonic(), data=info, connection=connection)
    return {**info, "cached": False}


_CACHE_KINDS = {
    "read": ("阅读页面", "在线阅读时临时下载的页面图片"),
    "downloads": ("下载临时文件", "生成 PDF、ZIP 时的中间文件"),
    "thumbs": ("缩略图", "发送文字搜索结果时临时取的封面"),
    "covers": ("样张封面", "管理面板卡片预览用的封面缓存"),
}
_CACHE_MIN_AGE = 30 * 60
_TRANSFER_CACHE_KINDS = {"read", "downloads"}
_transfer_cache_lock = threading.Lock()
_active_transfers = 0


def _protect_transfer_cache(operation):
    @contextmanager
    def using_transfer_cache():
        global _active_transfers
        with _transfer_cache_lock:
            _active_transfers += 1
        try:
            yield
        finally:
            with _transfer_cache_lock:
                _active_transfers -= 1

    if inspect.iscoroutinefunction(operation):
        @wraps(operation)
        async def protected(*args, **kwargs):
            with using_transfer_cache():
                return await operation(*args, **kwargs)
    else:
        @wraps(operation)
        def protected(*args, **kwargs):
            with using_transfer_cache():
                return operation(*args, **kwargs)
    return protected


def _dir_usage(folder: Path, min_age: float = 0) -> tuple[int, int, int, int]:
    """返回 (总字节, 总文件数, 可清理字节, 可清理文件数)。"""
    total = count = free = free_count = 0
    cutoff = time.time() - min_age
    if not folder.is_dir():
        return 0, 0, 0, 0
    for path in folder.rglob("*"):
        try:
            if not path.is_file():
                continue
            stat = path.stat()
        except OSError:
            continue
        total += stat.st_size
        count += 1
        if stat.st_mtime <= cutoff:
            free += stat.st_size
            free_count += 1
    return total, count, free, free_count


def _dashboard_cache_stats() -> list[dict[str, Any]]:
    rows = []
    for kind, (label, note) in _CACHE_KINDS.items():
        min_age = 0 if kind == "covers" else _CACHE_MIN_AGE
        total, count, free, free_count = _dir_usage(_data_dir() / kind, min_age)
        with _transfer_cache_lock:
            in_use = kind in _TRANSFER_CACHE_KINDS and _active_transfers > 0
        rows.append({
            "kind": kind, "label": label, "note": note, "bytes": total, "files": count,
            "clearable_bytes": 0 if in_use else free,
            "clearable_files": 0 if in_use else free_count,
            "in_use": in_use,
        })
    return rows


def _dashboard_clear_cache(payload: Any) -> tuple[bool, str]:
    kind = str((payload or {}).get("kind") or "") if isinstance(payload, dict) else ""
    if kind not in _CACHE_KINDS:
        return False, "无法识别要清理的缓存。"
    protected = kind in _TRANSFER_CACHE_KINDS
    with _transfer_cache_lock:
        if protected and _active_transfers:
            return False, "阅读或下载任务正在使用临时文件，请等任务结束后再清理。"
    root = (_data_dir() / kind).resolve()
    if not root.is_dir():
        return True, "这里本来就是空的。"
    cutoff = time.time() - (0 if kind == "covers" else _CACHE_MIN_AGE)
    removed = freed = 0
    interrupted = False
    for path in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        try:
            resolved = path.resolve()
            if root not in resolved.parents:
                continue
            with _transfer_cache_lock:
                if protected and _active_transfers:
                    interrupted = True
                    break
                if path.is_file() or path.is_symlink():
                    stat = path.lstat()
                    if stat.st_mtime > cutoff:
                        continue
                    path.unlink()
                    removed += 1
                    freed += stat.st_size
                elif path.is_dir() and not any(path.iterdir()):
                    path.rmdir()
        except OSError:
            continue
    if kind == "covers":
        _preview_cover_misses.clear()
    label = _CACHE_KINDS[kind][0]
    if interrupted:
        return False, f"有新的阅读或下载任务，已停止清理。本次已清理 {removed} 个文件。"
    if not removed:
        return True, f"{label}没有可以清理的文件。"
    return True, f"已清理{label} {removed} 个文件，释放 {_human_size(freed)}。"


def _human_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


_SEARCH_LOG_MAX = 20


def _record_search(
    session: str,
    query: str,
    meta: dict,
    source_name: str,
    range_label: str,
    results: list[dict],
    error: str = "",
) -> None:
    """记一条聊天里的检索，供管理面板「近期检索」查看；保存在插件状态文件里。"""
    meta = meta if isinstance(meta, dict) else {}
    kind = str(meta.get("kind") or "title")
    batch = ""
    if kind in ("tag", "artist") and not error:
        batch = "已翻完" if meta.get("exhausted") else "第一批" if meta.get("is_new") else "换一批"
    sources = list(dict.fromkeys(str(r.get("source_label") or "") for r in results if r.get("source_label")))
    entry = {
        "at": time.time(),
        "session": session,
        "query": str(meta.get("label") or query or "")[:60],
        "kind": kind,
        "source": source_name or "全局",
        "range": range_label,
        "batch": batch,
        "count": len(results),
        "hidden": len(meta.get("hidden") or []),
        "hidden_tags": _hidden_names(meta.get("hidden") or [])[:200],
        "sources": sources[:6],
        "error": str(error or "")[:120],
    }
    try:
        with _state_lock:
            log = _read_state().get("search_log")
            log = log if isinstance(log, list) else []
            _write_state({"search_log": [entry, *log][:_SEARCH_LOG_MAX]})
    except Exception as exc:
        logger.warning("suwayomi: 记录近期检索失败: %s", exc)


def _dashboard_search_log() -> list[dict]:
    log = _read_state().get("search_log")
    return [entry for entry in log if isinstance(entry, dict)] if isinstance(log, list) else []


def _dashboard_clear_search_log() -> tuple[bool, str]:
    with _state_lock:
        if not _dashboard_search_log():
            return True, "近期检索本来就是空的。"
        _write_state({"search_log": []})
    return True, "已清除近期检索记录。"


def _card_data_url(image: bytes, width: int = 720) -> dict[str, Any]:
    with PILImage.open(io.BytesIO(image)) as card:
        height = round(card.height * width / card.width)
        small = card.convert("RGB").resize((width, height), PILImage.Resampling.LANCZOS)
    buffer = io.BytesIO()
    small.save(buffer, "JPEG", quality=85, optimize=True)
    return {
        "image": "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii"),
        "width": width,
        "height": height,
    }


_TRY_SEARCH_LIMIT = 8


def _dashboard_try_search(payload: Any) -> tuple[bool, str, dict[str, Any]]:
    """面板试搜：只做按书名/关键词的普通搜索，不动标签与画师「换一批」的记录。"""
    payload = payload if isinstance(payload, dict) else {}
    keyword = str(payload.get("keyword") or "").strip()[:60]
    if not keyword:
        return False, "请输入要试搜的关键词。", {}
    source = str(payload.get("source") or "").strip()
    if source in ("全局", "全部", "all", "global"):
        source_name = "全局"
    elif source:
        found = _find_source(source)
        if not found:
            return False, "找不到这个漫画源，请刷新状态后重选。", {}
        source_name = str(found["id"])
    else:
        source_name = _default_source_name()
    limit = max(1, min(int(_cfg("search_limit", 6) or 6), _TRY_SEARCH_LIMIT))
    started = time.time()
    try:
        flat, _groups, _meta = _search_worker(
            keyword, source_name, limit, False, "day", "title", chapter_counts=False
        )
    except Exception as exc:
        elapsed = round((time.time() - started) * 1000)
        return False, f"试搜失败：{exc}"[:300], {"elapsed_ms": elapsed, "results": []}
    elapsed = round((time.time() - started) * 1000)
    results = []
    for row in flat:
        label = str(row.get("source_label") or "")
        if _is_page_based(label):
            pages = _page_count(row)
            count_label = f"{pages} 页" if pages is not None else ""
        else:
            count = row.get("chapter_count")
            count_label = f"{count} 话" if count is not None else ""
        results.append(
            {
                "id": str(row.get("id") or ""),
                "title": str(row.get("title") or "未命名漫画"),
                "author": str(row.get("author") or row.get("artist") or ""),
                "source_label": label,
                "count_label": count_label,
                "untranslated": _is_untranslated(row),
                "code": str(row.get("code") or ""),
            }
        )
    data: dict[str, Any] = {
        "elapsed_ms": elapsed,
        "results": results,
        "hidden_note": _hidden_note(list(_meta.get("hidden") or [])),
    }
    if payload.get("card"):
        options = _card_options(None, payload.get("style"), payload.get("cover_mode"))
        covers: list[bytes | None] = [None] * len(flat)
        if options["cover_mode"] != "hidden":
            with ThreadPoolExecutor(max_workers=4) as pool:
                covers = list(pool.map(_cover_bytes, flat))
        rows = [
            {
                **row,
                "source_label": info["source_label"] + ("（未汉化）" if info["untranslated"] else ""),
                "tags": _normalize_genre(row.get("genre")),
                "count_label": info["count_label"],
                "cover": cover,
            }
            for row, info, cover in zip(flat, results, covers)
        ]
        images = render_search_cards(
            keyword,
            rows,
            background=_badge_color(),
            number_color=_badge_text_color(),
            **options,
        )
        if images:
            data["card"] = _card_data_url(images[0])
    return True, f"找到 {len(results)} 条，用时 {elapsed / 1000:.1f} 秒。", data


def _dashboard_status_snapshot() -> dict[str, Any]:
    started = time.time()
    connected = False
    error = ""
    latency_ms = None
    library_count = None
    library_by_source: dict[str, int] | None = None
    sources = None
    auto = None
    try:
        try:
            data = _gql(
                "query { mangas(condition: { inLibrary: true }) { totalCount nodes { sourceId } } }",
                timeout=max(15, _request_timeout()),
            )
            library = (data.get("data") or {}).get("mangas") or {}
            library_by_source = {}
            for node in library.get("nodes") or []:
                if node and node.get("sourceId") is not None:
                    sid = str(node["sourceId"])
                    library_by_source[sid] = library_by_source.get(sid, 0) + 1
        except Exception as exc:
            logger.debug("suwayomi: 按源统计书架失败，改为只取总数: %s", exc)
            data = _gql(
                "query { mangas(condition: { inLibrary: true }, first: 0) { totalCount } }",
                timeout=max(15, _request_timeout()),
            )
            library = (data.get("data") or {}).get("mangas") or {}
        library_count = library.get("totalCount")
        raw_sources = _fetch_sources(force=True)
        auto = _auto_source(raw_sources)
        sources = _source_order(raw_sources)
        connected = True
        latency_ms = round((time.time() - started) * 1000)
    except Exception as exc:
        error = str(exc)[:300]
    configured = _configured_source()
    selected = _find_source(configured, sources or []) if configured else None
    current = selected or auto
    config = _dashboard_snapshot()
    config["default_source"] = str(selected["id"]) if selected else configured
    return {
        "connected": connected,
        "error": error,
        "latency_ms": latency_ms,
        "suwayomi_url": _suwayomi_url(),
        "connection_revision": _cache_generation,
        "library_count": library_count,
        "source_count": len(sources) if sources is not None else None,
        "sources": (
            [_dashboard_source_entry(source, library_by_source) for source in sources]
            if sources is not None
            else None
        ),
        "library_other": (
            sum(library_by_source.values())
            - sum(library_by_source.get(str(source["id"]), 0) for source in sources)
            if library_by_source is not None and sources is not None
            else None
        ),
        "search_memory": _dashboard_search_memory(),
        "search_log": _dashboard_search_log(),
        "connection_log": _dashboard_connection_log(),
        "source_plugins": _dashboard_source_plugins(),
        **_dashboard_subscription_snapshot(_load_subscriptions()),
        "pending_jobs": len(_pending_jobs),
        "reading_sessions": len(_reading_sessions),
        "default_source": _source_label(current) if current else configured,
        "auto_source_id": str(auto["id"]) if auto else "",
        "config": config,
        "dashboard_overrides": sorted(_dashboard_settings.keys()),
    }


def _dashboard_source_plugins() -> dict[str, Any]:
    _ensure_source_plugins()
    return {
        "dir": str(_source_plugin_dir()),
        "plugins": [dict(info) for info in _source_plugin_infos],
        "loaded_at": _source_plugin_loaded_at,
    }


def _dashboard_reload_source_plugins() -> tuple[bool, str, dict]:
    _reload_source_plugins(force=True)
    data = _dashboard_source_plugins()
    broken = [p for p in data["plugins"] if p["error"]]
    active = [p for p in data["plugins"] if p["enabled"] and not p["error"]]
    message = f"已重新读取插件：{len(active)} 个生效"
    if broken:
        message += f"，{len(broken)} 个有问题"
    return True, message + "。", data


def _dashboard_toggle_source_plugin(payload: Any) -> tuple[bool, str, dict]:
    payload = payload if isinstance(payload, dict) else {}
    file = str(payload.get("file") or "")
    if not valid_file_name(file) or not (_source_plugin_dir() / file).is_file():
        return False, "找不到这个插件文件，请刷新后再试。", _dashboard_source_plugins()
    enabled = bool(payload.get("enabled"))
    with _state_lock:
        disabled = _disabled_source_plugins()
        if enabled:
            disabled.discard(file)
        else:
            disabled.add(file)
        _write_state({"source_plugins_disabled": sorted(disabled)})
    _reload_source_plugins(force=True)
    data = _dashboard_source_plugins()
    return True, f"已{'启用' if enabled else '停用'}插件 {file}。", data


def _dashboard_import_source_plugin(payload: Any) -> tuple[bool, str, dict]:
    """把面板上传的插件文件保存到 plugins 文件夹；内容不符合格式时不保存。"""
    payload = payload if isinstance(payload, dict) else {}
    file = str(payload.get("file") or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    content = payload.get("content")
    if not valid_file_name(file):
        return False, "插件文件名只能用文字、数字、空格和 - _ . ( )，并以 .toml 结尾。", {}
    if not isinstance(content, str) or not content.strip():
        return False, "插件文件是空的。", {}
    try:
        size = len(content.encode("utf-8"))
    except UnicodeEncodeError:
        return False, "插件文件不是有效的 UTF-8 文本。", {}
    if size > PLUGIN_MAX_BYTES:
        return False, f"插件文件超过 {PLUGIN_MAX_BYTES // 1024} KB。", {}
    try:
        parsed = parse_plugin(content, file)
    except PluginError as exc:
        return False, f"插件没有导入：{exc}", {}
    folder = _source_plugin_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / file
    with _source_plugin_lock:
        replaced = target.exists()
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write(content)
                stream.close()
                tmp.replace(target)
            finally:
                stream.close()
                tmp.unlink(missing_ok=True)
        _reload_source_plugins(force=True)
    data = _dashboard_source_plugins()
    info = next((p for p in data["plugins"] if p["file"] == file), None)
    action = "更新" if replaced else "导入"
    if info and info["error"]:
        return True, f"已{action}插件「{parsed.name}」，但没有生效：{info['error']}", data
    if info and not info["enabled"]:
        return True, f"已{action}插件「{parsed.name}」，它目前处于停用状态。", data
    return True, f"已{action}插件「{parsed.name}」。", data


_PLUGIN_URL_TIMEOUT = 20
_PLUGIN_MAX_REDIRECTS = 5
_FAKE_DNS_POOL = ipaddress.ip_network("198.18.0.0/15")


def _download_plugin_resource(url: str, max_bytes: int) -> bytes:
    """Fetch a bounded public resource without inheriting credentials or proxy settings."""
    deadline = time.monotonic() + _PLUGIN_URL_TIMEOUT
    target = httpx.URL(url)
    headers = {"User-Agent": _UA, "Accept-Encoding": "identity"}
    limits = httpx.Limits(max_keepalive_connections=0)
    github_client = None
    with httpx.Client(
        headers=headers,
        trust_env=False,
        limits=limits,
    ) as client, ExitStack() as stack:
        for hop in range(_PLUGIN_MAX_REDIRECTS + 1):
            if target.scheme not in ("http", "https") or not target.host or target.userinfo:
                raise ValueError("链接必须使用 HTTP 或 HTTPS，且不能包含登录信息。")
            port = 443 if target.scheme == "https" else 80
            if target.port not in (None, port):
                raise ValueError("插件链接只支持标准的 HTTP 或 HTTPS 端口。")
            host = target.raw_host.decode("ascii")
            addresses = {
                ipaddress.ip_address(address[0])
                for _, _, _, _, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            }
            public = []
            for address in addresses:
                if not address.is_global or address.is_multicast or address.is_reserved:
                    continue
                if isinstance(address, ipaddress.IPv6Address) and (
                    address.is_site_local or address.ipv4_mapped is not None
                    or address.sixtofour is not None or address.teredo is not None
                ):
                    continue
                public.append(address)
            if public:
                address = min(public, key=lambda address: (address.version, int(address)))
                network_target = target.copy_with(host=str(address))
                transport_client = client
            elif (
                target.scheme == "https"
                and host == "raw.githubusercontent.com"
                and addresses
                and all(address in _FAKE_DNS_POOL for address in addresses)
            ):
                # Local tunnels may return synthetic DNS addresses. Only the fixed
                # GitHub host can use this route, with its TLS certificate checked.
                network_target = target
                if github_client is None:
                    github_client = stack.enter_context(httpx.Client(headers=headers, limits=limits))
                transport_client = github_client
            else:
                raise ValueError("插件链接必须指向公网地址。")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Plugin download timed out")
            # Connect to the checked address while keeping the original TLS name and HTTP Host.
            transport_client.cookies.clear()
            with transport_client.stream(
                "GET",
                network_target,
                headers={"Host": target.netloc.decode("ascii")},
                extensions={"sni_hostname": host},
                timeout=remaining,
            ) as response:
                if response.status_code in (301, 302, 303, 307, 308) and response.headers.get("Location"):
                    if hop == _PLUGIN_MAX_REDIRECTS:
                        raise ValueError("链接跳转次数过多。")
                    redirect = target.join(response.headers["Location"])
                    if target.scheme == "https" and redirect.scheme != "https":
                        raise ValueError("HTTPS 链接不能跳转到非 HTTPS 地址。")
                    target = redirect
                    continue
                response.raise_for_status()
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise ValueError("下载地址返回了不受支持的压缩响应。")
                data = bytearray()
                for chunk in response.iter_raw():
                    if len(data) + len(chunk) > max_bytes:
                        raise ValueError(f"下载内容超过 {max_bytes // 1024} KB。")
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Plugin download timed out")
                    data.extend(chunk)
                return bytes(data)
    raise ValueError("链接跳转次数过多。")


def _plugin_download_url(url: str) -> str:
    """GitHub 上的文件页面链接换成原始文件链接，其他链接原样使用。"""
    parts = urllib.parse.urlsplit(url)
    segments = [s for s in parts.path.split("/") if s]
    if parts.netloc.lower() in ("github.com", "www.github.com") and len(segments) >= 5 and segments[2] in ("blob", "raw"):
        owner, repo, _kind, ref, *rest = segments
        return f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{'/'.join(rest)}"
    return url


def _dashboard_import_source_plugin_url(payload: Any) -> tuple[bool, str, dict]:
    """从网址下载插件文件，校验后保存；和上传文件导入走同一套检查。"""
    payload = payload if isinstance(payload, dict) else {}
    url = str(payload.get("url") or "").strip()
    try:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
            raise ValueError("Invalid URL")
        raw = _plugin_download_url(url)
        file = urllib.parse.unquote(urllib.parse.urlsplit(raw).path.rsplit("/", 1)[-1])
    except ValueError:
        return False, "请填写以 http:// 或 https:// 开头的插件文件链接。", {}
    if not valid_file_name(file):
        return False, "链接要指向文件名有效的 .toml 插件文件。", {}
    try:
        data = _download_plugin_resource(raw, PLUGIN_MAX_BYTES)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError) as exc:
        return False, f"下载插件失败：{_connection_error_text(exc)}", {}
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False, "下载到的内容不是 UTF-8 文本，不像插件文件。", {}
    if content.lstrip()[:1] == "<":
        return False, "链接打开的是网页，不是插件文件；请使用文件的原始链接（Raw）。", {}
    return _dashboard_import_source_plugin({"file": file, "content": content})


def _suwayomi_url() -> str:
    return (_cfg("suwayomi_url", "http://127.0.0.1:4567") or "").strip().rstrip("/")


def _request_timeout() -> int:
    return max(10, int(_cfg("request_timeout", 30) or 30))


def _connection_settings() -> ConnectionSettings:
    with _dashboard_lock:
        return ConnectionSettings(
            base_url=_suwayomi_url(),
            auth_mode=str(_cfg("suwayomi_auth_mode", "none") or "none").strip().lower(),
            username=str(_cfg("suwayomi_auth_username", "") or "").strip(),
            password=str(_cfg("suwayomi_auth_password", "") or ""),
            token=str(_cfg("suwayomi_auth_token", "") or "").strip(),
        )


_CONNECTION_LOG_MAX = 60
_connection_log: list[dict] = []
_connection_log_lock = threading.Lock()


def _gql_operation(query: str) -> str:
    head = re.match(r"\s*(query|mutation)?\s*(\w+)?", query or "")
    kind = (head.group(1) if head else "") or "query"
    name = head.group(2) if head and head.group(1) else ""
    if not name:
        field = re.search(r"\{\s*(?:\w+\s*:\s*)?(\w+)", query or "")
        name = field.group(1) if field else ""
    return f"{kind} {name}".strip()


def _record_connection(started: float, ok: bool, query: str, error: str = "") -> None:
    entry = {
        "at": time.time(),
        "ms": round((time.monotonic() - started) * 1000),
        "ok": ok,
        "op": _gql_operation(query)[:40],
        "error": str(error or "")[:160],
    }
    with _connection_log_lock:
        _connection_log.append(entry)
        del _connection_log[:-_CONNECTION_LOG_MAX]


def _dashboard_connection_log() -> dict[str, Any]:
    with _connection_log_lock:
        log = list(_connection_log)
    ok_ms = sorted(entry["ms"] for entry in log if entry["ok"])
    failures = [entry for entry in log if not entry["ok"]]
    return {
        "samples": [
            {key: entry[key] for key in ("at", "ms", "ok", "op", "error")}
            for entry in log
        ],
        "median_ms": ok_ms[len(ok_ms) // 2] if ok_ms else None,
        "max_ms": ok_ms[-1] if ok_ms else None,
        "total": len(log),
        "failed": len(failures),
        "failures": failures[::-1][:6],
    }


def _gql(
    query: str,
    variables: dict | None = None,
    timeout: float | None = None,
    *,
    connection: ConnectionSettings | None = None,
) -> dict:
    if (client := _client) is None:
        raise RuntimeError("Suwayomi client is unavailable")
    started = time.monotonic()
    try:
        data = client.graphql(
            connection or _connection_settings(),
            query,
            variables or {},
            timeout or _request_timeout(),
        )
    except Exception as exc:
        _record_connection(started, False, query, _connection_error_text(exc))
        raise
    _record_connection(started, True, query)
    return data


def _http_download(url: str, dest: Path, timeout: float | None = None) -> None:
    if (client := _client) is None:
        raise RuntimeError("Suwayomi client is unavailable")
    with (
        client.asset(
            _connection_settings(), url, timeout or _request_timeout()
        ) as response,
        dest.open("wb") as output,
    ):
        for chunk in response.iter_bytes(256 * 1024):
            output.write(chunk)


def _http_bytes(url: str, timeout: float | None = None) -> bytes:
    if (client := _client) is None:
        raise RuntimeError("Suwayomi client is unavailable")
    with client.asset(
        _connection_settings(), url, timeout or _request_timeout()
    ) as response:
        return response.read()


def _fetch_sources(force: bool = False) -> list[dict]:
    with _cache_lock:
        generation = _cache_generation
        cached_at = _sources_cache["ts"]
        if not force and cached_at is not None and time.monotonic() - cached_at < 60:
            return _sources_cache["list"]
    data = _gql(
        "query { sources { nodes { id name displayName lang } } }",
        timeout=max(20, _request_timeout()),
    )
    nodes = [
        {**node, "id": str(node["id"])}
        for node in (data.get("data") or {}).get("sources", {}).get("nodes") or []
        if node and node.get("id") is not None
    ]
    with _cache_lock:
        if generation == _cache_generation:
            _sources_cache.update(ts=time.monotonic(), list=nodes)
    return nodes


# ---------- 插件与漫画源适配 ----------
# 主插件不内置任何漫画源的专门优化。插件（插件数据目录 plugins 文件夹里的 .toml 文件）
# 提供各家漫画源的适配、额外的标签词、AI 工具说明和外部榜单，规则见 source_plugins.py。

_SOURCE_PLUGIN_CHECK_INTERVAL = 10.0
_source_plugin_lock = threading.RLock()
_source_plugin_infos: list[dict] = []
_source_plugin_signature: tuple | None = None
_source_plugin_checked = 0.0
_source_plugin_loaded_at = 0.0


def _source_plugin_dir() -> Path:
    return _data_dir() / "plugins"


def _disabled_source_plugins() -> set[str]:
    value = _read_state().get("source_plugins_disabled")
    return {str(name) for name in value} if isinstance(value, list) else set()


def _source_plugin_files_signature(disabled: set[str]) -> tuple:
    folder = _source_plugin_dir()
    try:
        files = tuple(
            sorted(
                (path.name, path.stat().st_mtime_ns, path.stat().st_size)
                for path in folder.glob("*.toml")
            )
        )
    except OSError:
        files = ()
    return files, tuple(sorted(disabled))


def _reload_source_plugins(force: bool = False) -> None:
    """重新读取插件；文件和启用状态都没变时跳过。"""
    global _source_plugin_signature, _source_plugin_infos, _source_plugin_loaded_at
    with _source_plugin_lock:
        disabled = _disabled_source_plugins()
        signature = _source_plugin_files_signature(disabled)
        if not force and signature == _source_plugin_signature:
            return
        adapters, extras, infos = load_plugins(_source_plugin_dir(), disabled)
        install(adapters, extras)
        _source_plugin_infos = [info.as_dict() for info in infos]
        _source_plugin_signature = signature
        _source_plugin_loaded_at = time.time()
        _ranking_status.clear()
        for info in infos:
            if info.error:
                logger.warning("suwayomi: 插件 %s 没有生效：%s", info.file, info.error)
    _refresh_tool_descriptions()


def _ensure_source_plugins() -> None:
    """最多每 10 秒检查一次插件文件，有变化就重新读取。"""
    global _source_plugin_checked
    now = time.monotonic()
    if _source_plugin_signature is not None and now - _source_plugin_checked < _SOURCE_PLUGIN_CHECK_INTERVAL:
        return
    _source_plugin_checked = now
    try:
        _reload_source_plugins()
    except Exception:
        logger.exception("suwayomi: 读取插件失败")


async def _watch_source_plugins() -> None:
    while True:
        await asyncio.sleep(_SOURCE_PLUGIN_CHECK_INTERVAL)
        worker = asyncio.create_task(asyncio.to_thread(_reload_source_plugins))
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            await worker
            raise
        except Exception:
            logger.exception("Could not check manga library source plugins")


def _adapters() -> tuple[SourceAdapter, ...]:
    _ensure_source_plugins()
    return current_adapters()


def _extras() -> PluginExtras:
    _ensure_source_plugins()
    return current_extras()


def _adapter_for_source(
    source: dict, adapters: tuple[SourceAdapter, ...] | None = None
) -> SourceAdapter | None:
    adapters = _adapters() if adapters is None else adapters
    if adapter := adapter_by_id(source.get("id"), adapters):
        return adapter
    names = (str(source.get("name") or ""), str(source.get("displayName") or ""))
    return next(
        (adapter for adapter in adapters if adapter.name_match and any(map(adapter.name_match, names))),
        None,
    )


def _adapter_for_label(label: Any) -> SourceAdapter | None:
    return adapter_by_label(label, _adapters())


def _is_page_based(label: Any) -> bool:
    """按页计数的来源：一部作品就是一章，卡片里显示页数。"""
    adapter = _adapter_for_label(label)
    return bool(adapter and adapter.page_based)


def _is_untranslated(result: dict) -> bool:
    """来源要求标出未汉化作品，而这部作品不是中文。"""
    adapter = _adapter_for_label(result.get("source_label"))
    return bool(
        adapter
        and adapter.prefer_translated
        and not (
            result.get("cn")
            or _is_chinese_manga(_normalize_genre(result.get("genre")), adapter)
        )
    )


def _is_excluded_manga(label: Any, genres: list[str]) -> bool:
    adapter = _adapter_for_label(label)
    return bool(
        adapter
        and any(any(token in g for token in adapter.excluded_tags) for g in genres)
    )


def _code_search_query(keyword: str) -> tuple[SourceAdapter | None, str | list[str] | None]:
    """关键词是插件定义的作品编号时，返回负责的适配和规范化后的编号；一串编号返回列表。"""
    for adapter in _adapters():
        if code := adapter.code_search:
            single = code.normalize(keyword)
            if single:
                return adapter, single
            several = code.split(keyword)
            if several:
                return adapter, several
    return None, None


def _source_label(source: dict) -> str:
    sid = str(source.get("id", ""))
    if adapter := _adapter_for_source(source):
        return adapter.label
    return str(source.get("displayName") or source.get("name") or f"源{sid}")


def _find_source(name_or_id: str, sources: list[dict] | None = None) -> dict | None:
    text = (name_or_id or "").strip().casefold()
    if not text:
        return None
    if sources is None:
        sources = _fetch_sources()
    for src in sources:
        if str(src["id"]) == text:
            return src
    for adapter in _adapters():
        aliases = {alias.casefold() for alias in adapter.aliases}
        if text in aliases:
            for sid in adapter.source_ids:
                if match := next((src for src in sources if str(src["id"]) == sid), None):
                    return match
            matches = [src for src in sources if _adapter_for_source(src) is adapter]
            if len(matches) == 1:
                return matches[0]
            break
    else:
        aliases = set()
    exact = [
        src
        for src in sources
        if text in (
            _source_label(src).casefold(),
            str(src.get("name") or "").casefold(),
            str(src.get("displayName") or "").casefold(),
        )
    ]
    if exact:
        return exact[0] if len(exact) == 1 else None
    if aliases:
        matches = [
            src for src in sources if str(src.get("name") or "").casefold() in aliases
        ]
        return matches[0] if len(matches) == 1 else None
    if re.fullmatch(r"-?[0-9]+", text):
        return None
    matches = [src for src in sources if text in _source_label(src).casefold()]
    return matches[0] if len(matches) == 1 else None


def _configured_source() -> str:
    """用户选定的默认源；空字符串表示自动。"""
    state = _read_state()
    return (
        str(state.get("default_source") or "").strip()
        or str(_cfg("default_source", "") or "").strip()
    )


def _auto_source(sources: list[dict]) -> dict | None:
    """自动选源：按 Suwayomi 返回的顺序取第一个已安装的源，只有本地漫画时才用它。"""
    return next((s for s in sources if str(s.get("id")) != "0"), None) or next(
        iter(sources), None
    )


def _default_source_name() -> str:
    configured = _configured_source()
    try:
        sources = _fetch_sources()
    except Exception:
        return configured
    # 没有选定，或选定的源已被移除时，按自动规则选源。
    source = (_find_source(configured, sources) if configured else None) or _auto_source(
        sources
    )
    if source is None:
        return configured
    label = _source_label(source)
    return label if _find_source(label, sources) == source else str(source["id"])


def _source_order(sources: list[dict] | None = None) -> list[dict]:
    # 专门适配过的漫画源排在前面，本地漫画排在最后。
    adapters = _adapters()

    def priority(source: dict) -> tuple[int, int]:
        if str(source["id"]) == "0":
            return 2, 0
        adapter = _adapter_for_source(source, adapters)
        return (0, adapter.priority) if adapter else (1, 0)

    return sorted(
        _fetch_sources() if sources is None else sources,
        key=priority,
    )


def _normalize_genre(genre: Any) -> list[str]:
    if isinstance(genre, list):
        return [str(g).strip() for g in genre if str(g).strip()]
    if isinstance(genre, str):
        text = genre.replace("，", ",")
        return [g.strip() for g in text.split(",") if g.strip()]
    return []


_TAG_TRAD_TO_SIMPLE = str.maketrans(
    {
        "純": "纯",
        "愛": "爱",
        "學": "学",
        "處": "处",
        "強": "强",
        "製": "制",
        "髮": "发",
        "發": "发",
        "鬥": "斗",
        "監": "监",
        "獄": "狱",
        "變": "变",
        "戀": "恋",
        "亂": "乱",
        "濕": "湿",
        "陰": "阴",
        "陽": "阳",
        "體": "体",
        "為": "为",
        "觸": "触",
        "車": "车",
        "師": "师",
        "軍": "军",
        "務": "务",
        "異": "异",
        "樣": "样",
        "萬": "万",
        "無": "无",
        "獨": "独",
        "彈": "弹",
        "澤": "泽",
        "書": "书",
        "動": "动",
        "偽": "伪",
        "漢": "汉",
        "簡": "简",
        "華": "华",
        "廠": "厂",
        "輕": "轻",
        "輪": "轮",
        "鳥": "鸟",
        "語": "语",
        "説": "说",
        "讀": "读",
        "賣": "卖",
        "買": "买",
        "邊": "边",
        "陣": "阵",
        "藍": "蓝",
        "綠": "绿",
        "羅": "罗",
        "盡": "尽",
        "滿": "满",
        "開": "开",
        "關": "关",
        "對": "对",
        "應": "应",
        "從": "从",
        "復": "复",
        "後": "后",
        "術": "术",
        "衛": "卫",
        "認": "认",
        "試": "试",
        "層": "层",
        "屬": "属",
        "據": "据",
        "処": "处",
        "慾": "欲",
        "姦": "奸",
        "孃": "娘",
        "縁": "缘",
        "軟": "软",
        "覺": "觉",
        "觀": "观",
        "劍": "剑",
        "壓": "压",
        "願": "愿",
        "頭": "头",
        "類": "类",
        "龍": "龙",
        "鳳": "凤",
        "聖": "圣",
        "獎": "奖",
        "擊": "击",
        "爭": "争",
        "惡": "恶",
        "進": "进",
        "遠": "远",
        "運": "运",
        "満": "满",
        "懷": "怀",
        "憂": "忧",
        "國": "国",
        "圓": "圆",
        "錢": "钱",
        "銀": "银",
        "鐵": "铁",
        "針": "针",
        "釘": "钉",
        "鎖": "锁",
        "鏡": "镜",
        "鐘": "钟",
        "長": "长",
        "門": "门",
        "間": "间",
        "隊": "队",
        "風": "风",
        "飛": "飞",
        "馬": "马",
        "騙": "骗",
        "驗": "验",
        "麗": "丽",
        "斷": "断",
        "猶": "犹",
        "碼": "码",
        "頁": "页",
        "號": "号",
        "點": "点",
        "畫": "画",
        "圖": "图",
        "戲": "戏",
        "劇": "剧",
        "樂": "乐",
        "禮": "礼",
        "雜": "杂",
        "誌": "志",
        "宮": "宫",
        "調": "调",
        "綁": "绑",
        "綑": "捆",
        "蘿": "萝",
        "獸": "兽",
        "豐": "丰",
        "當": "当",
        "裏": "里",
        "網": "网",
        "統": "统",
        "電": "电",
    }
)

_TAG_SIMPLE_TO_TRAD_VARIANTS: dict[int, list[int]] = {}
for _t_ord, _simple_char in _TAG_TRAD_TO_SIMPLE.items():
    _TAG_SIMPLE_TO_TRAD_VARIANTS.setdefault(ord(_simple_char), []).append(_t_ord)

# 补充的繁体与日文新字体对照，只用来比较标签（标签搜索、画师匹配、屏蔽标签）。
# 上面的反查表在补充之前生成，源站回退搜索尝试的繁体写法不会因此变多。
_TAG_FOLD_TRAD = (
    "獵寢隸隷懲罰腦脳媽親兒婦藥薬醫護偵歷戰戦槍機嚴員屍腳襪絲褲裝東優雙貧產獻犧犠嘔糞穢髒臟臓歐韓職場業記錄視頻線現實際寫筆繪"
    "單単連載編續続話舊熱經歲歳齡齢嬰們個時樹島園會議衆眾輩嬌誘蕩癡態漿腸鬚須齒歯臉膚黃紅銳鋼鐐銬繩縄縛擴拡張閱讓謀殺換寵擬獣"
    "剣駆楽図発変黒巻様継読轉転靈霊姫悪気氣亜險険験櫻桜說譯訳補壞墮墜貓蟲魚種隱隠淚涙驚競賽聲傳檔緊內爺孫騎闘撃弾挿揺権焼猟稲"
    "穏縦聴聽覇豊賛遅鉄銭関頼賴顔顏飲騒騷髪黙鶏雞徳恵圧囲圍沢浜濱広廣売殻殼渋澀錯誤賤兇狀況艷豔艶頂級極窺盜竊淩蠟燭擠噴喪殭綜藝"
)
_TAG_FOLD_SIMPLE = (
    "猎寝隶隶惩罚脑脑妈亲儿妇药药医护侦历战战枪机严员尸脚袜丝裤装东优双贫产献牺牺呕粪秽脏脏脏欧韩职场业记录视频线现实际写笔绘"
    "单单连载编续续话旧热经岁岁龄龄婴们个时树岛园会议众众辈娇诱荡痴态浆肠须须齿齿脸肤黄红锐钢镣铐绳绳缚扩扩张阅让谋杀换宠拟兽"
    "剑驱乐图发变黑卷样继读转转灵灵姬恶气气亚险险验樱樱说译译补坏堕坠猫虫鱼种隐隐泪泪惊竞赛声传档紧内爷孙骑斗击弹插摇权烧猎稻"
    "稳纵听听霸丰赞迟铁钱关赖赖颜颜饮骚骚发默鸡鸡德惠压围围泽滨滨广广卖壳壳涩涩错误贱凶状况艳艳艳顶级极窥盗窃凌蜡烛挤喷丧僵综艺"
)
_TAG_TRAD_TO_SIMPLE = {
    **str.maketrans(_TAG_FOLD_TRAD, _TAG_FOLD_SIMPLE),
    **_TAG_TRAD_TO_SIMPLE,
}

_KANA_SMALL_TO_LARGE = str.maketrans(
    {
        "ぁ": "あ",
        "ぃ": "い",
        "ぅ": "う",
        "ぇ": "え",
        "ぉ": "お",
        "っ": "つ",
        "ゃ": "や",
        "ゅ": "ゆ",
        "ょ": "よ",
        "ゎ": "わ",
        "ゕ": "か",
        "ゖ": "け",
        "ァ": "ア",
        "ィ": "イ",
        "ゥ": "ウ",
        "ェ": "エ",
        "ォ": "オ",
        "ッ": "ツ",
        "ャ": "ヤ",
        "ュ": "ユ",
        "ョ": "ヨ",
        "ヮ": "ワ",
        "ヵ": "カ",
        "ヶ": "ケ",
    }
)


def _traditional_queries(query: Any, max_variants: int = 8) -> list[str]:
    """把查询词里的简体字转回所有可能的繁体/日文变体，用于源站搜索回退。"""
    text = str(query or "")
    positions = [
        i for i, ch in enumerate(text) if ord(ch) in _TAG_SIMPLE_TO_TRAD_VARIANTS
    ]
    if not positions:
        return []
    results: list[str] = []

    def rec(idx: int, buf: list[str]) -> None:
        if len(results) >= max_variants:
            return
        if idx == len(positions):
            q = "".join(buf)
            if q != text:
                results.append(q)
            return
        i = positions[idx]
        for t_ord in _TAG_SIMPLE_TO_TRAD_VARIANTS[ord(text[i])]:
            buf[i] = chr(t_ord)
            rec(idx + 1, buf)
            buf[i] = text[i]

    rec(0, list(text))
    return results


def _fetch_source_manga_trad_fallback(
    source: dict,
    query: str,
    max_pages: int,
) -> list[dict]:
    """源站搜索：简体搜不到时用繁体形式重试（有些源的标题多为繁体）。"""
    results = _fetch_source_manga(source, "SEARCH", query=query, max_pages=max_pages)
    adapter = _adapter_for_source(source)
    if results or (adapter and not adapter.trad_fallback):
        # 有些源（如 E 站）的标题和标签没有繁体写法，不做繁体重试
        return results
    for trad in _traditional_queries(query):
        results = _fetch_source_manga(source, "SEARCH", query=trad, max_pages=max_pages)
        if results:
            return results
    return results or []


# 常见标签词表：命中后自动切换为严格标签搜索，避免“标题碰词但没有该标签”的作品混进结果。
# 插件可以用 tag_keywords 补充更多标签词。
_COMMON_TAG_KEYWORDS = (
    "纯爱",
    "后宫",
    "百合",
    "性转",
    "学生",
    "jk",
    "ol",
    "女仆",
    "护士",
    "教师",
    "老师",
    "妹妹",
    "姐姐",
    "兄妹",
    "姐弟",
    "年上",
    "年下",
    "青梅竹马",
    "天降",
    "千金",
    "公主",
    "女王",
    "偶像",
    "魔法少女",
    "巫女",
    "修女",
    "精灵",
    "人外",
    "魔物娘",
    "兽耳",
    "尾巴",
    "吸血鬼",
    "天使",
    "恶魔",
    "妖怪",
    "兽人",
    "异世界",
    "奇幻",
    "科幻",
    "校园",
    "职场",
    "日常",
    "治愈",
    "搞笑",
    "黑暗",
    "血腥",
    "全彩",
    "黑白",
    "单行本",
    "短篇",
    "长篇",
    "连载中",
    "进行中",
    "完结",
    "系列",
    "webtoon",
    "韩漫",
    "日漫",
    "汉化",
    "中字",
    "中文",
    "生肉",
    "熟肉",
    "动画",
    "画集",
    "合集",
    "番外",
    "特典",
)

_TAG_QUERY_LEAD_RE = re.compile(
    r"^(?:搜索|搜|找|看|想找|想看|找找|求|推荐|来点|来|要|想要|按|带|含有|有|标签)\s*[:：]?\s*"
)
_TAG_QUERY_TRAIL_RE = re.compile(
    r"\s*(?:标签|tag|题材|类型|漫画|作品|番|向|物|类)\s*$"
)

_ARTIST_QUERY_LEAD_RE = re.compile(
    r"^(?:画师|画師|漫画家|漫畫家|artist|painter)\s*[:：]?\s*",
    re.IGNORECASE,
)


def _normalize_tag_query(query: Any) -> str:
    q = str(query or "").strip().lower().translate(_TAG_TRAD_TO_SIMPLE)
    q = _TAG_QUERY_LEAD_RE.sub("", q)
    # 插件补充的结尾词（query_suffixes）与内置的结尾词一样去掉。
    for suffix in _extras().query_suffixes:
        suffix = suffix.lower().translate(_TAG_TRAD_TO_SIMPLE)
        if suffix and q.rstrip().endswith(suffix):
            q = q.rstrip()[: -len(suffix)]
            break
    q = _TAG_QUERY_TRAIL_RE.sub("", q)
    return q.strip().strip("“”\"'〈〉《》【】[]()（）,.，。:：;；")


def _normalize_artist_query(query: Any) -> str:
    q = str(query or "").strip().translate(_TAG_TRAD_TO_SIMPLE)
    q = _ARTIST_QUERY_LEAD_RE.sub("", q, count=1)
    return q.strip().strip("“”\"'〈〉《》【】[]()（）,.，。:：;；")


def _strip_artist_prefix(query: Any) -> str | None:
    q = str(query or "").strip()
    m = _ARTIST_QUERY_LEAD_RE.match(q)
    if not m:
        return None
    out = q[m.end() :].strip()
    return out or None


def _is_tag_token(token: Any) -> bool:
    t = str(token or "").strip().lower().translate(_TAG_TRAD_TO_SIMPLE)
    return t != "" and (t in _COMMON_TAG_KEYWORDS or t in _extras().tag_keywords)


def _is_probable_tag_query(query: Any) -> bool:
    raw = str(query or "").strip()
    if not raw or len(raw) > 20:
        return False
    if re.search(r"标题|漫画名|作品名|作者|画师|漫画家", raw, re.IGNORECASE):
        return False
    codes = [a.code_search.prefix for a in _adapters() if a.code_search]
    if any(prefix.lower() in raw.lower() for prefix in codes):
        return False
    q = _normalize_tag_query(raw)
    if not q or len(q) > 12:
        return False
    parts = [p for p in re.split(r"[/／、・·|×+\s]+", q) if p]
    return bool(parts) and all(_is_tag_token(p) for p in parts)


def _tag_parts(genres: Any) -> list[str]:
    parts: list[str] = []
    for token in _normalize_genre(genres):
        for part in re.split(r"[/／、・·.,，;；|×\s]+", token):
            part = part.strip()
            if part:
                parts.append(part)
    return parts


def _tag_matches(genres: Any, keyword: str) -> bool:
    q = _normalize_tag_query(keyword)
    terms = [t for t in re.split(r"[/／、・·|×+\s]+", q) if t]
    if not terms:
        return False
    parts = _tag_parts(genres)
    translated_parts = [
        p.lower().translate(_TAG_TRAD_TO_SIMPLE).translate(_KANA_SMALL_TO_LARGE)
        for p in parts
    ]
    for term in terms:
        t = term.lower().translate(_TAG_TRAD_TO_SIMPLE).translate(_KANA_SMALL_TO_LARGE)
        if not any(t == pn or t in pn or pn in t for pn in translated_parts):
            return False
    return True


def _artist_parts(artist: Any) -> list[str]:
    if isinstance(artist, list):
        raw_values = [str(a) for a in artist if str(a).strip()]
    else:
        text = str(artist or "").replace("，", ",")
        raw_values = [p.strip() for p in text.split(",") if p.strip()]
    parts: list[str] = []
    for raw in raw_values:
        for part in re.split(r"[/／、・·|×\s]+", raw):
            part = part.strip()
            if part:
                parts.append(part)
    return parts


def _artist_matches(artist: Any, query: Any) -> bool:
    q = _normalize_artist_query(query)
    terms = [t for t in re.split(r"[/／、・·|×+\s]+", q) if t]
    if not terms:
        return False
    parts = _artist_parts(artist)
    translated_parts = [
        p.lower().translate(_TAG_TRAD_TO_SIMPLE).translate(_KANA_SMALL_TO_LARGE)
        for p in parts
    ]
    for term in terms:
        t = term.lower().translate(_TAG_TRAD_TO_SIMPLE).translate(_KANA_SMALL_TO_LARGE)
        if not any(t == pn or t in pn or pn in t for pn in translated_parts):
            return False
    return True


def _is_chinese_manga(genres: list[str], adapter: SourceAdapter | None = None) -> bool:
    tokens = CN_TAG_TOKENS + (adapter.cn_tags if adapter else ())
    return any(any(token in g for token in tokens) for g in genres)


# ---------- 屏蔽标签 ----------
# 每条规则之间用换行、逗号、顿号或分号隔开；同一条规则里用 / 写几种叫法，
# 例如「NTR/寝取/netorare」，任意一种出现都算命中。
# 书名搜索和热榜：屏蔽后不够数时最多再往后翻几页；补话数后发现被屏蔽时最多补几轮。
_BLOCKED_EXTRA_PAGES = 2
_BLOCKED_REFILL_SPARE = 3
_BLOCKED_REFILL_ROUNDS = 3
_BLOCK_RULE_SPLIT_RE = re.compile(r"[\r\n,，、;；]+")
_BLOCK_ALIAS_SPLIT_RE = re.compile(r"[/／|｜]+")
# E 站标签带 female:、male:、other: 这类分类前缀，比较时去掉。
_TAG_NAMESPACE_RE = re.compile(r"^[a-z]{1,12}\s*:\s*")
_blocked_rules_cache: tuple[str, list[tuple[str, tuple[str, ...]]]] = ("", [])


def _fold_tag(value: Any) -> str:
    """把标签折算成可比较的形式：全角转半角、大小写、繁体与日文新字体转简体、小假名转大假名。"""
    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    text = text.translate(_TAG_TRAD_TO_SIMPLE).translate(_KANA_SMALL_TO_LARGE)
    return re.sub(r"[\s_]+", " ", text).strip()


def _parse_blocked_tags(text: Any) -> list[tuple[str, tuple[str, ...]]]:
    rules: list[tuple[str, tuple[str, ...]]] = []
    known: set[tuple[str, ...]] = set()
    for raw in _BLOCK_RULE_SPLIT_RE.split(str(text or "")):
        raw = raw.strip()
        aliases = tuple(
            dict.fromkeys(
                alias
                for alias in (_fold_tag(part) for part in _BLOCK_ALIAS_SPLIT_RE.split(raw))
                if alias
            )
        )
        if aliases and aliases not in known:
            known.add(aliases)
            rules.append((raw, aliases))
    return rules


def _blocked_rules() -> list[tuple[str, tuple[str, ...]]]:
    global _blocked_rules_cache
    text = str(_cfg("blocked_tags", "") or "")
    if text != _blocked_rules_cache[0]:
        _blocked_rules_cache = (text, _parse_blocked_tags(text))
    return _blocked_rules_cache[1]


def _comparable_tags(genres: Any) -> set[str]:
    keys: set[str] = set()
    for genre in _normalize_genre(genres):
        whole = _fold_tag(genre)
        if not whole:
            continue
        bare = _TAG_NAMESPACE_RE.sub("", whole)
        keys.update((whole, bare))
        keys.update(
            part.strip() for part in re.split(r"[/／、・·|]+", bare) if part.strip()
        )
    keys.discard("")
    return keys


def _blocked_tag_hit(genres: Any) -> str:
    """作品命中屏蔽标签时返回那条规则，没命中返回空字符串。"""
    rules = _blocked_rules()
    if not rules:
        return ""
    keys = _comparable_tags(genres)
    if not keys:
        return ""
    exact = _cfg_bool("blocked_tags_exact", True)
    for raw, aliases in rules:
        for alias in aliases:
            if (alias in keys) if exact else any(alias in key for key in keys):
                return raw
    return ""


def _is_blocked(row: Any) -> bool:
    return isinstance(row, dict) and bool(_blocked_tag_hit(row.get("genre")))


def _hidden_names(hidden: list[str]) -> str:
    names = list(dict.fromkeys(hidden))
    return "、".join(names[:5]) + ("等" if len(names) > 5 else "")


def _hidden_note(hidden: list[str]) -> str:
    if not hidden:
        return ""
    return f"另有 {len(hidden)} 部带屏蔽标签（{_hidden_names(hidden)}）的作品没有显示。"


def _all_hidden_message(hidden: list[str]) -> str:
    if not hidden:
        return ""
    return f"找到的 {len(hidden)} 部作品都带有屏蔽标签（{_hidden_names(hidden)}），已全部隐去。"


def _drop_blocked(rows: list[dict], hidden: list[str]) -> list[dict]:
    kept = []
    for row in rows:
        hit = _blocked_tag_hit(row.get("genre"))
        if hit:
            hidden.append(hit)
        else:
            kept.append(row)
    return kept


def _normalize_range(value: str) -> str:
    v = (value or "").strip()
    for key, aliases in _RANGE_ALIASES.items():
        if v.lower() in aliases or v.lower() == key:
            return key
    return "day"


_SOURCE_FILTERS_TTL = 30 * 60
_source_filters_cache: dict[str, tuple[float, int, list[dict] | None]] = {}
# 最近一次热榜用到的榜单筛选：源 ID -> {"ok": 是否按日/周/月取榜, "filters": 筛选项摘要}
_ranking_status: dict[str, dict[str, Any]] = {}


def _source_filter_list(source_id: str) -> list[dict] | None:
    """读取漫画源当前的筛选项列表（名称和选项），缓存 30 分钟；读不到返回 None。"""
    sid = str(source_id)
    if not re.fullmatch(r"-?[0-9]+", sid):
        return None
    now = time.monotonic()
    with _cache_lock:
        generation = _cache_generation
        cached = _source_filters_cache.get(sid)
        if cached and cached[1] == generation and now - cached[0] < (
            30 if cached[2] is None else _SOURCE_FILTERS_TTL
        ):
            return cached[2]
    try:
        data = _gql(
            """query SourceFilters($id: LongString!) {
              source(id: $id) { filters {
                __typename
                ... on SelectFilter { name values }
                ... on SortFilter { name values }
              } }
            }""",
            {"id": sid},
            timeout=max(20, _request_timeout()),
        )
        nodes = ((data.get("data") or {}).get("source") or {}).get("filters")
        filters = (
            [
                {
                    "type": str(node.get("__typename") or ""),
                    "name": str(node.get("name") or ""),
                    "values": [str(value) for value in node.get("values") or []],
                }
                if isinstance(node, dict) else {}
                for node in nodes
            ]
            if isinstance(nodes, list)
            else None
        )
    except Exception as exc:
        logger.warning("suwayomi: 读取漫画源 %s 的筛选项失败: %s", sid, exc)
        filters = None
    with _cache_lock:
        if generation == _cache_generation:
            _source_filters_cache[sid] = (time.monotonic(), generation, filters)
            return filters
    return None


def _filters_summary(filters: list[dict] | None) -> str:
    if not filters:
        return "没有读到筛选项"
    parts = []
    for item in filters:
        if item.get("type") in ("SelectFilter", "SortFilter"):
            parts.append(f"{item['name']}（{' / '.join(item['values'][:6])}）")
    return "；".join(parts)[:300] or "没有可选择的筛选项"


def _trending_filters(
    source_id: str, range_key: str, adapter: SourceAdapter | None = None
) -> list[dict] | None:
    """专门适配的源：按它当前的筛选项，找出日/周/月热榜要用的筛选；找不到返回 None。"""
    adapter = adapter or adapter_by_id(source_id, _adapters())
    if adapter is None or not adapter.ranking:
        return None
    filters = _source_filter_list(source_id)
    changes = (
        resolve_filters(adapter.ranking, filters, _RANGE_VALUES.get(range_key, 1))
        if filters
        else None
    )
    _ranking_status[str(source_id)] = {
        "ok": changes is not None,
        "filters": "" if changes is not None else _filters_summary(filters),
    }
    return changes


def _fetch_source_manga(
    source: dict,
    typ: str,
    query: str | None = None,
    filters: list | None = None,
    max_pages: int = 1,
) -> list[dict]:
    page = 1
    collected: list[dict] = []
    while True:
        mangas, has_next = _fetch_source_page(source, typ, page, query, filters)
        collected.extend(mangas)
        if page >= max_pages or not has_next or not mangas:
            break
        page += 1
    return collected


def _fetch_source_page(
    source: dict,
    typ: str,
    page: int,
    query: str | None = None,
    filters: list | None = None,
) -> tuple[list[dict], bool]:
    """读取漫画源的一页结果，返回这一页的作品和是否还有下一页。"""
    input_data: dict[str, Any] = {
        "source": str(source.get("id") or ""),
        "type": typ,
        "page": page,
        "filters": filters or [],
    }
    if typ == "SEARCH":
        q = query or ""
        adapter = _adapter_for_source(source)
        if adapter and adapter.simplify_cjk_query and any(
            0x4E00 <= ord(ch) <= 0x9FFF or 0x3400 <= ord(ch) <= 0x4DBF for ch in q
        ):
            # E 站用简中翻译库反查英文 tag：先把繁体和标点归一成简中再发给源站
            q = _normalize_tag_query(q)
        input_data["query"] = q
    data = _gql(
        """mutation FetchSourceManga($input: FetchSourceMangaInput!) {
  fetchSourceManga(input: $input) {
    hasNextPage
    mangas { id url title thumbnailUrl artist author genre description meta { key value } }
  }
}""",
        {"input": input_data},
        timeout=max(40, _request_timeout()),
    )
    payload = (data.get("data") or {}).get("fetchSourceManga") or {}
    mangas = payload.get("mangas") or []
    if isinstance(mangas, dict):
        mangas = mangas.get("nodes") or []
    return list(mangas), bool(payload.get("hasNextPage"))


def _cached_manga_and_chapters(manga_id: int) -> dict | None:
    with _cache_lock:
        cached = _chapter_cache.get(manga_id)
        if cached is not None and cached[0] > time.monotonic():
            return cached[1]
        _chapter_cache.pop(manga_id, None)
    return None


def _fetch_manga_card_metadata(manga_id: Any) -> dict:
    """Read metadata for a card without refreshing the chapter list.

    Args:
        manga_id: Suwayomi manga ID.

    Returns:
        Cached or stored manga metadata, or an empty dict for a missing record.
    """
    mid = int(manga_id)
    if cached := _cached_manga_and_chapters(mid):
        if manga := cached.get("manga"):
            return manga
    data = _gql(
        """query MangaCard($id: Int!) {
  manga(id: $id) { id title thumbnailUrl author artist genre status description }
}""",
        {"id": mid},
    )
    manga = (data.get("data") or {}).get("manga")
    return manga if isinstance(manga, dict) else {}


def _fetch_manga_and_chapters(manga_id: Any, use_cache: bool = True) -> dict:
    mid = int(manga_id)
    if use_cache and (cached := _cached_manga_and_chapters(mid)) is not None:
        return cached
    with _cache_lock:
        generation = _cache_generation
    data = _gql(
        """mutation FetchMangaAndChapters($input: FetchMangaAndChaptersInput!) {
  fetchMangaAndChapters(input: $input) {
  manga { id title thumbnailUrl author artist genre status description meta { key value } }
    chapters { id name sourceOrder chapterNumber scanlator pageCount }
  }
}""",
        {
            "input": {
                "id": mid,
                "fetchManga": True,
                "fetchChapters": True,
            }
        },
        timeout=max(90, _request_timeout()),
    )
    payload = (data.get("data") or {}).get("fetchMangaAndChapters")
    if not isinstance(payload, dict):
        raise RuntimeError("Suwayomi 没有返回漫画章节数据。")
    result = {
        "manga": payload.get("manga") or {},
        "chapters": payload.get("chapters") or [],
    }
    manga = result["manga"]
    if manga and not manga.get("genre"):
        manga["genre"] = []
    pages = _page_count(manga)
    if pages is not None:
        if not manga.get("meta"):
            manga["meta"] = [{"key": "pageCount", "value": str(pages)}]
        _save_page_count_meta(mid, pages)
    with _cache_lock:
        if generation == _cache_generation:
            _chapter_cache.pop(mid, None)
            _chapter_cache[mid] = (time.monotonic() + _CHAPTER_CACHE_TTL, result)
            while len(_chapter_cache) > 120:
                _chapter_cache.pop(next(iter(_chapter_cache)))
    return result


def _fetch_chapter_pages(chapter_id: Any, timeout: float | None = None) -> list[str]:
    data = _gql(
        """mutation FetchChapterPages($input: FetchChapterPagesInput!) {
  fetchChapterPages(input: $input) { pages }
}""",
        {"input": {"chapterId": int(chapter_id)}},
        timeout=timeout or max(50, _request_timeout()),
    )
    return (data.get("data") or {}).get("fetchChapterPages", {}).get("pages") or []


def _enqueue_chapter_download(chapter_id: Any, timeout: float) -> None:
    _gql(
        """mutation Enqueue($input: EnqueueChapterDownloadInput!) {
  enqueueChapterDownload(input: $input) { clientMutationId }
}""",
        {"input": {"id": int(chapter_id)}},
        timeout=timeout,
    )


def _start_downloader(timeout: float) -> None:
    try:
        _gql(
            """mutation StartDownloader($input: StartDownloaderInput!) {
  startDownloader(input: $input) { clientMutationId }
}""",
            {"input": {}},
            timeout=timeout,
        )
    except Exception:
        # 下载器可能在服务端继续执行，超时不代表失败，交给轮询判断。
        pass


def _ensure_chapter_pages(chapter_id: Any, max_wait: int = 180) -> list[str]:
    if max_wait <= 0:
        return []
    deadline = time.monotonic() + max_wait
    pages = _fetch_chapter_pages(chapter_id, timeout=min(40, max_wait))
    if pages:
        return pages
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return []
    try:
        _enqueue_chapter_download(chapter_id, timeout=min(30, remaining))
    except Exception as exc:
        logger.warning("Suwayomi enqueue for chapter %s failed: %s", chapter_id, exc)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return []
    _start_downloader(timeout=min(10, remaining))

    delay = 1.0
    while (remaining := deadline - time.monotonic()) > 0:
        time.sleep(min(delay, remaining))
        if (remaining := deadline - time.monotonic()) <= 0:
            break
        pages = _fetch_chapter_pages(chapter_id, timeout=min(20, remaining))
        if pages:
            return pages
        delay = min(delay * 2, 5)
    return []


def _chapter_pref_score(chapter: dict) -> int:
    text = " ".join(
        str(chapter.get(k) or "") for k in ("name", "scanlator", "realUrl", "url")
    )
    score = 0
    if "熟肉" in text:
        score += 4
    if any(word in text for word in _extras().chapter_bonus):
        score += 3
    if any(tok in text for tok in ("中文", "汉化", "漢化", "翻譯", "翻译")):
        score += 2
    if any(tok in text for tok in ("简体", "簡體", "繁体", "繁體")):
        score += 1
    return score


def _chapter_sort_key(chapter: dict, index: int) -> tuple:
    so = chapter.get("sourceOrder")
    if so is None:
        so = index + 1
    try:
        so = float(so)
    except (TypeError, ValueError):
        so = index + 1
    cn = chapter.get("chapterNumber")
    try:
        cn = float(cn)
    except (TypeError, ValueError):
        cn = float("inf")
    return (cn, so)


def _directory_chapter_key(item: tuple[int, dict]) -> tuple[float, bool, float]:
    index, chapter = item
    number, source_order = _chapter_sort_key(chapter, index)
    name = str(chapter.get("name") or "").lstrip()
    alternate = name.startswith(
        ("其它汉化版", "其他汉化版", "其它漢化版", "其他漢化版")
    )
    if not math.isfinite(number) or number < 0:
        return float("inf"), False, index
    return number, alternate, source_order if math.isfinite(source_order) else index


def _pick_first_chapter(chapters: list[dict]) -> dict:
    if not chapters:
        raise RuntimeError("该漫画没有可用章节")
    ordered = sorted(enumerate(chapters), key=lambda t: _chapter_sort_key(t[1], t[0]))
    first = ordered[0][1]
    first_num = first.get("chapterNumber")
    if first_num is not None and first_num not in (-1, -1.0):
        group = [c for _, c in ordered if c.get("chapterNumber") == first_num]
    else:
        first_order = first.get("sourceOrder")
        group = [c for _, c in ordered if c.get("sourceOrder") == first_order]
        if not group:
            group = [first]
    if first_num is not None and first_num not in (None, -1, -1.0):
        group = [c for _, c in ordered if c.get("chapterNumber") == first_num]
    best = min(
        group,
        key=lambda c: (
            -_chapter_pref_score(c),
            c.get("sourceOrder") is None,
            c.get("sourceOrder") or 0,
        ),
    )
    return best


def _chapter_number(chapter: dict) -> float | None:
    try:
        number = float(chapter.get("chapterNumber"))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _chapter_label(chapter: dict, index: int) -> str:
    number = _chapter_number(chapter)
    if number is None:
        return f"第{index + 1}话"
    return f"第{int(number) if number.is_integer() else number}话"


def _sanitize_filename(name: str, max_len: int = 80) -> str:
    clean = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name or "").strip(" .")
    clean = re.sub(r"\s+", " ", clean)
    if not clean:
        clean = "漫画"
    return clean[:max_len].rstrip(" .")


def _build_pdf(page_paths: list[Path], out_path: Path) -> None:
    images = []
    for p in page_paths:
        im = PILImage.open(p)
        if im.mode != "RGB":
            im = im.convert("RGB")
        images.append(im)
    if not images:
        raise RuntimeError("没有可写入 PDF 的页面")
    images[0].save(
        out_path,
        "PDF",
        save_all=True,
        append_images=images[1:],
        resolution=100.0,
    )
    for im in images:
        im.close()


def _build_zip(page_paths: list[Path], out_path: Path) -> None:
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in page_paths:
            zf.write(p, p.name)


def _find_extension(data: bytes, fallback: str = "jpg") -> str:
    if data[:4] == b"\x89PNG":
        return "png"
    if data[:2] == b"\xff\xd8":
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return fallback


@_protect_transfer_cache
def _download_pages(page_paths: list[str], dest_dir: Path) -> list[Path]:
    """并发拉取章节页面（默认 4 线程），保持返回顺序与传入一致。"""
    concurrency = max(1, int(_cfg("download_concurrency", 4) or 4))
    base_url = f"{_suwayomi_url()}/"

    def fetch_one(item: tuple[int, str]) -> Path:
        idx, path = item
        url = urllib.parse.urljoin(base_url, path.lstrip("/"))
        data = _http_bytes(url, timeout=max(60, _request_timeout()))
        ext = _find_extension(data)
        out = dest_dir / f"{idx:04d}.{ext}"
        out.write_bytes(data)
        return out

    if concurrency <= 1 or len(page_paths) <= 1:
        return [fetch_one(t) for t in enumerate(page_paths, 1)]
    workers = min(concurrency, max(1, len(page_paths)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(fetch_one, enumerate(page_paths, 1)))


def _event_from_context(context: Any) -> Any | None:
    try:
        agent_ctx = getattr(context, "context", None)
        event = getattr(agent_ctx, "event", None) if agent_ctx else None
        if event is None and agent_ctx is not None:
            event = getattr(getattr(agent_ctx, "context", None), "event", None)
        if event is None and agent_ctx is not None:
            extra = getattr(agent_ctx, "extra", None) or {}
            if isinstance(extra, dict):
                event = extra.get("event")
        return event
    except Exception:
        return None


def _session_umo(event: Any) -> str:
    if event is None:
        return ""
    try:
        umo = getattr(event, "unified_msg_origin", "") or ""
        if ":" in umo:
            return umo
    except Exception:
        pass
    try:
        sid = event.get_session_id()
        if sid:
            return str(sid)
    except Exception:
        pass
    return ""


def _remember_search_results(session: str, results: list) -> None:
    if session:
        _recent_search_results[session] = [dict(r) for r in results]
        while len(_recent_search_results) > 8:
            _recent_search_results.pop(next(iter(_recent_search_results)))


def _remember_library_nodes(session: str, nodes: list) -> None:
    """把书架 list/random 展示的漫画写入最近候选，让 suwayomi_download/read 能用 search_index 解析。"""
    if not session:
        return
    rows = []
    for nd in nodes:
        rows.append(
            {
                "id": nd.get("id"),
                "title": nd.get("title") or "",
                "source_label": _source_label(nd.get("source") or {}),
                "thumbnailUrl": nd.get("thumbnailUrl") or "",
                "author": nd.get("author") or "",
                "artist": nd.get("artist") or "",
                "genre": nd.get("genre") or [],
                "description": nd.get("description") or "",
                "meta": nd.get("meta") or [],
            }
        )
    _remember_search_results(session, rows)


def _resolve_search_result(session: str, index: Any) -> dict | None:
    try:
        idx = int(index)
    except (TypeError, ValueError):
        return None
    stored = _recent_search_results.get(session or "")
    if not stored or idx < 1 or idx > len(stored):
        return None
    return stored[idx - 1]


def _set_in_library(manga_id: Any, in_library: bool) -> bool:
    """把漫画加入/移出 Suwayomi 书架。"""
    data = _gql(
        "mutation UpdateManga($input: UpdateMangaInput!) "
        "{ updateManga(input: $input) { manga { id inLibrary } } }",
        {"input": {"id": int(manga_id), "patch": {"inLibrary": in_library}}},
    )
    res = (data.get("data") or {}).get("updateManga") or {}
    manga = res.get("manga") or {}
    return manga.get("id") is not None


def _resolve_manga_ids(works: str, session: str, allow_id: bool = False) -> list:
    """把作品标识（候选编号/数字ID）解析成 manga_id 列表，支持批量。
    allow_id=False 时纯数字只认候选编号，解析不到不兜底成作品 ID。"""
    ids: list = []
    seen: set = set()
    for part in re.split(r"[,，、\s]+", (works or "").strip()):
        if not part:
            continue
        mid = None
        m = re.fullmatch(r"第?(\d+)条?", part)
        if m:
            r = _resolve_search_result(session, int(m.group(1)))
            if r:
                mid = r.get("id")
            else:
                n = int(m.group(1))
                if not allow_id or n <= 50:
                    continue  # 候选编号解析不到，不兜底成作品 ID
        if mid is None:
            m = re.fullmatch(r"(\d+)", part)
            if m:
                mid = int(m.group(1))
        if mid is None:
            continue
        if mid not in seen:
            seen.add(mid)
            ids.append(mid)
    return ids


def _fetch_library_mangas(max_items: int = 500) -> list[dict]:
    data = _gql(
        f"query {{ mangas(condition: {{ inLibrary: true }}, first: {max_items:d}) "
        "{ nodes { id title thumbnailUrl author artist genre description "
        "meta { key value } source { displayName } chapters { totalCount } } totalCount } }",
    )
    mangas = (data.get("data") or {}).get("mangas") or {}
    return mangas.get("nodes") or []


def _clean_description_multiline(
    text: Any, max_chars: int = _SYNOPSIS_MAX_CHARS
) -> str:
    """清洗简介但保留换行（用于卡片简介多行展示）。"""
    if not text or max_chars <= 0:
        return ""
    cleaned = _SCRIPT_STYLE_RE.sub(" ", str(text))
    cleaned = _BLOCK_TAG_RE.sub("\n", cleaned)
    cleaned = _HTML_TAG_RE.sub("", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n\s*\n+", "\n\n", cleaned).strip()
    if _PLACEHOLDER_DESC_RE.match(cleaned):
        return ""
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip() + "…"
    return cleaned


def _library_meta(manga: dict, include_creator: bool = False) -> str:
    parts = [f"ID {manga.get('id')}"]
    chapter_count = (manga.get("chapters") or {}).get("totalCount")
    source = (manga.get("source") or {}).get("displayName") or ""
    if _is_page_based(source):
        pages = _page_count(manga)
        parts.append(f"{pages} 页" if pages is not None else "页数未知")
    else:
        parts.append(f"{chapter_count} 话" if chapter_count is not None else "章节未知")
    if include_creator:
        parts.extend(
            part for part in (str(manga.get("author") or "").strip(), source) if part
        )
    return " · ".join(parts)


async def _send_library_card(
    session: str,
    nodes: list[dict],
    summary: str,
    heading: str,
    *,
    show_creator: bool = False,
) -> bool:
    rows = [
        {
            **manga,
            "index": index,
            "detail": _library_meta(manga, include_creator=show_creator),
            "tags": _normalize_genre(manga.get("genre")),
        }
        for index, manga in enumerate(nodes, 1)
    ]
    return await _send_collection_cards(
        session,
        "书架",
        heading,
        summary,
        rows,
        footer="回复作品编号，查看章节或开始阅读",
    )


def _episode_count(chapters: list[dict]) -> int:
    """话数：按章节号去重（同一话的不同汉化版只算一次）；都没有章节号时按条数算。"""
    numbers = {_chapter_number(chapter) for chapter in chapters}
    numbers.discard(None)
    return len(numbers) if numbers else len(chapters)


def _apply_cached_search_metadata(results: list[dict]) -> None:
    for result in results:
        if not (manga_id := str(result.get("id") or "")).isdecimal():
            continue
        if (payload := _cached_manga_and_chapters(int(manga_id))) is not None:
            result["chapter_count"] = _episode_count(payload["chapters"])
            _merge_manga_meta(result, payload["manga"])


_SEARCH_COUNT_BUDGET = 8.0
_DIRECTORY_SYNOPSIS_CHARS = 200
_SEARCH_COUNT_WORKERS = 4


def _apply_search_chapter_counts(results: list[dict], budget: float | None = None) -> None:
    """给搜索结果补上话数：先用缓存，没有的并发向 Suwayomi 读取章节，最多等 budget 秒。

    源站搜索接口不返回章节，这里与打开目录走同一个读取函数，读到的结果也会进缓存，
    接着查看目录或阅读会更快。超时未读完的作品不显示话数，后台读取会继续完成并写入缓存。
    """
    _apply_cached_search_metadata(results)
    missing = [
        result for result in results
        if "chapter_count" not in result and str(result.get("id") or "").isdecimal()
    ]
    if not missing:
        return
    pool = ThreadPoolExecutor(max_workers=min(_SEARCH_COUNT_WORKERS, len(missing)))
    futures = {
        pool.submit(_fetch_manga_and_chapters, int(result["id"]), True): result
        for result in missing
    }
    try:
        done, _ = wait(
            futures, timeout=_SEARCH_COUNT_BUDGET if budget is None else budget
        )
        for future in done:
            result = futures[future]
            try:
                payload = future.result()
            except Exception as exc:
                if not isinstance(exc, TimeoutError):
                    logger.debug("suwayomi: 读取搜索结果章节失败 %s: %s", result.get("id"), exc)
                continue
            result["chapter_count"] = _episode_count(payload["chapters"])
            _merge_manga_meta(result, payload["manga"])
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _apply_search_metadata(
    results: list[dict], chapter_counts: bool, *, deadline: float | None = None
) -> None:
    budget = None if deadline is None else deadline - time.monotonic()
    if chapter_counts and (budget is None or budget > 0):
        _apply_search_chapter_counts(results, budget)
    else:
        _apply_cached_search_metadata(results)


async def _fetch_thumbnail(result: dict) -> Path | None:
    thumb = (result.get("thumbnailUrl") or result.get("thumbnail_url") or "").strip()
    if not thumb:
        return None
    url = urllib.parse.urljoin(f"{_suwayomi_url()}/", thumb.lstrip("/"))
    dest = _data_dir() / "thumbs" / f"{uuid4().hex}.img"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        worker = asyncio.create_task(asyncio.to_thread(_http_download, url, dest))
        await asyncio.shield(worker)
        return dest
    except asyncio.CancelledError:
        # The thread can finish writing after the caller has been cancelled.
        def discard_thumbnail(task: asyncio.Task) -> None:
            if not task.cancelled():
                task.exception()
            _cleanup_paths([dest])

        worker.add_done_callback(discard_thumbnail)
        raise
    except Exception as exc:
        logger.warning("suwayomi: thumbnail fetch failed: %s", exc)
        _cleanup_paths([dest])
        return None


def _cover_bytes(result: dict) -> bytes | None:
    thumb = str(result.get("thumbnailUrl") or result.get("thumbnail_url") or "").strip()
    if not thumb:
        return None
    url = urllib.parse.urljoin(f"{_suwayomi_url()}/", thumb.lstrip("/"))
    try:
        return _http_bytes(url, timeout=max(20, _request_timeout()))
    except Exception as exc:
        logger.warning("Suwayomi cover download failed: %s", exc)
        return None


def _merge_manga_meta(manga: dict, payload_manga: dict) -> None:
    for key in (
        "title",
        "thumbnailUrl",
        "thumbnail_url",
        "author",
        "artist",
        "status",
        "description",
    ):
        if not manga.get(key) and payload_manga.get(key):
            manga[key] = payload_manga[key]
    if not manga.get("meta") and payload_manga.get("meta"):
        manga["meta"] = payload_manga["meta"]
    if not manga.get("genre") and payload_manga.get("genre"):
        manga["genre"] = payload_manga["genre"]


async def _send_drawn_cards(
    session: str,
    renderer: Callable[..., list[bytes]],
    *args: Any,
    before_send: Callable[[], None] | None = None,
    **options: Any,
) -> bool:
    ctx = _plugin_context
    if not ctx or not session:
        return False
    card_options = _card_options(
        session, options.pop("style", None), options.pop("cover_mode", None)
    )
    try:
        images = await asyncio.to_thread(
            renderer,
            *args,
            background=_badge_color(),
            number_color=_badge_text_color(),
            **card_options,
            **options,
        )
        if not images:
            return False
        result = MessageEventResult()
        result.chain = [Image.fromBytes(image) for image in images]
        if before_send is not None:
            before_send()
        return await ctx.send_message(session, result) is not False
    except _SubscriptionPushDeferred:
        raise
    except Exception as exc:
        logger.warning("Suwayomi local card rendering or delivery failed: %s", exc)
        return False


_COLLECTION_ROWS_PER_MESSAGE = 3 * WORKS_PER_CARD


async def _send_collection_cards(
    session: str,
    section: str,
    heading: str,
    summary: str,
    rows: list[dict],
    *,
    footer: str = "",
    before_send: Callable[[], None] | None = None,
) -> bool:
    if not _plugin_context or not session or not rows:
        return False

    slots = asyncio.Semaphore(4)
    show_covers = _card_options(session)["cover_mode"] != "hidden"

    async def load_cover(row: dict) -> dict:
        if not show_covers or not (row.get("thumbnailUrl") or row.get("thumbnail_url")):
            return row
        async with slots:
            return {**row, "cover": await asyncio.to_thread(_cover_bytes, row)}

    page_count = (len(rows) + WORKS_PER_CARD - 1) // WORKS_PER_CARD
    rows_per_message = _COLLECTION_ROWS_PER_MESSAGE
    for offset in range(0, len(rows), rows_per_message):
        entries = await asyncio.gather(
            *(load_cover(row) for row in rows[offset : offset + rows_per_message])
        )
        if not await _send_drawn_cards(
            session,
            render_collection_cards,
            section,
            heading,
            summary,
            entries,
            footer=footer,
            first_page=offset // WORKS_PER_CARD + 1,
            page_count=page_count,
            before_send=before_send,
        ):
            return False
    return True


async def _send_subscription_notice(
    session: str,
    heading: str,
    summary: str,
    manga: dict,
    chapters: tuple[str, ...] = (),
    *,
    before_send: Callable[[], None] | None = None,
) -> bool:
    if not _plugin_context or not session:
        return False
    details = [
        manga.get("source_label"),
        manga.get("author") or manga.get("artist"),
        f"ID {manga['id']}" if manga.get("id") else None,
    ]
    item = {
        "title": manga.get("title"),
        "detail": " · ".join(str(value) for value in details if value),
        "status": _status_text(str(manga.get("status") or "UNKNOWN")),
        "tags": _normalize_genre(manga.get("genre")),
        "synopsis": _clean_description_multiline(manga.get("description")),
        "cover": (
            await asyncio.to_thread(_cover_bytes, manga)
            if _card_options(session)["cover_mode"] != "hidden"
            else None
        ),
    }
    return await _send_drawn_cards(
        session,
        render_subscription_notice,
        heading,
        summary,
        item,
        chapters,
        before_send=before_send,
    )


_page_meta_saved: set = set()


def _page_count(result: dict) -> int | None:
    return read_page_count(result)


def _save_page_count_meta(manga_id: Any, pages: int) -> None:
    """把页数写入 Suwayomi 作品 meta（key=pageCount），供所有卡片读取。"""
    try:
        mid = int(manga_id)
    except (TypeError, ValueError):
        return
    if mid <= 0 or mid in _page_meta_saved:
        return
    try:
        _gql(
            """mutation SetMangaMeta($input: SetMangaMetaInput!) {
  setMangaMeta(input: $input) { clientMutationId }
}""",
            {
                "input": {
                    "meta": {"mangaId": mid, "key": "pageCount", "value": str(pages)}
                }
            },
            timeout=max(30, _request_timeout()),
        )
        _page_meta_saved.add(mid)
    except Exception as exc:
        logger.warning("suwayomi: set pageCount meta for manga %s failed: %s", mid, exc)


def _artist_tag_matches(genre: Any, query: Any) -> bool:
    """有些源（如 E 站）的画师只以 artist: 标签出现（英文原文或翻译后的中文名）。"""
    q = _normalize_artist_query(query)
    if not q:
        return False
    for g in _normalize_genre(genre):
        gs = str(g)
        if not gs.startswith("artist:"):
            continue
        value = gs.split(":", 1)[1]
        vn = (
            value.lower().translate(_TAG_TRAD_TO_SIMPLE).translate(_KANA_SMALL_TO_LARGE)
        )
        qn = q.lower().translate(_TAG_TRAD_TO_SIMPLE).translate(_KANA_SMALL_TO_LARGE)
        if qn == vn or qn in vn or vn in qn:
            return True
    return False


def _manga_meta(result: dict, source_note: str = "") -> str:
    meta: list[str] = []
    if code := result.get("code"):
        meta.append(f"编号：{code}")
    cc = result.get("chapter_count")
    if _is_page_based(result.get("source_label")):
        p = _page_count(result)
        if p is None:
            chapters = result.get("chapters")
            if chapters and len(chapters) > 1:
                p = len(chapters)
            elif cc is not None and cc and cc > 1:
                p = cc
        meta.append(f"页数：{p if p is not None else '未知'}")
    else:
        if cc is not None:
            meta.append(f"章节：{cc}")
        else:
            chapters = result.get("chapters")
            meta.append(f"章节：{len(chapters) if chapters else '未知'}")
    if result.get("author"):
        meta.append(f"作者：{result['author']}")
    if result.get("artist"):
        meta.append(f"画师：{result['artist']}")
    tags = _normalize_genre(result.get("genre"))
    if tags:
        meta.append("标签：" + "、".join(str(t) for t in tags[:12]))
    source_text = result.get("source_label") or "未知源"
    if source_note:
        source_text += source_note
    elif _is_untranslated(result):
        source_text += "（未汉化）"
    meta.append(f"来源：{source_text}")
    return " ｜ ".join(meta)


def _format_search_line(index: int, result: dict, source_note: str = "") -> str:
    head = f"{index}. {result.get('title') or '未命名漫画'}"
    return head + "\n" + "   " + _manga_meta(result, source_note)


async def _send_search_message(
    session: str, groups: list[dict], subtitle: str = ""
) -> None:
    ctx = _plugin_context
    if not ctx or not session:
        return
    entries = [(group, result) for group in groups for result in group["results"]]
    if not entries:
        return
    _remember_search_results(session, [result for _, result in entries])
    cover_slots = asyncio.Semaphore(4)
    show_covers = _card_options(session)["cover_mode"] != "hidden"

    if _result_cards_enabled():

        async def card_row(group: dict, result: dict) -> dict:
            cover = None
            if show_covers:
                async with cover_slots:
                    cover = await asyncio.to_thread(_cover_bytes, result)
            source = str(result.get("source_label") or "未知源")
            if source_note := group.get("source_note"):
                source += source_note
            elif _is_untranslated(result):
                source += "（未汉化）"
            count = result.get("chapter_count")
            if _is_page_based(result.get("source_label")):
                pages = _page_count(result)
                count_label = f"{pages} 页" if pages is not None else ""
            else:
                count_label = f"{count} 话" if count is not None else ""
            return {
                **result,
                "source_label": source,
                "tags": _normalize_genre(result.get("genre")),
                "count_label": count_label,
                "cover": cover,
            }

        rows = await asyncio.gather(
            *(card_row(group, result) for group, result in entries)
        )
        heading = subtitle or groups[0].get("header") or "漫画"
        if await _send_drawn_cards(session, render_search_cards, heading, rows):
            return

    paths: list[Path] = []

    async def load_thumbnail(result: dict) -> Path | None:
        async with cover_slots:
            path = await _fetch_thumbnail(result)
            if path is not None:
                paths.append(path)
            return path

    try:
        thumbnails = iter(
            await asyncio.gather(*(load_thumbnail(result) for _, result in entries))
            if show_covers
            else [None] * len(entries)
        )
        chain = []
        index = 0
        for group in groups:
            if header := group.get("header"):
                chain.append(Plain(header))
            for result in group["results"]:
                index += 1
                chain.append(
                    Plain(
                        _format_search_line(index, result, group.get("source_note", ""))
                    )
                )
                if thumb := next(thumbnails):
                    chain.append(Image.fromFileSystem(str(thumb)))
        message = MessageEventResult()
        message.chain = chain
        await ctx.send_message(session, message)
    finally:
        _cleanup_paths(paths)


def _normalize_search_type(value: Any) -> str:
    v = str(value or "").strip().lower()
    aliases = {
        "auto": "auto",
        "title": "title",
        "标题": "title",
        "漫画名": "title",
        "作品名": "title",
        "名字": "title",
        "名称": "title",
        "tag": "tag",
        "标签": "tag",
        "author": "author",
        "作者": "author",
        "artist": "artist",
        "画师": "artist",
        "漫画家": "artist",
        "code": "code",
        "编号": "code",
    }
    for adapter in _adapters():
        if adapter.code_search and v in adapter.code_search.aliases:
            return "code"
    return aliases.get(v, "auto")


def _result_identity(result: dict) -> str:
    return f"{result.get('source_id') or ''}:{result.get('id') or ''}"


def _load_tag_search_state() -> tuple[dict, set]:
    state = _read_state()
    pools = state.get("tag_pools")
    if not isinstance(pools, dict):
        pools = {}
    seen_raw = state.get("seen_ids")
    if isinstance(seen_raw, list):
        seen = {str(s) for s in seen_raw if str(s)}
    else:
        seen = set()
    return pools, seen


def _save_tag_search_state(pools: dict, seen: set) -> None:
    ordered = sorted(seen)
    cap = _seen_ids_max()
    if len(ordered) > cap:
        ordered = ordered[-cap:]
    _write_state({"tag_pools": pools, "seen_ids": ordered})


def _canonical_tag_pool_source(source_name: str) -> str:
    if not source_name or source_name == "全局":
        return "全局"
    source = _find_source(source_name)
    if source:
        return _source_label(source)
    return (source_name or "").strip() or "全局"


def _tag_pool_key(source_name: str, query: str) -> str:
    return f"{_canonical_tag_pool_source(source_name)}/{_normalize_tag_query(query)}"


def _build_tag_pool_candidates(
    query: str, source_name: str, *, source_errors: list[str] | None = None
) -> tuple[list[dict], list[str]]:
    if source_name and source_name != "全局":
        source = _find_source(source_name)
        if not source:
            raise RuntimeError(
                f"找不到漫画源“{source_name}”，可先调用 suwayomi_sources 查看可用源。"
            )
        sources = [source]
    else:
        sources = _source_order()
    collected: list[dict] = []
    learned: set[str] = set()
    for source in sources:
        try:
            results = _fetch_source_manga_trad_fallback(source, query, _TAG_POOL_PAGES)
        except Exception as exc:
            logger.warning(
                "suwayomi: tag pool source %s failed: %s", source.get("id"), exc
            )
            if source_errors is not None:
                source_errors.append(
                    f"{_source_label(source)}：{_connection_error_text(exc)}"
                )
            continue
        results = [r for r in results if _tag_matches(r.get("genre"), query)]
        label = _source_label(source)
        adapter = _adapter_for_source(source)
        results = [
            r
            for r in results
            if not _is_excluded_manga(label, _normalize_genre(r.get("genre")))
        ]
        for r in results:
            r["source_id"] = str(source.get("id") or "")
            r["source_label"] = label
            r["cn"] = bool(
                r.get("cn") or _is_chinese_manga(_normalize_genre(r.get("genre")), adapter)
            )
        collected.extend(results)
        for r in results:
            for part in _tag_parts(r.get("genre")):
                learned.add(part.lower().translate(_TAG_TRAD_TO_SIMPLE))
    if not collected:
        return [], sorted(learned)
    random.shuffle(collected)
    collected.sort(key=lambda r: 0 if r.get("cn") else 1)
    dedup: dict[str, dict] = {}
    order: list[str] = []
    for r in collected:
        ident = _result_identity(r)
        if ident not in dedup:
            dedup[ident] = r
            order.append(ident)
    return [dedup[i] for i in order], sorted(learned)


def _pick_search_pool_rows(
    pool: dict, seen: set[str], limit: int, chapter_counts: bool
) -> tuple[list[dict], list[str], int, bool]:
    all_items = pool.get("all") or []
    cursor = int(pool.get("cursor") or 0)
    selected: list[dict] = []
    hidden: list[str] = []
    deadline = time.monotonic() + _SEARCH_COUNT_BUDGET
    while cursor < len(all_items) and len(selected) < limit:
        batch = []
        missing = limit - len(selected)
        while cursor < len(all_items) and len(batch) < missing:
            row = all_items[cursor]
            cursor += 1
            if _result_identity(row) in seen:
                continue
            if hit := _blocked_tag_hit(row.get("genre")):
                hidden.append(hit)
                continue
            batch.append(dict(row))
        if batch:
            _apply_search_metadata(batch, chapter_counts, deadline=deadline)
            selected.extend(_drop_blocked(batch, hidden))
    return selected, hidden, cursor, cursor >= len(all_items)


def _take_tag_batch(
    query: str, source_name: str, limit: int, chapter_counts: bool = True
) -> tuple[list[dict], dict]:
    key = _tag_pool_key(source_name, query)
    with _search_state_lock:
        pools, seen = _load_tag_search_state()
        pool = pools.get(key)
    is_new = pool is None
    if is_new:
        candidates, learned = _build_tag_pool_candidates(query, source_name)
        with _search_state_lock:
            pools, seen = _load_tag_search_state()
            pool = pools.get(key)
            if pool is None:
                pool = {
                    "source": _canonical_tag_pool_source(source_name),
                    "keyword": (query or "").strip(),
                    "all": candidates,
                    "cursor": 0,
                    "learned_tags": learned,
                    "created_at": time.time(),
                    "updated_at": time.time(),
                }
                pools[key] = pool
                while len(pools) > _TAG_POOL_MAX:
                    pools.pop(next(iter(pools)))
                _save_tag_search_state(pools, seen)
                is_new = True
            else:
                is_new = False
    selected, hidden, i, exhausted = _pick_search_pool_rows(
        pool, seen, limit, chapter_counts
    )
    if not selected:
        with _search_state_lock:
            pools, seen = _load_tag_search_state()
            current = pools.get(key)
            if current is not None:
                current["cursor"] = i
                current["updated_at"] = time.time()
                _save_tag_search_state(pools, seen)
        if hidden:
            raise RuntimeError(
                f"标签「{query}」剩下的 {len(hidden)} 部候选都带有屏蔽标签"
                f"（{_hidden_names(hidden)}），已全部隐去。"
            )
        if exhausted:
            raise RuntimeError(
                f"标签「{query}」的候选已翻完一轮，可换一个关键词或更换漫画源。"
            )
        raise RuntimeError(f"没有找到带标签「{query}」的漫画。")
    with _search_state_lock:
        pools, seen = _load_tag_search_state()
        current = pools.get(key)
        if current is not None:
            current["cursor"] = i
            current["updated_at"] = time.time()
            pools.pop(key, None)
            pools[key] = current
        for r in selected:
            seen.add(_result_identity(r))
        _save_tag_search_state(pools, seen)
    return selected, {
        "kind": "tag",
        "label": query,
        "is_new": is_new,
        "exhausted": exhausted,
        "hidden": hidden,
    }


def _load_artist_search_state() -> tuple[dict, dict]:
    state = _read_state()
    pools = state.get("artist_pools")
    if not isinstance(pools, dict):
        pools = {}
    seen_by_pool: dict[str, set] = {}
    seen_raw = state.get("artist_seen_ids")
    if isinstance(seen_raw, dict):
        for key, raw_ids in seen_raw.items():
            if key not in pools:
                continue
            if isinstance(raw_ids, (list, tuple, set)):
                values = {str(s) for s in raw_ids if str(s)}
                if values:
                    seen_by_pool[str(key)] = values
    return pools, seen_by_pool


def _save_artist_search_state(pools: dict, seen_by_pool: dict) -> None:
    serialized: dict[str, list[str]] = {}
    cap = _seen_ids_max()
    for key in pools:
        values = seen_by_pool.get(key, set())
        ordered = sorted(str(v) for v in values if str(v))
        if len(ordered) > cap:
            ordered = ordered[-cap:]
        serialized[key] = ordered
    _write_state({"artist_pools": pools, "artist_seen_ids": serialized})


def _artist_pool_key(source_name: str, query: str) -> str:
    return f"{_canonical_tag_pool_source(source_name)}/{_normalize_artist_query(query)}"


def _build_artist_pool_candidates(
    query: str, source_name: str, *, source_errors: list[str] | None = None
) -> list[dict]:
    if source_name and source_name != "全局":
        source = _find_source(source_name)
        if not source:
            raise RuntimeError(
                f"找不到漫画源“{source_name}”，可先调用 suwayomi_sources 查看可用源。"
            )
        sources = [source]
    else:
        sources = _source_order()
    collected: list[dict] = []
    for source in sources:
        try:
            results = _fetch_source_manga_trad_fallback(
                source, query, _ARTIST_POOL_PAGES
            )
        except Exception as exc:
            logger.warning(
                "suwayomi: artist pool source %s failed: %s", source.get("id"), exc
            )
            if source_errors is not None:
                source_errors.append(
                    f"{_source_label(source)}：{_connection_error_text(exc)}"
                )
            continue
        label = _source_label(source)
        results = [
            r
            for r in results
            if _artist_matches(r.get("artist") or r.get("author"), query)
            or _artist_tag_matches(r.get("genre"), query)
        ]
        adapter = _adapter_for_source(source)
        def is_chinese(genres: list[str]) -> bool:
            if adapter and adapter.chinese_check:
                return adapter.chinese_check(genres)
            return _is_chinese_manga(genres, adapter)
        results = [
            r
            for r in results
            if is_chinese(_normalize_genre(r.get("genre")))
            and not _is_excluded_manga(label, _normalize_genre(r.get("genre")))
        ]
        for r in results:
            r["source_id"] = str(source.get("id") or "")
            r["source_label"] = label
            r["cn"] = True
        collected.extend(results)
    if not collected:
        return []
    dedup: dict[str, dict] = {}
    order: list[str] = []
    for r in collected:
        ident = _result_identity(r)
        if ident not in dedup:
            dedup[ident] = r
            order.append(ident)
    return [dedup[i] for i in order]


def _take_artist_batch(
    query: str, source_name: str, limit: int, chapter_counts: bool = True
) -> tuple[list[dict], dict]:
    query = _strip_artist_prefix(query) or query
    key = _artist_pool_key(source_name, query)
    with _search_state_lock:
        pools, seen_by_pool = _load_artist_search_state()
        pool = pools.get(key)
    is_new = pool is None
    if is_new:
        candidates = _build_artist_pool_candidates(query, source_name)
        if not candidates:
            raise RuntimeError(
                f"没有找到画师「{_normalize_artist_query(query)}」的汉化作品。"
            )
        with _search_state_lock:
            pools, seen_by_pool = _load_artist_search_state()
            pool = pools.get(key)
            if pool is None:
                pool = {
                    "source": _canonical_tag_pool_source(source_name),
                    "keyword": _normalize_artist_query(query),
                    "all": candidates,
                    "cursor": 0,
                    "created_at": time.time(),
                    "updated_at": time.time(),
                }
                pools[key] = pool
                seen_by_pool.setdefault(key, set())
                while len(pools) > _ARTIST_POOL_MAX:
                    old_key = next(iter(pools))
                    pools.pop(old_key, None)
                    seen_by_pool.pop(old_key, None)
                _save_artist_search_state(pools, seen_by_pool)
                is_new = True
            else:
                is_new = False
    selected, hidden, i, exhausted = _pick_search_pool_rows(
        pool, seen_by_pool.get(key, set()), limit, chapter_counts
    )
    if not selected:
        with _search_state_lock:
            pools, seen_by_pool = _load_artist_search_state()
            current = pools.get(key)
            if current is not None:
                current["cursor"] = i
                current["updated_at"] = time.time()
                _save_artist_search_state(pools, seen_by_pool)
        if hidden:
            raise RuntimeError(
                f"画师「{_normalize_artist_query(query)}」剩下的 {len(hidden)} 部作品都带有屏蔽标签"
                f"（{_hidden_names(hidden)}），已全部隐去。"
            )
        if exhausted:
            raise RuntimeError(
                f"画师「{_normalize_artist_query(query)}」的汉化作品已翻完一轮，"
                "可换个画师或更换漫画源。"
            )
        raise RuntimeError(
            f"没有找到画师「{_normalize_artist_query(query)}」的汉化作品。"
        )
    with _search_state_lock:
        pools, seen_by_pool = _load_artist_search_state()
        current = pools.get(key)
        if current is not None:
            current["cursor"] = i
            current["updated_at"] = time.time()
            pools.pop(key, None)
            pools[key] = current
        seen = seen_by_pool.setdefault(key, set())
        for r in selected:
            seen.add(_result_identity(r))
        _save_artist_search_state(pools, seen_by_pool)
    return selected, {
        "kind": "artist",
        "label": query,
        "is_new": is_new,
        "exhausted": exhausted,
        "hidden": hidden,
    }


def _group_tag_results(flat: list[dict], global_mode: bool) -> list[dict]:
    if not global_mode:
        return [{"header": None, "results": flat, "source_note": ""}]
    labels: list[str] = []
    try:
        for source in _source_order():
            label = _source_label(source)
            if label not in labels:
                labels.append(label)
    except Exception:
        pass
    for r in flat:
        label = r.get("source_label") or "未知源"
        if label not in labels:
            labels.append(label)
    groups = []
    for label in labels:
        results = [r for r in flat if (r.get("source_label") or "未知源") == label]
        if results:
            groups.append(
                {"header": f"【{label}】", "results": results, "source_note": ""}
            )
    return groups


def _search_worker(
    query: str,
    source_name: str,
    limit: int,
    is_trending: bool,
    range_key: str,
    search_type: str = "auto",
    chapter_counts: bool = True,
) -> tuple[list[dict], list[dict], dict]:
    search_type = _normalize_search_type(search_type)
    # 插件定义的作品编号直接交给负责的漫画源查询。
    code_adapter, codes = (None, None) if is_trending else _code_search_query(query)
    if codes:
        source_name = code_adapter.label
        search_type = "code"
    elif search_type == "code":
        code = next((a.code_search for a in _adapters() if a.code_search), None)
        raise RuntimeError(
            f"{code.prefix} 号搜索需要 {code.describe()}。" if code else "没有支持编号搜索的漫画源。"
        )
    elif search_type == "auto":
        artist_query = _strip_artist_prefix(query)
        if artist_query:
            query = artist_query
            search_type = "artist"
        else:
            search_type = "tag" if _is_probable_tag_query(query) else "title"
    meta: dict[str, Any] = {
        "kind": "trending" if is_trending else search_type,
        "label": (",".join(codes) if isinstance(codes, list) else (codes or query)),
        "code_label": code_adapter.code_search.display_name if code_adapter else "",
        "is_new": False,
        "exhausted": False,
    }
    # 直接点名的作品编号照常显示；其余搜索和热榜按屏蔽标签过滤。
    hidden: list[str] = []
    check_blocked = not codes
    # 热榜里真正按日/周/月取榜的源；其余源用的是源站的热门列表。
    ranked_sources: list[str] = []
    meta["ranked_sources"] = ranked_sources

    if search_type == "tag" and not is_trending and (hit := _blocked_tag_hit([query])):
        raise RuntimeError(
            f"「{query}」在屏蔽标签（{hit}）里。要搜这个标签，请先在管理面板「检索」页把它从屏蔽标签中移除。"
        )
    if search_type in ("tag", "artist") and not is_trending:
        take = _take_tag_batch if search_type == "tag" else _take_artist_batch
        flat, pool_meta = take(query, source_name, limit, chapter_counts)
        meta.update(pool_meta)
        return flat, _group_tag_results(flat, bool(source_name == "全局")), meta
    groups: list[dict] = []
    flat: list[dict] = []
    global_mode = not source_name or source_name == "全局"
    if global_mode:
        sources = _source_order()
        per_source = max(1, int(_cfg("global_search_per_source", 3) or 3))
    else:
        source = _find_source(source_name)
        if not source:
            raise RuntimeError(
                f"找不到漫画源“{source_name}”，可先调用 suwayomi_sources 查看可用源。"
            )
        sources = [source]
        per_source = limit

    per_source = min(per_source, limit)

    def fetch_candidates(
        source: dict,
    ) -> tuple[str, list[dict], Callable[[int], None] | None]:
        label = _source_label(source)
        adapter = _adapter_for_source(source)
        prefer_translated = bool(adapter and adapter.prefer_translated)
        paged: tuple[str, str | None, list | None] | None = None
        has_next = False
        try:
            if is_trending:
                results = []
                source_id = str(source.get("id") or "")
                ranking = _trending_filters(source_id, range_key, adapter)
                if ranking is not None:
                    # Suwayomi 取热门列表时不看筛选项，日/周/月榜要用空关键词加筛选项搜索。
                    try:
                        results, has_next = _fetch_source_page(source, "SEARCH", 1, "", ranking)
                    except Exception as exc:
                        logger.warning(
                            "suwayomi: 按榜单筛选读取 %s 失败，改用热门列表: %s",
                            source.get("id"),
                            exc,
                        )
                        results = []
                    if results:
                        paged = ("SEARCH", "", ranking)
                        ranked_sources.append(source_id)
                    else:
                        _ranking_status[source_id] = {
                            "ok": False,
                            "filters": "榜单筛选未能取得结果，已改用热门列表。",
                        }
                if not results:
                    paged = ("POPULAR", None, None)
                    results, has_next = _fetch_source_page(source, "POPULAR", 1)
            elif isinstance(codes, list):
                results = []
                for number in codes:
                    try:
                        matches = _fetch_source_manga(source, "SEARCH", query=number)
                    except Exception as exc:
                        logger.warning("Suwayomi search for %s failed: %s", number, exc)
                        continue
                    if matches and (matches[0].get("title") or "").strip():
                        results.append({**matches[0], "code": number})
            elif codes:
                results = _fetch_source_manga(source, "SEARCH", query=codes)
            else:
                paged = ("SEARCH", query, None)
                results, has_next = _fetch_source_page(source, "SEARCH", 1, query)
        except Exception as exc:
            if not global_mode:
                raise
            logger.warning(
                "Suwayomi global search for source %s failed: %s", source.get("id"), exc
            )
            return label, [], None

        candidates: list[dict] = []
        known: set[str] = set()
        blocked_here = 0

        def add(rows: list[dict]) -> None:
            nonlocal blocked_here
            for result in rows:
                identity = str(result.get("id") or "")
                if identity and identity in known:
                    continue
                known.add(identity)
                genres = _normalize_genre(result.get("genre"))
                if _is_excluded_manga(label, genres):
                    continue
                if check_blocked and (hit := _blocked_tag_hit(genres)):
                    hidden.append(hit)
                    blocked_here += 1
                    continue
                candidates.append(
                    {
                        **result,
                        "source_id": str(source.get("id") or ""),
                        "source_label": label,
                        "cn": bool(result.get("cn") or _is_chinese_manga(genres, adapter)),
                    }
                )

        page = 1

        def load_more(target: int) -> None:
            nonlocal page, has_next
            start = len(candidates)
            while (
                paged
                and has_next
                and len(candidates) < target
                and page <= _BLOCKED_EXTRA_PAGES
            ):
                page += 1
                try:
                    rows, has_next = _fetch_source_page(
                        source, paged[0], page, paged[1], paged[2]
                    )
                except Exception as exc:
                    logger.warning(
                        "Suwayomi refill page %s for source %s failed: %s",
                        page,
                        source.get("id"),
                        exc,
                    )
                    has_next = False
                    break
                if not rows:
                    has_next = False
                    break
                add(rows)
            if prefer_translated:
                candidates[start:] = sorted(
                    candidates[start:], key=lambda result: not result["cn"]
                )

        add(results)
        if blocked_here and len(candidates) < per_source:
            load_more(per_source + _BLOCKED_REFILL_SPARE)
        if prefer_translated:
            candidates.sort(key=lambda result: not result["cn"])
        return label, candidates, load_more if paged and has_next else None

    if global_mode and len(sources) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(sources))) as pool:
            by_source = list(pool.map(fetch_candidates, sources))
    else:
        by_source = [fetch_candidates(source) for source in sources]

    # Give each source a slot before taking a second result from any source.
    selected_by_source: list[list[dict]] = [[] for _ in by_source]
    remaining = limit
    for position in range(per_source):
        for (_, candidates, _), selected in zip(by_source, selected_by_source):
            if remaining and position < len(candidates):
                selected.append(candidates[position])
                remaining -= 1
        if not remaining:
            break

    picked = [row for selected in selected_by_source for row in selected]
    if not picked and not hidden:
        raise RuntimeError("没有找到匹配的漫画。")
    metadata_deadline = time.monotonic() + _SEARCH_COUNT_BUDGET
    _apply_search_metadata(picked, chapter_counts, deadline=metadata_deadline)
    if check_blocked:
        requested = [len(selected) for selected in selected_by_source]
        used = list(requested)
        selected_by_source = [_drop_blocked(rows, hidden) for rows in selected_by_source]
        if not global_mode and len(selected_by_source[0]) < requested[0]:
            requested[0] = limit
        for _ in range(_BLOCKED_REFILL_ROUNDS):
            extras = []
            for index, (_, candidates, load_more) in enumerate(by_source):
                missing = requested[index] - len(selected_by_source[index])
                if not missing:
                    continue
                start = used[index]
                end = start + missing
                if load_more is not None and end > len(candidates):
                    load_more(end)
                replacement = candidates[start:end]
                used[index] += len(replacement)
                if replacement:
                    extras.append((index, replacement))
            if not extras:
                break
            _apply_search_metadata(
                [row for _, replacement in extras for row in replacement],
                chapter_counts,
                deadline=metadata_deadline,
            )
            for index, replacement in extras:
                selected_by_source[index].extend(_drop_blocked(replacement, hidden))

    for (label, _, _), selected in zip(by_source, selected_by_source):
        if selected:
            flat.extend(selected)
            groups.append(
                {
                    "header": f"【{label}】" if global_mode else None,
                    "results": selected,
                    "source_note": "",
                }
            )
    meta["hidden"] = hidden
    if not flat:
        raise RuntimeError(_all_hidden_message(hidden) or "没有找到匹配的漫画。")
    return flat, groups, meta


def _format_search_return(
    query: str,
    flat: list[dict],
    groups: list[dict],
    is_trending: bool,
    range_label: str,
    source_name: str,
    search_meta: dict | None = None,
) -> str:
    meta = search_meta or {}
    if is_trending:
        label = (
            f"{source_name or '全局'}·{range_label}"
            if source_name and source_name != "全局"
            else f"全局·{range_label}"
        )
        head = f"已读取{label}前 {len(flat)} 条并已连封面发给用户。\n候选：\n"
    else:
        label = str(meta.get("label") or query)
        kind = str(meta.get("kind") or "title")
        if kind == "tag":
            if meta.get("exhausted"):
                head = f"标签「{label}」本轮候选已全部发完，共发出 {len(flat)} 条。\n候选：\n"
            elif meta.get("is_new"):
                head = f"已按标签「{label}」搜索（第一批），找到 {len(flat)} 条并已连封面发给用户。\n候选：\n"
            else:
                head = f"已按标签「{label}」换一批，找到 {len(flat)} 条并已连封面发给用户。\n候选：\n"
        elif kind == "code":
            head = f"已按{meta.get('code_label') or '编号'}{label}搜索，找到 {len(flat)} 条并已连封面发给用户。\n候选：\n"
        elif kind == "author":
            head = f"已按作者“{label}”搜索，找到 {len(flat)} 条并已连封面发给用户。\n候选：\n"
        elif kind == "artist":
            if meta.get("exhausted"):
                head = f"画师“{label}”的汉化作品本轮已全部发完，共发出 {len(flat)} 条。\n候选：\n"
            elif meta.get("is_new"):
                head = f"已按画师“{label}”搜索（第一批），找到 {len(flat)} 条汉化作品并已连封面发给用户。\n候选：\n"
            else:
                head = f"已按画师“{label}”换一批，继续找到 {len(flat)} 条汉化作品并已连封面发给用户。\n候选：\n"
        else:
            head = f"已搜索“{label}”，找到 {len(flat)} 条并已连封面发给用户。\n候选：\n"
    if note := _hidden_note(list(meta.get("hidden") or [])):
        head = note + "\n" + head
    lines = []
    idx = 0
    for group in groups:
        if group.get("header"):
            lines.append(group["header"])
        for r in group["results"]:
            idx += 1
            lines.append(_format_search_line(idx, r, group.get("source_note", "")))
    return (
        head
        + "\n".join(lines)
        + "\n用户挑选后默认用 suwayomi_download 的 search_index=编号 下载；"
        "只有用户明确说“在线看/打开看”时才改用 suwayomi_read，不要重复索要链接。"
    )


def _chapter_count_label(chapters: list[dict], total: int) -> str:
    records = f"{total} 条记录"
    if not chapters or len(chapters) != total:
        return records
    numbers = {_chapter_number(chapter) for chapter in chapters}
    has_unnumbered = None in numbers
    numbers.discard(None)
    if not numbers:
        return records
    numbered = f"{len(numbers)} 话"
    if has_unnumbered:
        numbered += "（已编号）"
    return f"{numbered} · {records}" if len(numbers) != total else numbered


def _format_chapters(
    manga: dict, chapters: list[dict], first_index: int, total: int, count_label: str
) -> str:
    page_based = _is_page_based(manga.get("source_label"))
    title = manga.get("title") or "未命名"
    if page_based and total == 1:
        pages = _page_count(manga)
        chapter = chapters[0]
        name = (chapter.get("name") or "全本").strip()
        suffix = f"，{pages} 页" if pages else ""
        cid = chapter.get("id")
        return f"漫画《{title}》共 1 话（{name}）{suffix}\n1. {name}（id={cid if cid is not None else '?'}）"

    summary = f"{total} 页" if page_based else count_label
    lines = [f"漫画《{title}》共 {summary}："]
    for ch, row in zip(chapters, _chapter_card_rows(chapters, first_index - 1)):
        index, cid = row["index"], row["id"]
        cid_text = f"id={cid}" if cid is not None else "id=?"
        if page_based:
            name = (ch.get("name") or "").strip()
            lines.append(f"{index}. {name}（{cid_text}）")
            continue
        scan = row["version"] or "无字幕组"
        pc = ch.get("pageCount")
        pc_text = (
            f"{int(pc)} 页" if isinstance(pc, (int, float)) and pc >= 0 else "页数未知"
        )
        lines.append(f"{index}. {row['label']}（{cid_text}） ｜ {scan} ｜ {pc_text}")
    return "\n".join(lines)


def _chapter_card_rows(chapters: list[dict], start: int = 0) -> list[dict]:
    rows = []
    for index, chapter in enumerate(chapters, start + 1):
        name = str(chapter.get("name") or "").strip()
        if not name:
            name = (
                _chapter_label(chapter, index - 1)
                if _chapter_number(chapter) is not None
                else "未命名章节"
            )
        rows.append(
            {
                "index": index,
                "label": name,
                "id": chapter.get("id"),
                "version": str(chapter.get("scanlator") or "").strip(),
            }
        )
    return rows


async def _show_chapter_directory(
    session: str,
    manga: dict,
    chapters: list[dict],
    requested_page: int | None,
    direction: str,
    recent: dict | None,
) -> str:
    if recent is None and not _is_page_based(manga.get("source_label")):
        chapters = [
            chapter
            for _, chapter in sorted(enumerate(chapters), key=_directory_chapter_key)
        ]
    total = len(chapters)
    continuation_count = max(0, total - CHAPTER_FIRST_PAGE_SIZE)
    page_count = (
        1
        + (continuation_count + CHAPTER_CONTINUATION_PAGE_SIZE - 1)
        // CHAPTER_CONTINUATION_PAGE_SIZE
    )
    current = recent.get("directory_page", 1) if recent else 1
    if requested_page is not None:
        try:
            first = int(requested_page)
        except (TypeError, ValueError):
            return "目录页码必须是整数。"
        if not 1 <= first <= page_count:
            return f"目录页码超出范围，共 {page_count} 页。"
    elif direction == "next":
        first = current + _CHAPTER_PAGES_PER_MESSAGE
        if first > page_count:
            return f"已经看完目录最后一页，共 {page_count} 页。"
    elif direction == "prev":
        first = max(1, current - _CHAPTER_PAGES_PER_MESSAGE)
        if first == current:
            return f"已经是目录第一页，共 {page_count} 页。"
    else:
        first = 1

    last = min(page_count, first + _CHAPTER_PAGES_PER_MESSAGE - 1)
    start = (
        0
        if first == 1
        else CHAPTER_FIRST_PAGE_SIZE + (first - 2) * CHAPTER_CONTINUATION_PAGE_SIZE
    )
    end = min(
        total, CHAPTER_FIRST_PAGE_SIZE + (last - 1) * CHAPTER_CONTINUATION_PAGE_SIZE
    )
    state = {
        **(recent or {}),
        "manga": dict(manga),
        "chapters": chapters if recent else [dict(chapter) for chapter in chapters],
        "directory_page": first,
    }
    shown = str(first) if first == last else f"{first}–{last}"
    position = f"目录第 {shown} 页，共 {page_count} 页。"
    count_label = _chapter_count_label(chapters, total)
    sent = False
    if _result_cards_enabled() and _plugin_context:
        pages = []
        offset = start
        for number in range(first, last + 1):
            page_size = (
                CHAPTER_FIRST_PAGE_SIZE
                if number == 1
                else CHAPTER_CONTINUATION_PAGE_SIZE
            )
            page_end = min(end, offset + page_size)
            pages.append(
                (number, _chapter_card_rows(chapters[offset:page_end], offset))
            )
            offset = page_end
        work = {}
        if first == 1:
            show_cover = _card_options(session)["cover_mode"] != "hidden"
            if show_cover and "directory_cover" not in state:
                state["directory_cover"] = await asyncio.to_thread(_cover_bytes, manga)
            card_count = count_label
            if _is_page_based(manga.get("source_label")):
                count = _page_count(manga)
                card_count = f"{count} 页" if count is not None else ""
            work = {
                **manga,
                "cover": state.get("directory_cover") if show_cover else None,
                "status": _directory_status_text(manga.get("status")),
                "tags": _normalize_genre(manga.get("genre")),
                "count_label": card_count,
                "synopsis": _clean_description_multiline(
                    manga.get("description"), _DIRECTORY_SYNOPSIS_CHARS
                ),
            }
        sent = await _send_drawn_cards(
            session, render_chapter_cards, work, pages, page_count
        )
    if recent is None or _recent_chapters.get(session) is recent:
        _recent_chapters[session] = state
    if sent:
        return f"已发送《{manga.get('title') or '未命名'}》{position} 用户可按目录全局编号或 ID 选择章节。"
    hint = "回复「目录下一页」继续查看。\n" if last < page_count else ""
    directory = _format_chapters(
        manga, chapters[start:end], start + 1, total, count_label
    )
    return f"{position}\n{hint}{directory}"


def _find_chapter_by_id(chapters: list[dict], chapter_id: Any) -> dict | None:
    try:
        target = str(int(chapter_id))
    except (TypeError, ValueError):
        return None
    for ch in chapters:
        if str(ch.get("id")) == target:
            return ch
    return None


def _subscriptions_path() -> Path:
    return _data_dir() / "subscriptions.json"


def _load_subscriptions() -> dict:
    with _subscription_lock:
        return read_json_object(_subscriptions_path())


def _save_subscriptions(data: dict) -> None:
    write_json_object(_subscriptions_path(), data)


def _get_session_subscriptions(session: str) -> list[dict]:
    with _subscription_lock:
        return _load_subscriptions().get(session, [])


def _persist_subscription(
    session: str, sub: dict, *, previous: dict | None = None
) -> bool:
    with _subscription_lock:
        data = _load_subscriptions()
        subs = data.get(session, [])
        for i, item in enumerate(subs):
            if str(item.get("manga_id")) != str(sub.get("manga_id")):
                continue
            if previous is not None and item != previous:
                return False
            subs[i] = sub
            break
        else:
            if previous is not None:
                return False
            subs.append(sub)
        data[session] = subs
        _save_subscriptions(data)
        return True


def _remove_work_subscriptions(session: str, manga_ids: set[str]) -> dict[str, dict]:
    with _subscription_lock:
        data = _load_subscriptions()
        subs = data.get(session)
        if not isinstance(subs, list):
            return {}
        removed = {}
        remaining = []
        for sub in subs:
            mid = str(sub.get("manga_id")) if isinstance(sub, dict) else ""
            if mid in manga_ids:
                removed[mid] = sub
            else:
                remaining.append(sub)
        if removed:
            if remaining:
                data[session] = remaining
            else:
                data.pop(session, None)
            _save_subscriptions(data)
        return removed


def _find_subscription(session: str, manga_id: Any) -> dict | None:
    target = str(manga_id)
    for sub in _get_session_subscriptions(session):
        if isinstance(sub, dict) and str(sub.get("manga_id")) == target:
            return sub
    return None


def _add_work_subscription(session: str, sub: dict) -> tuple[dict, bool]:
    with _subscription_lock:
        existing = _find_subscription(session, sub["manga_id"])
        if existing is not None:
            return existing, False
        _persist_subscription(session, sub)
        return sub, True


def _subscription_manga_id(sub: dict) -> int | None:
    try:
        return int(sub.get("manga_id"))
    except (TypeError, ValueError):
        return None


def _subscription_chapter_ids(sub: dict) -> set[str]:
    ids = sub.get("chapter_ids")
    if not isinstance(ids, list):
        return set()
    return {str(x) for x in ids if str(x) != ""}


def _set_subscription_chapter_ids(sub: dict, ids: set[str]) -> None:
    sub["chapter_ids"] = sorted(ids)


# ---------- 标签订阅 ----------


def _tag_sub_key(sub: dict) -> str:
    kind = str(sub.get("kind") or "tag")
    return (
        f"{kind}|{str(sub.get('source') or '')}|"
        f"{str(sub.get('tag') or '').strip().lower()}"
    )


def _get_session_tag_subs(session: str) -> list[dict]:
    with _subscription_lock:
        data = _load_subscriptions()
        tags = data.get("tag_subs")
        if not isinstance(tags, dict):
            return []
        subs = tags.get(session)
        return subs if isinstance(subs, list) else []


def _persist_tag_sub(session: str, sub: dict, *, previous: dict | None = None) -> bool:
    with _subscription_lock:
        data = _load_subscriptions()
        tags = data.get("tag_subs")
        if not isinstance(tags, dict):
            tags = {}
            data["tag_subs"] = tags
        subs = tags.get(session)
        if not isinstance(subs, list):
            subs = []
            tags[session] = subs
        for i, item in enumerate(subs):
            if isinstance(item, dict) and _tag_sub_key(item) == _tag_sub_key(sub):
                if previous is not None and item != previous:
                    return False
                subs[i] = sub
                break
        else:
            if previous is not None:
                return False
            subs.append(sub)
        _save_subscriptions(data)
        return True


def _remove_tag_sub(
    session: str, tag: str, source_name: str | None = None, kind: str = ""
) -> bool:
    with _subscription_lock:
        data = _load_subscriptions()
        tags = data.get("tag_subs")
        if not isinstance(tags, dict):
            return False
        subs = tags.get(session)
        if not isinstance(subs, list):
            return False
        tag_low = tag.strip().lower()
        source = source_name.strip() if source_name is not None else None

        remaining = [
            sub
            for sub in subs
            if not (
                isinstance(sub, dict)
                and str(sub.get("tag") or "").strip().lower() == tag_low
                and (not kind or str(sub.get("kind") or "tag") == kind)
                and (source is None or str(sub.get("source") or "").strip() == source)
            )
        ]
        if len(remaining) == len(subs):
            return False
        if remaining:
            tags[session] = remaining
        else:
            tags.pop(session, None)
        if not tags:
            data.pop("tag_subs", None)
        _save_subscriptions(data)
        return True


def _subscribe_tag(
    session: str, tag: str, source_name: str = "", *, kind: str = "tag"
) -> tuple[bool, list[dict]]:
    tag = (tag or "").strip()
    if not tag:
        raise RuntimeError("订阅名称不能为空。")
    src = (source_name or "").strip() or _default_source_name()
    sub = {"kind": kind, "tag": tag, "source": src}
    key = _tag_sub_key(sub)

    def exists() -> bool:
        return any(
            isinstance(item, dict) and _tag_sub_key(item) == key
            for item in _get_session_tag_subs(session)
        )

    if exists():
        return False, []
    if kind == "artist":
        candidates = _build_artist_pool_candidates(tag, src)
    else:
        candidates, _learned = _build_tag_pool_candidates(tag, src)
    with _subscription_lock:
        if exists():
            return False, []
        now = time.time()
        sub.update(
            seen_ids=sorted({_result_identity(row) for row in candidates})[
                -_seen_ids_max() :
            ],
            created_at=now,
            updated_at=now,
        )
        _persist_tag_sub(session, sub)
    return True, candidates


def _new_tag_results(sub: dict, source_errors: list[str]) -> list[dict]:
    keyword = str(sub.get("tag") or "").strip()
    if not keyword:
        return []
    src = str(sub.get("source") or "").strip() or _default_source_name()
    if str(sub.get("kind") or "") == "artist":
        candidates = _build_artist_pool_candidates(
            keyword, src, source_errors=source_errors
        )
    else:
        candidates, _learned = _build_tag_pool_candidates(
            keyword, src, source_errors=source_errors
        )
    seen = {str(x) for x in (sub.get("seen_ids") or [])}
    new: list[dict] = []
    for r in candidates:
        ident = _result_identity(r)
        if ident in seen:
            continue
        seen.add(ident)
        new.append(dict(r))
    return new


async def _check_tag_subscription(
    session: str,
    sub: dict,
    *,
    push: bool = True,
    before_send: Callable[[], None] | None = None,
) -> tuple[list[dict], bool, str, int]:
    key = _tag_sub_key(sub)
    async with _subscription_check_locks.setdefault(
        (session, "tag", key), asyncio.Lock()
    ):
        kind = "artist" if sub.get("kind") == "artist" else "tag"
        if not await _retry_subscription_checkpoint(session, kind, key):
            return [], False, "已发送的通知等待保存订阅记录", 0
        saved = await asyncio.to_thread(_get_session_tag_subs, session)
        current = next(
            (
                item
                for item in saved
                if isinstance(item, dict) and _tag_sub_key(item) == key
            ),
            None,
        )
        if current is None:
            return [], False, "", 0
        source_errors: list[str] = []
        try:
            new = await asyncio.to_thread(_new_tag_results, current, source_errors)
        except Exception as exc:
            new = []
            source_errors.append(_connection_error_text(exc))
        stored = current.get("pending_results")
        previous = stored if isinstance(stored, list) else []
        seen = dict.fromkeys(str(item) for item in current.get("seen_ids") or [])
        by_id = {
            _result_identity(row): row for row in previous if isinstance(row, dict)
        }
        for row in new:
            identity = _result_identity(row)
            if identity not in by_id:
                by_id[identity] = row
            elif _normalize_genre(row.get("genre")):
                by_id[identity] = {**by_id[identity], "genre": row["genre"]}
        # 加入屏蔽标签后，已暂存但带屏蔽标签的作品也不再推送。
        pending = [
            row
            for identity, row in by_id.items()
            if identity not in seen and not _is_blocked(row)
        ]
        if (pending or source_errors) and current not in await asyncio.to_thread(
            _get_session_tag_subs, session
        ):
            return [], False, "", 0
        if pending != previous:
            queued = {**current, "pending_results": pending}
            try:
                if not await asyncio.to_thread(
                    _persist_tag_sub, session, queued, previous=current
                ):
                    return [], False, "", 0
            except OSError as exc:
                error = f"无法保存待推送的新作品：{exc}"
                _note_subscription_failure(
                    session,
                    kind,
                    key,
                    str(current.get("tag") or ""),
                    str(current.get("source") or ""),
                    "check",
                    error,
                )
                return [], False, error, len(pending)
            current = queued
        batch = pending[:_TAG_SUBSCRIPTION_BATCH_SIZE] if push else []
        delivered = False
        waiting = len(pending)
        if batch:
            seen.update(dict.fromkeys(_result_identity(item) for item in batch))
            updated = {
                **current,
                "seen_ids": list(seen)[-_seen_ids_max() :],
                "pending_results": pending[len(batch) :],
                "updated_at": time.time(),
            }
            delivered = await _deliver_subscription_update(
                session, current, updated, batch, kind, before_send=before_send
            )
            if delivered:
                waiting -= len(batch)
        error = "；".join(source_errors)
        checkpoint_queued = (
            _subscription_failure_key(session, kind, key) in _subscription_checkpoints
        )
        if error and (not batch or delivered) and not checkpoint_queued:
            _note_subscription_failure(
                session,
                kind,
                key,
                str(current.get("tag") or ""),
                str(current.get("source") or ""),
                "check",
                error,
            )
        elif not error:
            _clear_subscription_failure(session, kind, key, "check")
        return batch, delivered, error, waiting


async def _send_tag_subscription_update(
    session: str,
    sub: dict,
    new_results: list[dict],
    *,
    before_send: Callable[[], None] | None = None,
) -> bool:
    ctx = _plugin_context
    if not ctx or not session or not new_results:
        return False
    tag = str(sub.get("tag") or "")
    src = str(sub.get("source") or "")
    kind = "画师" if str(sub.get("kind") or "") == "artist" else "标签"
    if _result_cards_enabled():
        rows = [
            {
                **manga,
                "detail": f"{src} · {manga.get('artist') or manga.get('author') or '作者未知'}",
                "tags": _normalize_genre(manga.get("genre")),
                "synopsis": _clean_description_multiline(manga.get("description"), 80),
            }
            for manga in new_results[:_TAG_SUBSCRIPTION_BATCH_SIZE]
        ]
        summary = f"{kind}「{tag}」 · 新增 {len(new_results)} 部"
        if len(new_results) > len(rows):
            summary += f" · 显示前 {len(rows)} 部"
        if await _send_collection_cards(
            session, "订阅更新", "发现新作品", summary, rows, before_send=before_send
        ):
            return True
    lines = [f"{kind}订阅《{tag}》（来源：{src}）发现 {len(new_results)} 部新作品："]
    for idx, r in enumerate(new_results[:20], 1):
        title = (r.get("title") or "").strip()
        lines.append(f"{idx}. {title}")
    if len(new_results) > 20:
        lines.append(f"…共 {len(new_results)} 部，可回复“订阅这部”或让我搜索。")
    result = MessageEventResult()
    result.chain.append(Plain("\n".join(lines)))
    if before_send is not None:
        before_send()
    return await ctx.send_message(session, result)


async def _send_tag_subscribe_merged_card(
    session: str,
    card_results: list[tuple],
    source: str,
    kind: str = "tag",
) -> None:
    kind_label = "画师" if kind == "artist" else "标签"
    rows = []
    for keyword, count, candidates in card_results:
        first = next(
            (
                manga
                for manga in candidates
                if manga.get("thumbnailUrl") or manga.get("thumbnail_url")
            ),
            {},
        )
        rows.append(
            {
                **first,
                "title": keyword,
                "detail": f"{source} · 已记录 {count} 部作品",
            }
        )
    await _send_collection_cards(
        session,
        "订阅管理",
        f"{kind_label}订阅成功",
        f"共 {len(rows)} 个{kind_label}",
        rows,
    )


def _tag_subscriptions_snapshot(data: dict, kind: str) -> list[dict]:
    tags = data.get("tag_subs")
    if not isinstance(tags, dict):
        return []
    groups = []
    for session, subs in tags.items():
        if not session or not isinstance(subs, list):
            continue
        items = []
        for s in subs:
            if not isinstance(s, dict):
                continue
            item_kind = str(s.get("kind") or "tag")
            if kind and item_kind != kind:
                continue
            items.append(
                {
                    "tag": str(s.get("tag") or ""),
                    "kind": item_kind,
                    "source": str(s.get("source") or ""),
                    "seen": len(s.get("seen_ids") or []),
                }
            )
        if items:
            groups.append({"session": str(session), "items": items})
    return groups


def _dashboard_subscription_snapshot(subscriptions: dict) -> dict:
    works = []
    chapter_count = 0
    for session, subs in subscriptions.items():
        if not session or not isinstance(subs, list):
            continue
        items = []
        for sub in subs:
            if not isinstance(sub, dict):
                continue
            count = len(_subscription_chapter_ids(sub))
            chapter_count += count
            items.append(
                {
                    "title": str(sub.get("title") or f"漫画 {sub.get('manga_id')}"),
                    "manga_id": str(sub.get("manga_id") or ""),
                    "source_label": str(sub.get("source_label") or ""),
                    "chapter_count": count,
                }
            )
        if items:
            works.append({"session": session, "items": items})
    tags = _tag_subscriptions_snapshot(subscriptions, "tag")
    artists = _tag_subscriptions_snapshot(subscriptions, "artist")
    return {
        "subscription_removal_available": True,
        "subscription_sessions": len(
            {group["session"] for group in works + tags + artists}
        ),
        "subscription_count": sum(len(group["items"]) for group in works),
        "subscription_chapter_count": chapter_count,
        "subscriptions": works,
        "tag_subscriptions": tags,
        "tag_subscription_count": sum(len(group["items"]) for group in tags),
        "artist_subscriptions": artists,
        "artist_subscription_count": sum(len(group["items"]) for group in artists),
    }


def _dashboard_remove_subscription(payload: Any) -> dict:
    if not isinstance(payload, dict):
        return {"ok": False, "message": "删除请求格式不正确。"}
    kind = payload.get("kind")
    session = payload.get("session")
    if (
        kind not in ("work", "tag", "artist")
        or not isinstance(session, str)
        or not session.strip()
    ):
        return {"ok": False, "message": "请选择有效的会话和订阅类型。"}

    with _subscription_lock:
        if kind == "work":
            manga_id = payload.get("manga_id")
            if not isinstance(manga_id, (str, int)) or not str(manga_id).isdecimal():
                return {"ok": False, "message": "作品订阅缺少有效的 ID。"}
            removed = bool(_remove_work_subscriptions(session, {str(manga_id)}))
        else:
            tag = payload.get("tag")
            source = payload.get("source")
            if (
                not isinstance(tag, str)
                or not tag.strip()
                or not isinstance(source, str)
            ):
                return {"ok": False, "message": "订阅缺少有效的名称或来源。"}
            removed = _remove_tag_sub(session, tag, source, kind)
        return {
            "ok": True,
            "message": "已删除订阅。" if removed else "此订阅已不存在。",
            "data": _dashboard_subscription_snapshot(_load_subscriptions()),
        }


def _format_tag_subs(tag_subs: list[dict]) -> str:
    if not tag_subs:
        return ""
    lines = [f"已订阅 {len(tag_subs)} 个标签/画师："]
    for i, ts in enumerate(tag_subs, 1):
        if not isinstance(ts, dict):
            continue
        kind_label = "画师" if str(ts.get("kind") or "") == "artist" else "标签"
        lines.append(
            f"{i}. {kind_label}「{ts.get('tag') or ''}」（来源：{ts.get('source') or '默认源'}，"
            f"已记录 {len(ts.get('seen_ids') or [])} 条候选）"
        )
    return "\n".join(lines)


async def _prepare_work_update(
    session: str,
    sub: dict,
    manga_id: int,
    round_payloads: dict[int, dict | None] | None,
) -> tuple[dict, dict, set, list[dict]] | None:
    """在持有该订阅锁的情况下读取最新章节；返回 (当前订阅, 章节数据, 已记录 ID, 新章节)。"""
    current = await asyncio.to_thread(_find_subscription, session, sub["manga_id"])
    if current is None:
        return None
    title = str(current.get("title") or f"漫画 {manga_id}")
    source = str(current.get("source_label") or "")
    if round_payloads is not None and manga_id in round_payloads:
        payload = round_payloads[manga_id]
    else:
        try:
            payload = await asyncio.to_thread(_fetch_manga_and_chapters, manga_id, False)
        except Exception as exc:
            logger.warning("Suwayomi subscription check for %s failed: %s", manga_id, exc)
            _note_subscription_failure(session, "work", str(manga_id), title, source, "check", exc)
            payload = None
        if round_payloads is not None:
            round_payloads[manga_id] = payload
    if payload is None:
        if round_payloads is not None and manga_id in round_payloads:
            ident = _subscription_failure_key(session, "work", str(manga_id))
            if ident not in _subscription_failures:
                twin = next(
                    (e for k, e in _subscription_failures.items()
                     if k.endswith(f"|work|{manga_id}") and e.get("stage") == "check"),
                    None,
                )
                if twin:
                    _note_subscription_failure(
                        session, "work", str(manga_id), title, source, "check", twin.get("error")
                    )
        return None
    _clear_subscription_failure(session, "work", str(manga_id), "check")
    checked_ids = _subscription_chapter_ids(current)
    new_chapters = [
        chapter
        for chapter in payload["chapters"]
        if chapter.get("id") is not None and str(chapter["id"]) not in checked_ids
    ]
    return current, payload, checked_ids, new_chapters


def _build_work_update(
    current: dict, payload: dict, checked_ids: set, new_chapters: list[dict], manga_id: int
) -> tuple[dict, list[dict]]:
    new_chapters = [
        chapter
        for _, chapter in sorted(
            enumerate(new_chapters),
            key=lambda item: _chapter_sort_key(item[1], item[0]),
        )
    ]
    manga = payload["manga"]
    updated = {
        **current,
        "title": current.get("title") or manga.get("title") or f"漫画 {manga_id}",
    }
    if manga:
        updated["manga"] = {
            **manga,
            "source_label": current.get("source_label") or "",
        }
    _set_subscription_chapter_ids(
        updated, checked_ids | {str(chapter["id"]) for chapter in new_chapters}
    )
    return updated, new_chapters


async def _check_subscription(
    session: str,
    sub: dict,
    round_payloads: dict[int, dict | None] | None = None,
    *,
    push: bool = True,
    before_send: Callable[[], None] | None = None,
) -> tuple[list[dict], bool]:
    manga_id = _subscription_manga_id(sub)
    if manga_id is None:
        return [], False
    key = (session, "work", str(manga_id))
    async with _subscription_check_locks.setdefault(key, asyncio.Lock()):
        if not await _retry_subscription_checkpoint(*key):
            return [], False
        prepared = await _prepare_work_update(session, sub, manga_id, round_payloads)
        if prepared is None:
            return [], False
        current, payload, checked_ids, new_chapters = prepared
        if not new_chapters or not push:
            return new_chapters, False
        if (
            await asyncio.to_thread(_find_subscription, session, sub["manga_id"])
            != current
        ):
            return [], False
        updated, new_chapters = _build_work_update(
            current, payload, checked_ids, new_chapters, manga_id
        )
        delivered = await _deliver_subscription_update(
            session, current, updated, new_chapters, "work", before_send=before_send
        )
        return new_chapters, delivered


async def _check_session_merged(
    session: str,
    subs: list[dict],
    round_payloads: dict[int, dict | None],
    step: Callable[[str], None],
    *,
    before_send: Callable[[], None] | None = None,
) -> tuple[int, int, int]:
    """Return checked, delivered, and pending work counts for a merged push."""
    targets: list[tuple[int, dict]] = []
    for sub in subs:
        if isinstance(sub, dict) and (manga_id := _subscription_manga_id(sub)) is not None:
            targets.append((manga_id, sub))
    if not targets:
        return 0, 0, 0
    locks = [
        _subscription_check_locks.setdefault((session, "work", key), asyncio.Lock())
        for key in sorted({str(manga_id) for manga_id, _ in targets})
    ]
    async with AsyncExitStack() as stack:
        for lock in locks:
            await stack.enter_async_context(lock)
        entries: list[tuple[dict, dict, list[dict]]] = []
        for manga_id, sub in targets:
            step(str(sub.get("title") or f"漫画 {manga_id}"))
            if not await _retry_subscription_checkpoint(session, "work", str(manga_id)):
                continue
            prepared = await _prepare_work_update(session, sub, manga_id, round_payloads)
            if prepared is None:
                continue
            current, payload, checked_ids, new_chapters = prepared
            if not new_chapters:
                continue
            updated, new_chapters = _build_work_update(
                current, payload, checked_ids, new_chapters, manga_id
            )
            entries.append((current, updated, new_chapters))
        fresh = []
        for current, updated, new_chapters in entries:
            if await asyncio.to_thread(_find_subscription, session, current["manga_id"]) == current:
                fresh.append((current, updated, new_chapters))
        if not fresh:
            return len(targets), 0, 0
        if len(fresh) == 1:
            current, updated, new_chapters = fresh[0]
            delivered = await _deliver_subscription_update(
                session, current, updated, new_chapters, "work", before_send=before_send
            )
            return len(targets), int(delivered), int(not delivered)
        try:
            if before_send is not None:
                before_send()
            delivered = await _send_merged_subscription_update(
                session, fresh, before_send=before_send
            )
            error: Any = "消息没有发出去（平台返回失败）"
        except _SubscriptionPushDeferred:
            return len(targets), 0, len(fresh)
        except Exception as exc:
            logger.warning("Suwayomi merged subscription delivery failed: %s", exc)
            delivered, error = False, exc
        if not delivered:
            for _, updated, _ in fresh:
                _note_subscription_failure(
                    session, "work", str(updated.get("manga_id")), str(updated.get("title") or ""),
                    str(updated.get("source_label") or ""), "push", error,
                )
            return len(targets), 0, len(fresh)

        await _checkpoint_subscription_deliveries(session, "work", fresh)
        return len(targets), len(fresh), 0


async def _send_merged_subscription_update(
    session: str,
    entries: list[tuple[dict, dict, list[dict]]],
    *,
    before_send: Callable[[], None] | None = None,
) -> bool:
    ctx = _plugin_context
    if not ctx or not session or not entries:
        return False
    total = sum(len(new_chapters) for _, _, new_chapters in entries)
    # Use at most one card message so a text fallback cannot resend earlier pages.
    if _result_cards_enabled() and len(entries) <= _COLLECTION_ROWS_PER_MESSAGE:
        rows = []
        for _, updated, new_chapters in entries:
            manga = dict(updated.get("manga") or {})
            manga.setdefault("id", updated.get("manga_id"))
            labels = [_chapter_label(chapter, i) for i, chapter in enumerate(new_chapters)]
            shown = "、".join(labels[:4]) + (" 等" if len(labels) > 4 else "")
            source = str(updated.get("source_label") or manga.get("source_label") or "")
            rows.append(
                {
                    **manga,
                    "title": str(updated.get("title") or manga.get("title") or ""),
                    "detail": " · ".join(x for x in (source, f"新增 {len(new_chapters)} 章：{shown}") if x),
                    "tags": _normalize_genre(manga.get("genre")),
                    "synopsis": "",
                }
            )
        summary = f"{len(entries)} 部作品 · 共 {total} 章"
        if await _send_collection_cards(
            session, "订阅更新", "章节更新", summary, rows, before_send=before_send
        ):
            return True
    lines = [f"订阅更新：{len(entries)} 部作品共新增 {total} 个章节："]
    for _, updated, new_chapters in entries:
        labels = [_chapter_label(chapter, i) for i, chapter in enumerate(new_chapters)]
        shown = "、".join(labels[:6]) + (f" 等 {len(labels)} 章" if len(labels) > 6 else "")
        lines.append(f"《{updated.get('title') or ''}》：{shown}")
    result = MessageEventResult()
    result.chain.append(Plain("\n".join(lines)))
    if before_send is not None:
        before_send()
    return await ctx.send_message(session, result)


async def _send_subscription_update(
    session: str,
    sub: dict,
    new_chapters: list[dict],
    *,
    before_send: Callable[[], None] | None = None,
) -> bool:
    ctx = _plugin_context
    if not ctx or not session or not new_chapters:
        return False
    title = sub.get("title") or f"漫画 {sub.get('manga_id')}"
    lines = [f"订阅更新：《{title}》新增 {len(new_chapters)} 个章节："]
    for idx, ch in enumerate(new_chapters, 1):
        name = (ch.get("name") or "").strip()
        scan = (ch.get("scanlator") or "").strip() or "无字幕组"
        cid = ch.get("id")
        cid_text = f"id={cid}" if cid is not None else "id=?"
        lines.append(
            f"{idx}. {_chapter_label(ch, idx - 1)} {name}（{cid_text}）｜{scan}"
        )
    if _result_cards_enabled():
        manga = dict(sub.get("manga") or {})
        manga.setdefault("title", title)
        manga.setdefault("source_label", sub.get("source_label") or "")
        manga.setdefault("id", sub.get("manga_id"))
        chapter_labels = []
        for index, chapter in enumerate(new_chapters[:_UPDATE_CARD_MAX_CHAPTERS]):
            number = _chapter_label(chapter, index)
            name = str(chapter.get("name") or "").strip()
            chapter_labels.append(
                f"{number}  {name}" if name and name != number else number
            )
        summary = f"新增 {len(new_chapters)} 章"
        if len(new_chapters) > len(chapter_labels):
            summary += f" · 显示前 {len(chapter_labels)} 章"
        if await _send_subscription_notice(
            session,
            "章节更新",
            summary,
            manga,
            tuple(chapter_labels),
            before_send=before_send,
        ):
            return True
    result = MessageEventResult()
    result.chain.append(Plain("\n".join(lines)))
    if before_send is not None:
        before_send()
    return await ctx.send_message(session, result)


async def _deliver_subscription_update(
    session: str,
    current: dict,
    updated: dict,
    changes: list[dict],
    kind: str,
    *,
    before_send: Callable[[], None] | None = None,
) -> bool:
    if kind == "work":
        send = _send_subscription_update
        title = str(updated["title"])
    else:
        send = _send_tag_subscription_update
        title = str(updated.get("tag") or "")
    fail_key = str(updated.get("manga_id")) if kind == "work" else _tag_sub_key(updated)
    source = str(updated.get("source_label") or updated.get("source") or "")
    try:
        if before_send is not None:
            before_send()
        delivered = await send(session, updated, changes, before_send=before_send)
    except _SubscriptionPushDeferred:
        return False
    except Exception as exc:
        logger.warning("Suwayomi %s subscription delivery failed: %s", kind, exc)
        _note_subscription_failure(session, kind, fail_key, title, source, "push", exc)
        return False
    if not delivered:
        logger.warning("Suwayomi %s subscription delivery failed", kind)
        _note_subscription_failure(
            session, kind, fail_key, title, source, "push", "消息没有发出去（平台返回失败）"
        )
        return False
    await _checkpoint_subscription_deliveries(
        session, kind, [(current, updated, changes)]
    )
    return True


def _write_subscription_checkpoint(ident: str, receipt: dict | None) -> None:
    with _state_lock:
        saved = _read_state().get("subscription_checkpoints")
        saved = saved if isinstance(saved, dict) else {}
        if receipt is None:
            saved.pop(ident, None)
        else:
            saved[ident] = receipt
        _write_state({"subscription_checkpoints": saved})


async def _retry_subscription_checkpoint(session: str, kind: str, key: str) -> bool:
    ident = _subscription_failure_key(session, kind, key)
    receipt = _subscription_checkpoints.get(ident)
    if receipt is None:
        return True
    current, updated = receipt["current"], receipt["updated"]
    persist = _persist_subscription if kind == "work" else _persist_tag_sub
    try:
        # The original subscription may have been removed or replaced meanwhile.
        # An obsolete receipt must not overwrite its replacement.
        await asyncio.to_thread(persist, session, updated, previous=current)
    except Exception as exc:
        logger.warning(
            "Could not save Suwayomi %s subscription delivery: %s", kind, exc
        )
        _note_subscription_failure(
            session,
            kind,
            key,
            str(updated.get("title") or updated.get("tag") or ""),
            str(updated.get("source_label") or updated.get("source") or ""),
            "checkpoint",
            f"通知已发送，订阅状态尚未保存。下次检查会先重试保存。{exc}",
        )
        if ident not in _saved_subscription_checkpoints:
            try:
                await asyncio.to_thread(_write_subscription_checkpoint, ident, receipt)
                _saved_subscription_checkpoints.add(ident)
            except Exception as backup_error:
                logger.warning(
                    "Could not back up Suwayomi subscription delivery: %s", backup_error
                )
        return False

    _subscription_checkpoints.pop(ident, None)
    _clear_subscription_failure(session, kind, key, "checkpoint")
    if ident in _saved_subscription_checkpoints:
        _saved_subscription_checkpoints.discard(ident)
        try:
            await asyncio.to_thread(_write_subscription_checkpoint, ident, None)
        except Exception as exc:
            logger.warning("Could not clear Suwayomi subscription delivery backup: %s", exc)
    return True


async def _checkpoint_subscription_deliveries(
    session: str, kind: str, entries: list[tuple[dict, dict, list[dict]]]
) -> None:
    keys = []
    for current, updated, _ in entries:
        key = str(updated.get("manga_id")) if kind == "work" else _tag_sub_key(updated)
        keys.append(key)
        ident = _subscription_failure_key(session, kind, key)
        _subscription_checkpoints[ident] = {"current": current, "updated": updated}
        _clear_subscription_failure(session, kind, key)

    async def checkpoint() -> None:
        for key, (_, updated, changes) in zip(keys, entries):
            await _retry_subscription_checkpoint(session, kind, key)
            if kind == "work":
                title = str(updated["title"])
                items = [_chapter_label(chapter, i) for i, chapter in enumerate(changes)]
            else:
                title = str(updated.get("tag") or "")
                items = [str(item.get("title") or "") for item in changes]
            try:
                await asyncio.to_thread(
                    _record_subscription_push, session, kind, title, items
                )
            except Exception as exc:
                logger.warning("Could not write Suwayomi subscription push log: %s", exc)

    # Keep the subscription locks until the save attempts finish.
    worker = asyncio.create_task(checkpoint())
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        await worker
        raise
    if kind == "work":
        for _, updated, changes in entries:
            await _remember_subscription_push(session, updated, changes)


async def _remember_subscription_push(
    session: str, sub: dict, new_chapters: list[dict]
) -> None:
    """把订阅更新说明写进 LLM 会话历史，避免下一轮把“最新话”理解成别的漫画。"""
    ctx = _plugin_context
    if not ctx or not session or not new_chapters:
        return
    conv_mgr = getattr(ctx, "conversation_manager", None)
    if conv_mgr is None:
        return
    try:
        cid = await conv_mgr.get_curr_conversation_id(session)
        if not cid:
            return
        conv = await conv_mgr.get_conversation(session, cid)
        if not conv:
            return
        history = json.loads(conv.history or "[]")
        if not isinstance(history, list):
            history = []
        title = sub.get("title") or f"漫画 {sub.get('manga_id')}"
        latest = []
        for idx, ch in enumerate(new_chapters, 1):
            name = (ch.get("name") or "").strip()
            latest.append(f"{_chapter_label(ch, idx - 1)} {name}".strip())
        note = (
            f"我刚推送了订阅更新：《{title}》新增 {len(new_chapters)} 个章节"
            f"（{'、'.join(latest)}）。"
            "之后用户提到“最新话/刚更新/更新了”时，"
            "应优先用 suwayomi_download 下载这本漫画，不要把目标理解成之前的搜索结果。"
        )
        history.append({"role": "assistant", "content": note})
        await conv_mgr.update_conversation(session, cid, history=history)
    except Exception as exc:
        logger.warning("suwayomi: failed to remember subscription push: %s", exc)


async def _subscription_round() -> None:
    manual = bool(_subscription_status.get("manual"))
    _subscription_status.update(
        running=True, queued=False, manual=False, last_started=time.time(), progress=None
    )
    try:
        try:
            push = manual or _cfg_bool("subscription_push_enabled", True)
            quiet, quiet_end = _quiet_state()
            held = push and quiet and not manual
            if held:
                push = False
            _subscription_status["quiet_until"] = quiet_end if held else None
            before_send = None if manual else _defer_quiet_subscription_push
            merge = push and _cfg_bool("subscription_merge_push", False)
            data = await asyncio.to_thread(_load_subscriptions)
            round_payloads: dict[int, dict | None] = {}
            checked = 0
            pushed = 0
            pending = 0
            work_groups = [
                (session, [sub for sub in subs if isinstance(sub, dict)])
                for session, subs in list((data or {}).items())
                if session != "tag_subs" and session and isinstance(subs, list)
            ]
            tags_data = (data or {}).get("tag_subs")
            tag_groups = [
                (session, [sub for sub in subs if isinstance(sub, dict)])
                for session, subs in (
                    list(tags_data.items())
                    if isinstance(tags_data, dict) and (push or held)
                    else []
                )
                if session and isinstance(subs, list)
            ]
            progress = {
                "done": 0,
                "total": sum(len(subs) for _, subs in work_groups + tag_groups),
                "title": "",
            }
            _subscription_status["progress"] = progress

            def step(title: str) -> None:
                progress["done"] += 1
                progress["title"] = title

            if data and _plugin_context:
                for session, subs in work_groups:
                    if merge:
                        count, delivered, waiting = await _check_session_merged(
                            session, subs, round_payloads, step, before_send=before_send
                        )
                        checked += count
                        pushed += delivered
                        pending += waiting
                        continue
                    for sub in subs:
                        step(str(sub.get("title") or f"漫画 {sub.get('manga_id')}"))
                        checked += 1
                        new_chapters, delivered = await _check_subscription(
                            session,
                            sub,
                            round_payloads=round_payloads,
                            push=push,
                            before_send=before_send,
                        )
                        pushed += int(delivered)
                        pending += int(bool(new_chapters) and not delivered)
                for session, subs in tag_groups:
                    for sub in subs:
                        label = "画师" if sub.get("kind") == "artist" else "标签"
                        step(f"{label}「{sub.get('tag') or ''}」")
                        try:
                            _, delivered, source_error, waiting = (
                                await _check_tag_subscription(
                                    session, sub, push=push, before_send=before_send
                                )
                            )
                            checked += int(not source_error)
                            pushed += int(delivered)
                            pending += int(waiting > 0)
                        except Exception as exc:
                            logger.warning(
                                "suwayomi: tag subscription check error: %s", exc
                            )
                            _note_subscription_failure(
                                session, "artist" if sub.get("kind") == "artist" else "tag",
                                _tag_sub_key(sub), str(sub.get("tag") or ""),
                                str(sub.get("source") or ""), "check", exc,
                            )
            _subscription_status.update(
                checked=checked, pushed=pushed, pending=pending, error=""
            )
            logger.info(
                "suwayomi: 订阅检查完成（检查 %d 项，推送 %d 项）",
                checked,
                pushed,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _subscription_status["error"] = str(exc)[:200]
            logger.warning("suwayomi: subscription loop error: %s", exc)
    finally:
        _subscription_status.update(
            running=False, last_finished=time.time(), progress=None
        )


async def _subscription_loop() -> None:
    global _subscription_wakeup, _subscription_loop_ref
    wakeup = _subscription_wakeup = asyncio.Event()
    _subscription_loop_ref = asyncio.get_running_loop()
    try:
        logger.info(
            "suwayomi: 订阅检查循环已启动（默认每 %d 分钟检查一次，启动后立即检查）",
            max(1, int(_cfg("subscription_check_interval", 30) or 30)),
        )
        while True:
            await _subscription_round()
            interval_min = max(1, int(_cfg("subscription_check_interval", 30) or 30))
            wait = interval_min * 60
            quiet_until = _subscription_status.get("quiet_until")
            if quiet_until:
                # 免打扰结束后尽快补发，不必等满一个检查间隔。
                wait = max(60, min(wait, quiet_until - time.time() + 30))
            _subscription_status["next_at"] = time.time() + wait
            try:
                await asyncio.wait_for(wakeup.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass
            wakeup.clear()
    finally:
        if _subscription_wakeup is wakeup:
            _subscription_wakeup = _subscription_loop_ref = None
            _subscription_status.update(
                running=False, queued=False, manual=False, next_at=None
            )


def _request_subscription_check() -> tuple[bool, str]:
    task = _subscription_task
    loop, wakeup = _subscription_loop_ref, _subscription_wakeup
    if (
        task is None
        or task.done()
        or loop is None
        or wakeup is None
        or loop.is_closed()
    ):
        return False, "订阅检查循环尚未运行。"
    if _subscription_status["running"] or _subscription_status["queued"]:
        return False, "订阅检查正在进行中。"
    _subscription_status.update(queued=True, manual=True)
    loop.call_soon_threadsafe(wakeup.set)
    return True, "已开始检查订阅。有更新时会推送到对应的聊天会话。"


def _record_subscription_push(
    session: str, kind: str, title: str, items: list[str]
) -> None:
    entry = {
        "at": time.time(),
        "session": session,
        "kind": kind,
        "title": title,
        "count": len(items),
        "items": [str(item)[:60] for item in items[:5]],
    }
    with _state_lock:
        log = _read_state().get("push_log")
        log = log if isinstance(log, list) else []
        _write_state({"push_log": [entry, *log][:_PUSH_LOG_MAX]})


def _dashboard_push_log() -> list[dict]:
    log = _read_state().get("push_log")
    if not isinstance(log, list):
        return []
    return [entry for entry in log if isinstance(entry, dict)]


_QUIET_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*[-~～至到]\s*(\d{1,2}):(\d{2})\s*$")


def _parse_quiet_hours(text: Any) -> tuple[int, int] | None:
    """把 "23:00-08:00" 解析成 (开始分钟, 结束分钟)；留空或格式不对返回 None。"""
    match = _QUIET_RE.match(str(text or ""))
    if not match:
        return None
    h1, m1, h2, m2 = (int(x) for x in match.groups())
    if not all(
        (hour < 24 and minute < 60) or (hour == 24 and minute == 0)
        for hour, minute in ((h1, m1), (h2, m2))
    ):
        return None
    start, end = (h1 * 60 + m1) % 1440, (h2 * 60 + m2) % 1440
    return None if start == end else (start, end)


def _quiet_state(now: float | None = None) -> tuple[bool, float | None]:
    """当前是否处于免打扰时段，以及时段结束的时间戳（按 AstrBot 所在机器的本地时间）。"""
    window = _parse_quiet_hours(_cfg("subscription_quiet_hours", ""))
    if window is None:
        return False, None
    now = time.time() if now is None else now
    local = time.localtime(now)
    minute = local.tm_hour * 60 + local.tm_min
    start, end = window
    active = start <= minute < end if start < end else (minute >= start or minute < end)
    if not active:
        return False, None
    wait = (end - minute) % 1440
    return True, now - local.tm_sec + wait * 60


class _SubscriptionPushDeferred(Exception):
    pass


def _defer_quiet_subscription_push() -> None:
    quiet, quiet_end = _quiet_state()
    if quiet:
        _subscription_status["quiet_until"] = quiet_end
        raise _SubscriptionPushDeferred


def _subscription_failure_key(session: str, kind: str, key: str) -> str:
    return f"{session}|{kind}|{key}"


def _note_subscription_failure(
    session: str, kind: str, key: str, title: str, source: str, stage: str, error: Any
) -> None:
    text = _connection_error_text(error) if isinstance(error, BaseException) else str(error or "")
    ident = _subscription_failure_key(session, kind, key)
    now = time.time()
    entry = _subscription_failures.get(ident)
    if entry is None or entry.get("stage") != stage:
        entry = {"session": session, "kind": kind, "title": title, "source": source,
                 "stage": stage, "since": now, "count": 0}
    entry.update(title=title or entry.get("title") or "", error=text[:200], last_at=now,
                 count=int(entry.get("count") or 0) + 1)
    _subscription_failures[ident] = entry
    if len(_subscription_failures) > _SUBSCRIPTION_FAILURES_MAX:
        oldest = min(_subscription_failures, key=lambda k: _subscription_failures[k].get("last_at") or 0)
        _subscription_failures.pop(oldest, None)


def _clear_subscription_failure(session: str, kind: str, key: str, stage: str | None = None) -> None:
    ident = _subscription_failure_key(session, kind, key)
    if stage is None or (_subscription_failures.get(ident) or {}).get("stage") == stage:
        _subscription_failures.pop(ident, None)


def _dashboard_subscription_failures() -> list[dict[str, Any]]:
    return sorted(
        (dict(entry) for entry in _subscription_failures.values()),
        key=lambda entry: entry.get("last_at") or 0,
        reverse=True,
    )[:20]


async def _dashboard_test_push(payload: Any) -> tuple[bool, str]:
    """给一个已订阅的会话发一条测试通告，确认机器人能在那里发消息。不改动任何订阅记录。"""
    session = str((payload or {}).get("session") or "") if isinstance(payload, dict) else ""
    data = await asyncio.to_thread(_load_subscriptions)
    known = {key for key, subs in data.items() if key != "tag_subs" and isinstance(subs, list) and subs}
    tags = data.get("tag_subs")
    if isinstance(tags, dict):
        known |= {key for key, subs in tags.items() if isinstance(subs, list) and subs}
    if not session or session not in known:
        return False, "只能给已经有订阅的会话发测试通告。"
    ctx = _plugin_context
    if not ctx:
        return False, "插件还没准备好，请稍后再试。"
    result = MessageEventResult()
    result.chain.append(
        Plain(
            "【漫画图书馆】测试通告：订阅有更新时会推送到这里。\n"
            "（这条消息来自管理面板的「测试推送」，可以忽略。）"
        )
    )
    try:
        sent = await ctx.send_message(session, result)
    except Exception as exc:
        logger.warning("Suwayomi test push to %s failed: %s", session, exc)
        return False, f"发送失败：{str(exc)[:160]}"
    if sent is False:
        return False, "发送失败：找不到这个会话所在的平台，机器人可能已离线或换了适配器。"
    return True, "已发送测试通告，请到该会话确认是否收到。"


def _dashboard_runtime_snapshot() -> dict[str, Any]:
    """在事件循环线程里调用：阅读会话与待选格式任务只在事件循环里读写。"""
    reading = []
    for session, state in list(_reading_sessions.items()):
        manga = state.get("manga") or {}
        chapter = state.get("chapter") or {}
        total = len(state.get("page_urls") or [])
        start = int(state.get("page_cursor") or 0)
        batch = max(1, int(state.get("batch_size") or 1))
        end = int(state.get("page_end") or min(total, start + batch))
        label = _chapter_label(chapter, 0)
        name = str(chapter.get("name") or "").strip()
        reading.append(
            {
                "session": session,
                "title": str(manga.get("title") or "未命名漫画"),
                "chapter": name if label in name else f"{label} {name}".strip(),
                "page_start": min(total, start + 1),
                "page_end": min(total, end),
                "total": total,
                "updated_at": state.get("updated_at"),
            }
        )
    reading.sort(key=lambda row: row.get("updated_at") or 0, reverse=True)
    pending = []
    for session, job in list(_pending_jobs.items()):
        manga = job.get("manga") or {}
        pending.append(
            {
                "session": session,
                "title": str(manga.get("title") or "未命名漫画"),
                "chapter": _chapter_label(job.get("chapter") or {}, 0),
            }
        )
    status = dict(_subscription_status)
    status["interval_min"] = max(
        1, int(_cfg("subscription_check_interval", 30) or 30)
    )
    status["push_enabled"] = _cfg_bool("subscription_push_enabled", True)
    status["merge_push"] = _cfg_bool("subscription_merge_push", False)
    quiet, quiet_end = _quiet_state()
    status["quiet_now"] = quiet
    status["quiet_end"] = quiet_end
    status["quiet_hours"] = str(_cfg("subscription_quiet_hours", "") or "")
    status.pop("manual", None)
    status["loop_alive"] = (
        _subscription_task is not None and not _subscription_task.done()
    )
    return {
        "reading_list": reading,
        "pending_list": pending,
        "subscription_check": status,
        "subscription_failures": _dashboard_subscription_failures(),
    }


def _dashboard_end_reading(payload: Any) -> tuple[bool, str]:
    if not isinstance(payload, dict):
        return False, "请求格式不正确。"
    session = str(payload.get("session") or "")
    kind = payload.get("kind", "reading")
    if kind not in ("reading", "pending"):
        return False, "无法识别要处理的会话类型。"
    pending = kind == "pending"
    table = _pending_jobs if pending else _reading_sessions
    if not session or table.pop(session, None) is None:
        return False, "这条记录已经不存在了。"
    return True, "已撤下等待选择格式的下载。" if pending else "已结束这个阅读会话。"


_preview_cover_misses: dict[tuple[str, str], float] = {}


def _cached_cover(manga_id: str) -> bytes | None:
    """样张用封面：先读插件数据目录 covers/ 里的缓存，没有再向 Suwayomi 取并存下。"""
    if not re.fullmatch(r"\d+", manga_id or ""):
        return None
    base_url = _suwayomi_url()
    cache_key = (base_url, manga_id)
    folder = _data_dir() / "covers"
    if base_url != _CONF_DEFAULTS["suwayomi_url"]:
        folder /= hashlib.sha256(base_url.encode()).hexdigest()
    for path in sorted(folder.glob(f"{manga_id}.*")):
        if path.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
            try:
                data = path.read_bytes()
                with PILImage.open(io.BytesIO(data)) as probe:
                    probe.verify()
                return data
            except (OSError, ValueError, SyntaxError, PILImage.DecompressionBombError):
                continue
    if time.monotonic() - _preview_cover_misses.get(cache_key, -600) < 600:
        return None
    try:
        data = _http_bytes(f"{base_url}/api/v1/manga/{manga_id}/thumbnail", timeout=8)
        with PILImage.open(io.BytesIO(data)) as probe:
            suffix = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}.get(probe.format)
            probe.verify()
    except Exception:
        _preview_cover_misses[cache_key] = time.monotonic()
        return None
    _preview_cover_misses.pop(cache_key, None)
    if suffix:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=folder, delete=False) as temp:
                temp_path = Path(temp.name)
                try:
                    temp.write(data)
                    temp.close()
                    temp_path.replace(folder / f"{manga_id}.{suffix}")
                finally:
                    temp.close()
                    temp_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("Could not cache Suwayomi preview cover: %s", exc)
    return data


def _preview_works(kind: str) -> list[dict]:
    subscriptions: dict[str, dict] = {}
    for session, subs in _load_subscriptions().items():
        if session == "tag_subs" or not isinstance(subs, list):
            continue
        for sub in subs:
            if not isinstance(sub, dict):
                continue
            manga_id = str(sub.get("manga_id"))
            if re.fullmatch(r"[0-9]+", manga_id):
                subscriptions.setdefault(str(int(manga_id)), sub)
            if len(subscriptions) == 3:
                break
        if len(subscriptions) == 3:
            break

    ids = list(subscriptions)
    variables = {f"id{i}": int(mid) for i, mid in enumerate(ids)}
    selections = [
        f"m{i}: manga(id: $id{i}) {{ ...PreviewManga }}" for i in range(len(ids))
    ]
    if kind != "notice" and len(ids) < 3:
        selections.append(
            "library: mangas(condition: { inLibrary: true }, first: 3) "
            "{ nodes { ...PreviewManga } }"
        )
    if not selections:
        return []

    declaration = ", ".join("$" + key + ": Int!" for key in variables)
    operation = f"query CardPreview({declaration})" if declaration else "query CardPreview"
    chapter_nodes = (
        "nodes { id name chapterNumber scanlator sourceOrder uploadDate }"
        if kind != "search"
        else "nodes { chapterNumber }"
    )
    try:
        response = _gql(
            f"""{operation} {{ {" ".join(selections)} }}
fragment PreviewManga on MangaType {{
  id title author artist genre status description source {{ id displayName }}
  chapters {{ totalCount {chapter_nodes} }}
}}""",
            variables,
            timeout=8,
        )
        data = response.get("data") or {}
    except Exception as exc:
        logger.warning("Could not load Suwayomi preview metadata: %s", exc)
        data = {}

    records = {mid: data.get(f"m{i}") or {} for i, mid in enumerate(ids)}
    for manga in (data.get("library") or {}).get("nodes") or []:
        records.setdefault(str(manga["id"]), manga)
    works = []
    for mid, live in records.items():
        sub = subscriptions.get(mid) or {}
        cached = sub.get("manga") if isinstance(sub.get("manga"), dict) else {}
        manga = {**cached, **live}
        title = str(manga.get("title") or sub.get("title") or "").strip()
        if not title:
            continue
        chapters = live.get("chapters") or {}
        count = chapters.get("totalCount")
        nodes = chapters.get("nodes") or []
        count_label = ""
        if count is not None:
            count_label = f"{_episode_count(nodes) if nodes and len(nodes) == count else count} 话"
        if count is None and (recorded := len(_subscription_chapter_ids(sub))):
            count_label = f"已记录 {recorded} 条章节"
        author = str(manga.get("author") or manga.get("artist") or "").strip()
        source = live.get("source")
        source_label = (
            _source_label(source)
            if source
            else str(sub.get("source_label") or cached.get("source_label") or "")
        )
        works.append(
            {
                "id": mid,
                "title": title,
                "source_label": source_label,
                "author": author,
                "count_label": count_label,
                "tags": _normalize_genre(manga.get("genre"))[:4],
                "status": _directory_status_text(manga.get("status")),
                "synopsis": _clean_description_multiline(manga.get("description"), 60),
                "description": manga.get("description") or "",
                "chapters": nodes,
            }
        )
        if len(works) == 3:
            break
    return works


def _preview_upload_time(chapter: dict) -> float:
    try:
        timestamp = int(chapter.get("uploadDate") or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, timestamp / 1000 if timestamp > 100_000_000_000 else timestamp)


def _render_card_preview(payload: Any) -> dict[str, Any]:
    """Render a dashboard preview from real subscriptions and Suwayomi records."""
    payload = payload if isinstance(payload, dict) else {}
    colors = {
        "background": _card_color(payload.get("background"), _badge_color()),
        "number_color": _card_color(payload.get("number_color"), _badge_text_color()),
        **_card_options(None, payload.get("style"), payload.get("cover_mode")),
    }
    kind = str(payload.get("kind") or "search")
    if kind not in ("search", "chapter", "notice"):
        kind = "search"
    works = _preview_works(kind)
    images = []
    show_cover = colors["cover_mode"] != "hidden"
    if kind == "chapter":
        caption = "暂无可用于预览的章节目录。"
        if work := next((work for work in works if work["chapters"]), None):
            chapters = work["chapters"]
            if not _is_page_based(work["source_label"]):
                chapters = [
                    chapter
                    for _, chapter in sorted(enumerate(chapters), key=_directory_chapter_key)
                ]
            rows = _chapter_card_rows(chapters[:CHAPTER_FIRST_PAGE_SIZE])
            rest = max(0, len(chapters) - CHAPTER_FIRST_PAGE_SIZE)
            page_count = 1 + math.ceil(rest / CHAPTER_CONTINUATION_PAGE_SIZE)
            if show_cover:
                work["cover"] = _cached_cover(work["id"])
            # 与聊天里的章节目录一致：目录首页同时写话数和目录记录数。
            work["count_label"] = _chapter_count_label(chapters, len(chapters))
            # 与聊天里的目录卡片一致：简介取自作品描述，没有简介时版式不变。
            work["synopsis"] = _clean_description_multiline(work.get("description"), _DIRECTORY_SYNOPSIS_CHARS)
            images = render_chapter_cards(work, [(1, rows)], page_count, **colors)
            caption = "显示真实章节目录的第一页。"
    elif kind == "notice":
        caption = "暂无可用于预览的订阅章节。"
        work = max(
            (work for work in works if work["chapters"]),
            key=lambda work: max(_preview_upload_time(ch) for ch in work["chapters"]),
            default=None,
        )
        if work is not None:
            recent = sorted(
                work["chapters"],
                key=lambda chapter: (
                    _preview_upload_time(chapter), _chapter_sort_key(chapter, 0)
                ),
                reverse=True,
            )[:5]
            rows = _chapter_card_rows(recent)
            labels = tuple(row["label"] for row in rows)
            if show_cover:
                work["cover"] = _cached_cover(work["id"])
            summary = f"最近 {len(labels)} 条"
            if timestamp := _preview_upload_time(recent[0]):
                try:
                    summary += f" · 最近发布 {time.strftime('%Y-%m-%d', time.localtime(timestamp))}"
                except (ValueError, OverflowError, OSError):
                    pass
            images = render_subscription_notice(
                "最新收录章节", summary, work, labels, **colors
            )
            caption = "显示已订阅作品的真实章节。"
    else:
        caption = "订阅和书架暂无可用于预览的作品。"
        if works:
            if show_cover:
                for work in works:
                    work["cover"] = _cached_cover(work["id"])
            images = render_search_cards("馆藏选录", works, **colors)
            caption = "作品取自订阅和书架。"
    if not images:
        return {"image": "", "caption": caption, "kind": kind}
    with PILImage.open(io.BytesIO(images[0])) as card:
        width = 720
        height = round(card.height * width / card.width)
        small = card.convert("RGB").resize(
            (width, height), PILImage.Resampling.LANCZOS
        )
    buffer = io.BytesIO()
    small.save(buffer, "JPEG", quality=85, optimize=True)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return {
        "image": "data:image/jpeg;base64," + encoded,
        "width": width,
        "height": height,
        "kind": kind,
        "caption": caption,
        **colors,
    }


async def _send_file_message(session: str, file_path: Path, display_name: str) -> None:
    ctx = _plugin_context
    if not ctx or not session or not file_path.exists():
        return
    result = MessageEventResult()
    result.chain.append(AstrFile(name=display_name, file=str(file_path)))
    await ctx.send_message(session, result)


async def _send_images(
    session: str,
    title: str,
    page_paths: list[Path],
    per_message: int,
    total_pages: int | None = None,
    page_offset: int = 0,
) -> bool:
    ctx = _plugin_context
    if not ctx or not session:
        return False
    total = len(page_paths)
    chapter_total = total_pages if total_pages is not None else total
    for start in range(0, total, per_message):
        batch = page_paths[start : start + per_message]
        result = MessageEventResult()
        if chapter_total > per_message:
            real_start = page_offset + start
            end = page_offset + min(start + len(batch), total)
            result.chain.append(
                Plain(f"{title}｜第 {real_start + 1}-{end} 页（共 {chapter_total} 页）")
            )
        else:
            result.chain.append(Plain(f"{title}｜共 {chapter_total} 页"))
        for p in batch:
            result.chain.append(Image.fromFileSystem(str(p)))
        if await ctx.send_message(session, result) is False:
            return False
    return True


def _parse_chapter_numbers(text: str, total: int) -> list[dict]:
    """把章节编号（如 1,3,5 或 1-3）解析成章节列表，按编号升序。"""
    picked: list[int] = []
    seen: set = set()
    for part in re.split(r"[,，、\s]+", (text or "").strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)-(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            for n in range(min(a, b), max(a, b) + 1):
                if 1 <= n <= total and n not in seen:
                    seen.add(n)
                    picked.append(n)
            continue
        m = re.fullmatch(r"(\d+)", part)
        if m:
            n = int(m.group(1))
            if 1 <= n <= total and n not in seen:
                seen.add(n)
                picked.append(n)
    return picked  # 返回编号；由调用方映射到章节 dict


@_protect_transfer_cache
def _download_chapters_batch(
    manga: dict,
    chapters: list[dict],
    fmt: str,
    merge: bool,
) -> tuple[Path, int, Path]:
    """批量下载多个章节：fmt=pdf 且 merge 时合并成一个 PDF；
    fmt=zip 时打包成一个 zip（zip 内按章节名分目录）。返回 (输出文件, 总页数, 工作目录)。"""
    title = _sanitize_filename(str(manga.get("title") or "漫画"))
    work_dir = _downloads_dir() / f"batch_{manga.get('id')}_{int(time.time() * 1000)}"
    work_dir.mkdir(parents=True, exist_ok=True)
    per_chapter: list[tuple[dict, list[Path]]] = []
    total_pages = 0
    for idx, ch in enumerate(chapters, 1):
        pages = _ensure_chapter_pages(ch.get("id"))
        if not pages:
            raise RuntimeError(
                f"章节「{_chapter_label(ch, idx - 1)}」暂时无法获取页面，"
                "可能需要在 Suwayomi 中先打开一次或检查源站登录。"
            )
        ch_dir = (
            work_dir / f"{idx:02d}_{_sanitize_filename(_chapter_label(ch, idx - 1))}"
        )
        ch_dir.mkdir(parents=True, exist_ok=True)
        local_pages = _download_pages(pages, ch_dir)
        if not local_pages:
            raise RuntimeError(f"章节「{_chapter_label(ch, idx - 1)}」页面下载失败。")
        per_chapter.append((ch, local_pages))
        total_pages += len(local_pages)
    if fmt == "pdf" and merge:
        all_pages: list[Path] = []
        for _ch, local_pages in per_chapter:
            all_pages.extend(sorted(local_pages))
        safe_name = _sanitize_filename(f"{title}_合集{len(chapters)}话")
        out = work_dir.parent / f"{safe_name}.pdf"
        _build_pdf(all_pages, out)
        return out, total_pages, work_dir
    safe_name = _sanitize_filename(f"{title}_{len(chapters)}话")
    out = work_dir.parent / f"{safe_name}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, (_ch, local_pages) in enumerate(per_chapter, 1):
            folder = _sanitize_filename(_chapter_label(_ch, idx - 1))
            for p in sorted(local_pages):
                zf.write(p, f"{folder}/{p.name}")
    return out, total_pages, work_dir


@_protect_transfer_cache
def _download_chapter_worker(
    manga: dict,
    chapter: dict,
    fmt: str,
    page_urls: list[str] | None = None,
) -> tuple[Path, int, list[Path]]:
    title = _sanitize_filename(str(manga.get("title") or "漫画"))
    chapter_no = _chapter_label(chapter, 0).replace("话", "")
    work_dir = _downloads_dir() / f"{manga.get('id')}_{chapter.get('id')}"
    work_dir.mkdir(parents=True, exist_ok=True)
    pages = (
        page_urls if page_urls is not None else _ensure_chapter_pages(chapter.get("id"))
    )
    if not pages:
        raise RuntimeError(
            "该章节暂时无法获取页面，可能需要在 Suwayomi 中先打开一次或检查源站登录。"
        )
    local_pages = _download_pages(pages, work_dir)
    if not local_pages:
        raise RuntimeError("章节页面下载失败。")
    if fmt in ("image", "jpg", "jpeg", "png"):
        return work_dir, len(local_pages), local_pages
    safe_name = _sanitize_filename(f"{title}_{chapter_no}")
    if fmt == "zip":
        out = work_dir.parent / f"{safe_name}.zip"
        _build_zip(local_pages, out)
    else:
        out = work_dir.parent / f"{safe_name}.pdf"
        _build_pdf(local_pages, out)
    return out, len(local_pages), local_pages


def _cleanup_paths(paths: list[Path]) -> None:
    for p in paths:
        try:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
        except Exception:
            pass


def _reading_chapter_order(chapters: list[dict]) -> list[dict]:
    """按话数去重后的阅读顺序，同一话多版本只留优先级最高的一版。"""
    ordered = sorted(enumerate(chapters), key=lambda t: _chapter_sort_key(t[1], t[0]))
    groups: dict[Any, list[dict]] = {}
    keys: list[Any] = []
    for idx, ch in ordered:
        num = ch.get("chapterNumber")
        if num is not None and str(num).strip() not in ("", "-1", "-1.0"):
            key = ("num", num)
        elif ch.get("sourceOrder") is not None:
            key = ("order", ch.get("sourceOrder"))
        else:
            key = ("idx", idx)
        if key not in groups:
            groups[key] = []
            keys.append(key)
        groups[key].append(ch)
    result: list[dict] = []
    for key in keys:
        group = groups[key]
        best = min(
            group,
            key=lambda c: (
                -_chapter_pref_score(c),
                c.get("sourceOrder") is None,
                c.get("sourceOrder") or 0,
            ),
        )
        result.append(best)
    return result


def _save_reading_session(session: str, state: dict) -> None:
    state["updated_at"] = time.time()
    _reading_sessions.pop(session, None)
    _reading_sessions[session] = state
    while len(_reading_sessions) > 8:
        _reading_sessions.pop(next(iter(_reading_sessions)))


@_protect_transfer_cache
async def _send_reading_batch(
    session: str,
    state: dict,
    forward_event: AstrMessageEvent | None,
    *,
    previous_state: dict | None,
    end_before: int | None = None,
) -> str:
    stale_session = "这批阅读请求已失效，请重新打开漫画。"
    if _reading_sessions.get(session) is not previous_state:
        return stale_session
    page_urls = state.get("page_urls") or []
    total = len(page_urls)
    if not total:
        return "当前章节没有可用的页面。"
    start = int(state.get("page_cursor") or 0)
    batch_size = max(1, int(state.get("batch_size") or 1))
    end = min(start + batch_size, total if end_before is None else end_before)
    selected = page_urls[start:end]
    if not selected:
        return "已经没有更多页面了。"
    chapter = state.get("chapter") or {}
    manga = state.get("manga") or {}
    work_dir = (
        _data_dir()
        / "read"
        / f"{manga.get('id')}_{chapter.get('id')}_{start}_{uuid4().hex}"
    )
    work_dir.mkdir(parents=True, exist_ok=True)
    local_pages: list[Path] = []
    try:
        try:
            local_pages = await asyncio.to_thread(_download_pages, selected, work_dir)
        except Exception as exc:
            logger.warning("Suwayomi reading batch download failed: %s", exc)
            return "当前批次的页面下载失败，请稍后重试。"
        if not local_pages:
            return "当前批次的页面下载失败，请稍后重试。"
        if _reading_sessions.get(session) is not previous_state:
            return stale_session
        title = f"《{manga.get('title') or '未命名漫画'}》{_chapter_label(chapter, 0)}"
        shown_end = start + len(local_pages)
        position = f"第 {start + 1}–{shown_end} 页 / 共 {total} 页"
        try:
            if forward_event is not None:
                sender = {"name": "漫画图书馆", "uin": forward_event.get_self_id()}
                next_action = "下一页" if shown_end < total else "下一话"
                nodes = [
                    Node(
                        content=[
                            Plain(f"{title}\n{position}\n回复「{next_action}」继续。")
                        ],
                        **sender,
                    )
                ]
                nodes.extend(
                    Node(content=[Image.fromFileSystem(str(path))], **sender)
                    for path in local_pages
                )
                await forward_event.send(MessageEventResult(chain=[Nodes(nodes)]))
            else:
                per_message = max(1, int(_cfg("images_per_message", 5) or 5))
                if not await _send_images(
                    session, title, local_pages, per_message, total, start
                ):
                    return "当前批次发送失败，阅读进度已保留，请稍后重试。"
        except Exception as exc:
            logger.warning("Suwayomi reading batch delivery failed: %s", exc)
            mode = "合并转发" if forward_event is not None else "图片"
            return f"当前批次{mode}发送失败，阅读进度已保留，请稍后重试。"
        if _reading_sessions.get(session) is not previous_state:
            return stale_session
        state["page_end"] = shown_end
        _save_reading_session(session, state)
        if forward_event is not None:
            return f"已合并转发{title}，{position}。"
        return f"{title}，当前显示{position}。"
    finally:
        _cleanup_paths(local_pages)
        _cleanup_paths([work_dir])


async def _switch_reading_chapter(
    session: str,
    state: dict,
    forward_event: AstrMessageEvent | None,
    previous_state: dict,
) -> str:
    chapter = state.get("chapter") or {}
    try:
        page_urls = await asyncio.to_thread(_ensure_chapter_pages, chapter.get("id"))
    except Exception as exc:
        logger.warning("suwayomi: switch chapter pages failed: %s", exc)
        return (
            "该章节暂时无法获取页面，可能需要在 Suwayomi 中先打开一次或检查源站登录。"
        )
    if not page_urls:
        return (
            "该章节暂时无法获取页面，可能需要在 Suwayomi 中先打开一次或检查源站登录。"
        )
    state["page_urls"] = page_urls
    state["page_cursor"] = 0
    return await _send_reading_batch(
        session, state, forward_event, previous_state=previous_state
    )


# 已注册的 AI 工具：插件变化时，把插件提供的说明追加到这些工具的说明后面。
_TOOL_NOTE_KEYS = {
    "suwayomi_search": "search",
    "suwayomi_subscribe": "subscribe",
    "suwayomi_toplist": "toplist",
}
_registered_tools: dict[str, tuple[Any, str]] = {}


def _register_tool(context: Any, tool: Any) -> None:
    _registered_tools[tool.name] = (tool, tool.description)
    context.add_llm_tools(tool)


def _refresh_tool_descriptions() -> None:
    notes = current_extras().tool_notes
    for name, (tool, base) in _registered_tools.items():
        extra = list(notes.get(_TOOL_NOTE_KEYS.get(name, ""), []))
        if name == "suwayomi_toplist":
            extra.insert(0, _toplist_tool_notes())
        try:
            tool.description = "\n".join([base, *extra])
        except Exception as exc:
            logger.warning("suwayomi: 更新工具 %s 的说明失败: %s", name, exc)


_TOPLIST_TOOL_BASE = (
    "读取插件提供的外部榜单（例如某个网站的排行页），把榜单条目连封面发给用户，"
    "用户回复序号即可下载或在线阅读。"
    "仅当用户要的榜单在下面的可用榜单里时才调用本工具；普通找漫画、看漫画源热榜用 suwayomi_search。"
)


def _find_toplist(name: Any) -> Toplist | None:
    toplists = _extras().toplists
    text = str(name or "").strip().casefold()
    if not text:
        return toplists[0] if len(toplists) == 1 else None
    for toplist in toplists:
        names = [toplist.name, *toplist.aliases]
        if text in (n.casefold() for n in names):
            return toplist
    matches = [t for t in toplists if text in t.name.casefold()]
    return matches[0] if len(matches) == 1 else None


def _toplist_tool_notes() -> str:
    toplists = _extras().toplists
    if not toplists:
        return "当前没有安装提供外部榜单的插件，不要调用本工具。"
    parts = []
    for toplist in toplists:
        pages = "、".join(label for label, _ in toplist.pages)
        alias = f"（也叫：{'、'.join(toplist.aliases)}）" if toplist.aliases else ""
        about = f"{toplist.description}；" if toplist.description else ""
        parts.append(
            f"「{toplist.name}」{alias}：{about}page 可选 {pages}，默认 {toplist.default_page}。"
        )
    return "可用榜单：" + "".join(parts)


def _toplist_rows(toplist: Toplist, page: str) -> tuple[str, list[dict], str]:
    """读取外部榜单页面，并在插件指定的漫画源里找到每个条目。返回（榜单页名称、作品、错误）。"""
    page_label, url = toplist.page_url(page)
    source = _find_source(toplist.source)
    if not source:
        return page_label, [], f"Suwayomi 里没有安装「{toplist.source}」，读不了这个榜单。"
    try:
        html_text = _download_plugin_resource(url, 2 * 1024 * 1024).decode("utf-8", "replace")
    except Exception as exc:
        logger.warning("suwayomi: 读取外部榜单 %s 失败: %s", url, exc)
        return page_label, [], f"读取榜单失败：{exc}"
    items = {}
    try:
        for matched in toplist.pattern.finditer(html_text, timeout=1):
            groups = matched.groupdict()
            item_id = str(groups.get("id") or "").strip()
            if item_id and len(item_id) <= 128:
                title = re.sub(r"<[^>]+>", "", str(groups.get("title") or "")).strip()
                items.setdefault(item_id, html.unescape(title))
                if len(items) >= 20:
                    break
    except TimeoutError:
        return page_label, [], "解析榜单超时，请检查插件的 pattern。"
    if not items:
        return page_label, [], "这个榜单当前是空的（可能还没生成）。"
    rows = []
    for item_id, title in items.items():
        try:
            found = _fetch_source_manga(
                source, "SEARCH", query=toplist.lookup.replace("{id}", item_id), max_pages=1
            )
        except Exception as exc:
            logger.warning("suwayomi: 榜单条目 %s 解析失败: %s", item_id, exc)
            continue
        if not found:
            continue
        wanted = toplist.url_contains.replace("{id}", item_id)
        one = next(
            (x for x in found if wanted and wanted in str(x.get("url", ""))), found[0]
        )
        rows.append(
            {
                **one,
                "title": one.get("title") or title,
                "source_id": str(source["id"]),
                "source_label": _source_label(source),
            }
        )
    if not rows:
        return page_label, [], "榜单条目都没能在漫画源里找到对应作品，请稍后再试。"
    return page_label, rows, ""


@pydantic_dataclass
class SuwayomiToplistTool(FunctionTool[AstrAgentContext]):
    name: str = "suwayomi_toplist"
    description: str = _TOPLIST_TOOL_BASE
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "toplist": {
                    "type": "string",
                    "description": "榜单名称或别名，见工具说明里的可用榜单；只有一个榜单时可不填。",
                },
                "page": {
                    "type": "string",
                    "description": "榜单页名称，见工具说明；不填用这个榜单的默认页。",
                },
            },
            "required": [],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        session = _session_umo(_event_from_context(context))
        if not session:
            return "无法确定发送目标，请确认这条消息来自受支持的消息平台。"
        if not _extras().toplists:
            return "当前没有安装提供外部榜单的插件。"
        toplist = _find_toplist(kwargs.get("toplist"))
        if toplist is None:
            names = "、".join(t.name for t in _extras().toplists)
            return f"找不到这个榜单。可用的榜单：{names}。"
        try:
            page_label, rows, error = await asyncio.to_thread(
                _toplist_rows, toplist, str(kwargs.get("page") or "")
            )
        except Exception as exc:
            logger.exception("suwayomi: toplist failed")
            return f"读取榜单失败：{exc}"
        if error:
            return error
        hidden: list[str] = []
        rows = _drop_blocked(rows, hidden)
        if not rows:
            return _all_hidden_message(hidden)
        groups = [{"header": None, "results": rows, "source_note": ""}]
        subtitle = f"{toplist.name}·{page_label}"
        try:
            await _send_search_message(session, groups, subtitle)
        except Exception as exc:
            logger.exception("suwayomi: send toplist message failed")
            return f"榜单读取成功但发送失败：{exc}"
        lines = [_format_search_line(i, r, "") for i, r in enumerate(rows, 1)]
        head = f"已读取{subtitle} 前 {len(rows)} 条（文字与封面已发）：\n"
        if note := _hidden_note(hidden):
            head = note + "\n" + head
        return (
            head
            + "\n".join(lines)
            + "\n用户回复序号默认用 suwayomi_download 下载；要在线阅读请说“在线看”。"
        )


@pydantic_dataclass
class SuwayomiSearchTool(FunctionTool[AstrAgentContext]):
    name: str = "suwayomi_search"
    description: str = (
        "仅当用户明确要求搜索/查找/下载漫画、标签、作者、画师，"
        "或要求热榜/换一批/随机时，才调用本工具。"
        "用户只是做知识问答（如“介绍一下某部漫画/有哪些有名的漫画杂志”）时，"
        "直接根据知识回答，不要调用本工具、不要自行去漫画库搜索。"
        "在本机 Suwayomi 漫画库里搜索漫画，并把候选文字与封面一起发给用户。"
        "支持按漫画名、标签、作者、画师搜索；"
        "用户说“搜索XX/找XX”且 XX 是标签词（如纯爱、后宫、百合、校园、奇幻）时，"
        "即使没明说“标签”两个字也必须传 search_type=tag；插件还会自动识别常见标签词兜底，"
        "只返回真正带该标签的漫画，不能把标题碰巧带词但没有该标签的作品混进来；"
        "找特定漫画名时用 search_type=title，找作者用 author，找画师用 artist。"
        "用户说“换一批/换点新的/再来一批”时，继续调用本工具并传相同 keyword 和"
        "search_type（tag 或 artist），不要换关键词，插件会返回该标签/画师下一批不重复的候选；"
        "画师搜索只返回汉化作品，换一批会按原顺序继续抽取后面的汉化作品；"
        "用户说“换个标签/换个画师/搜新词”才换 keyword。"
        "也支持热榜查询：mode=trending。专门适配的源支持日榜/周榜/月榜，"
        "其他源返回 Suwayomi 的热门列表。source 不填时使用插件默认源"
        "（未选定时自动用 Suwayomi 列表里第一个已安装的源）；只有用户明确说“全部/全局/所有源”时才把"
        "search_all_sources=true，按漫画源分组搜索，每个漫画源默认各抽取 3 本"
        "（可在插件设置 global_search_per_source 修改），各源合计仍受 limit 限制；"
        "用户说第几条后，默认用 suwayomi_download 下载；"
        "只有用户明确说“在线看/打开看”时才改用 suwayomi_read 在线阅读。"
        "默认固定 6 条；只有用户明确说出数量（如“看3条”）才改 limit。"
    )
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "keyword": {
                    "type": "string",
                    "description": "搜索词：漫画名（默认）、标签（search_type=tag）、作者（author）、画师（artist）、作品编号（code）。热榜模式可不填。",
                },
                "search_type": {
                    "type": "string",
                    "enum": ["auto", "title", "tag", "author", "artist", "code"],
                    "description": "搜索类型：auto 自动判断（默认）；tag=严格按标签过滤；title=按漫画名；author=按作者；artist=按画师（只返回汉化作品，换一批按原顺序继续）；code=插件定义的作品编号（见工具说明）。用户说“搜纯爱/找后宫/带百合标签”这类标签搜索时必须传 tag。",
                },
                "source": {
                    "type": "string",
                    "description": "Suwayomi 中已安装的具体漫画源名或源 ID，可用 suwayomi_sources 查看。不填用插件默认源；不要在这一项填全局/全部。",
                },
                "search_all_sources": {
                    "type": "boolean",
                    "description": "仅当用户明确要求搜全部/全局/所有源时为 true。默认 false，不要随意开启。",
                },
                "mode": {
                    "type": "string",
                    "enum": ["search", "trending"],
                    "description": "search 普通搜索；trending 热榜。默认 search。",
                },
                "range": {
                    "type": "string",
                    "enum": ["日榜", "周榜", "月榜"],
                    "description": "仅热榜：日榜=过去24小时/今天，周榜=过去7天，月榜=过去30天。默认日榜。",
                },
                "limit": {
                    "type": "integer",
                    "description": "可选，返回条数。默认固定 6；仅用户明确说数量时才填。",
                },
            },
            "required": [],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        session = _session_umo(_event_from_context(context))
        if not session:
            return "无法确定发送目标，请确认这条消息来自受支持的消息平台。"
        query = (kwargs.get("keyword") or "").strip()
        mode = (kwargs.get("mode") or "search").strip().lower()
        search_type = _normalize_search_type(kwargs.get("search_type"))
        source_name = (kwargs.get("source") or "").strip()
        search_all = bool(kwargs.get("search_all_sources") or False)
        if source_name in ("全局", "全部", "所有", "all", "global"):
            search_all = True
            source_name = ""
        if search_all:
            source_name = "全局"
        elif not source_name:
            source_name = await asyncio.to_thread(_default_source_name)
        range_key = _normalize_range(kwargs.get("range") or "日榜")
        range_label = {"day": "日榜", "week": "周榜", "month": "月榜"}[range_key]
        limit = int(kwargs.get("limit") or _cfg("search_limit", 6) or 6)
        limit = max(1, min(limit, 20))
        if mode == "trending":
            if query:
                query = ""
        elif not query:
            return "没有提供搜索关键词。"
        try:
            flat, groups, search_meta = await asyncio.to_thread(
                _search_worker,
                query,
                source_name,
                limit,
                mode == "trending",
                range_key,
                search_type,
            )
        except Exception as exc:
            logger.exception("suwayomi: search failed")
            await asyncio.to_thread(
                _record_search,
                session,
                query,
                {"kind": "trending" if mode == "trending" else search_type},
                source_name,
                range_label if mode == "trending" else "",
                [],
                str(exc),
            )
            return f"搜索失败：{exc}"
        await asyncio.to_thread(
            _record_search,
            session,
            query,
            search_meta,
            source_name,
            range_label if mode == "trending" else "",
            flat,
        )
        if mode == "trending":
            ranked = set(search_meta.get("ranked_sources") or [])
            supported = {row["source_id"] in ranked for row in flat}
            if False in supported:
                range_label = f"热门（专用源按{range_label}）" if True in supported else "热门"
            source_name = "全局" if search_all else flat[0]["source_label"]
            subtitle = f"{source_name}·{range_label}"
        else:
            subtitle = query
            if search_meta.get("kind") in ("tag", "artist"):
                if search_meta.get("exhausted"):
                    subtitle = f"{query}·本轮已翻完"
                elif search_meta.get("is_new"):
                    subtitle = f"{query}·第一批"
                else:
                    subtitle = f"{query}·换一批"
        await _send_search_message(session, groups, subtitle)
        return _format_search_return(
            query,
            flat,
            groups,
            mode == "trending",
            range_label,
            source_name,
            search_meta,
        )


@pydantic_dataclass
class SuwayomiDownloadTool(FunctionTool[AstrAgentContext]):
    name: str = "suwayomi_download"
    description: str = (
        "下载用户选中的漫画章节并发送 PDF/ZIP 或图片；候选来自 suwayomi_search 搜索结果，"
        "或 suwayomi_library 的 list/random 书架抽取（第N部同样用 search_index 编号）。"
        "用户说“第几条”时填 search_index=编号；默认直接下载第一话"
        "（同一章节有多个版本时优先熟肉/汉化版本），不列章节列表；"
        "只有用户明确要求“列章节列表/看看有哪些章节”时才设 list_chapters=true，"
        "目录首页10条、续页13条，打开时显示前两页。用户说“目录下一页/上一页”用 chapter_page_action=next/prev，"
        "说“目录第N页”用 chapter_page=N，从该页起显示最多两页。目录翻页可省略 search_index。"
        "如果用户只说“下一页”，按当前上下文区分目录翻页和在线看翻页。"
        "之后用户选目录编号时带 chapter_index=编号，跨页编号继续累计；"
        "若用户提到具体 id=... 的可带 chapter_id=编号 精确选择重复章节版本。"
        "用户说“把第1、3、5话合并成一个PDF”时填 chapters=1,3,5 且 format=pdf、merge=true，"
        "会下载这些章节合并成一个 PDF；说“按章节打包成压缩包/下载这几话的压缩包”时"
        "填 chapters 且 format=zip，会打包成一个 zip（zip 内按章节名分目录）；"
        "多章节下载是否默认合并由插件配置“多章节默认合并下载”开关控制。"
        "用户说“把这几部漫画都下载了/批量下载这些”时填 mangas=1,2,3（候选编号），"
        "每部漫画独立下载第一话并各自生成 PDF/ZIP 文件。"
        "format 默认 pdf，可选 zip 或 image（发送图片）。"
        "图片超过阈值时工具会先询问用户继续发图片/转 PDF/ZIP，"
        "用户回答后把 choice 设为 images/pdf/zip 继续。"
        "下载一般需要几十秒，JPEG/PNG 页面会先经本地 Suwayomi 缓存。"
    )
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "search_index": {
                    "type": "integer",
                    "description": "用户选中的候选编号（第几条/第几部）：对应 suwayomi_search 结果或 suwayomi_library list/random 书架抽取。",
                },
                "list_chapters": {
                    "type": "boolean",
                    "description": "仅列出章节列表不下载？默认 false。只有用户明确要求列章节时才设 true。",
                },
                "chapter_page": {
                    "type": "integer",
                    "description": "打开指定的目录页，从这个页码起显示最多两页，从1开始。用于目录，不用于在线看的漫画页。",
                },
                "chapter_page_action": {
                    "type": "string",
                    "enum": ["next", "prev"],
                    "description": "最近的章节目录向前或向后翻两页。无需重新提供漫画编号。",
                },
                "chapter_index": {
                    "type": "integer",
                    "description": "从最近目录选章节的全局编号；跨页不重新编号。不填时默认下载第一话。",
                },
                "chapter_id": {
                    "type": "string",
                    "description": "可选，按章节列表里的 id 精确选择，适合同一话有生肉/熟肉等多版本时指定确切版本。",
                },
                "chapters": {
                    "type": "string",
                    "description": "可选，批量下载多个章节：填已列出章节的编号，多个用逗号/空格或连字符（如 1,3,5 或 1-3）。",
                },
                "merge": {
                    "type": "boolean",
                    "description": "仅 chapters 时用：把多个章节合并成一个 PDF（zip 自动按章节分目录）。不填时按插件配置“多章节默认合并下载”决定。",
                },
                "mangas": {
                    "type": "string",
                    "description": "可选，批量下载多部漫画：填 suwayomi_search 候选编号，多个用逗号/空格或连字符（如 1,2,3 或 1-3），每部独立下载第一话并各自生成 PDF/ZIP 文件。",
                },
                "format": {
                    "type": "string",
                    "enum": ["pdf", "zip", "image", "jpg", "jpeg", "png"],
                    "description": "输出格式：pdf（默认）、zip、image/jpg/jpeg/png（逐张发图片）。",
                },
                "choice": {
                    "type": "string",
                    "enum": ["images", "pdf", "zip"],
                    "description": "仅当上一次图片模式因超过阈值询问用户后，用户回答继续发图片/转pdf/转zip 时填写。",
                },
            },
        }
    )

    @_protect_transfer_cache
    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        session = _session_umo(_event_from_context(context))
        if not session:
            return "无法确定发送目标，请确认这条消息来自受支持的消息平台。"
        search_index = kwargs.get("search_index")
        chapter_page = kwargs.get("chapter_page")
        chapter_page_action = (
            str(kwargs.get("chapter_page_action") or "").strip().lower()
        )
        if chapter_page_action not in ("", "next", "prev"):
            return "目录翻页仅支持 next 或 prev。"
        list_chapters = bool(
            kwargs.get("list_chapters")
            or chapter_page is not None
            or chapter_page_action
        )
        chapter_index = kwargs.get("chapter_index")
        chapter_id = kwargs.get("chapter_id")
        chapters_arg = (kwargs.get("chapters") or "").strip()
        mangas_arg = (kwargs.get("mangas") or "").strip()
        merge = kwargs.get("merge")
        if merge is None:
            merge = _cfg_bool("batch_merge_default", True)
        merge = bool(merge)
        fmt = (
            (kwargs.get("format") or str(_cfg("download_format", "pdf")))
            .strip()
            .lower()
        )
        if fmt in ("jpg", "jpeg", "png"):
            fmt = "image"
        if fmt not in ("pdf", "zip", "image"):
            fmt = "pdf"
        choice = (kwargs.get("choice") or "").strip().lower()

        if choice:
            job = _pending_jobs.pop(session, None)
            if not job:
                return "没有找到待处理的漫画下载，请重新用 suwayomi_search 挑选。"
            fmt = {"images": "image", "pdf": "pdf", "zip": "zip"}.get(choice, fmt)
            try:
                out, page_count, local_pages = await asyncio.to_thread(
                    _download_chapter_worker,
                    job["manga"],
                    job["chapter"],
                    fmt,
                )
            except Exception as exc:
                logger.exception("suwayomi: resume download failed")
                return f"下载失败：{exc}"
            if fmt == "image":
                try:
                    await _send_images(
                        session,
                        f"{job['manga'].get('title')}｜{_chapter_label(job['chapter'], 0)}",
                        local_pages,
                        max(1, int(_cfg("images_per_message", 5) or 5)),
                    )
                    _cleanup_paths([out])
                    return f"已把该章节的 {page_count} 张图片发给用户。"
                finally:
                    _cleanup_paths(local_pages)
            await _send_file_message(session, out, out.name)
            work_dir = (
                _downloads_dir()
                / f"{job['manga'].get('id')}_{job['chapter'].get('id')}"
            )
            _cleanup_paths([out])
            _cleanup_paths([work_dir])
            _cleanup_paths(local_pages)
            return f"已下载并发送《{job['manga'].get('title')}》{_chapter_label(job['chapter'], 0)}，共 {page_count} 页，格式：{choice.upper()}。"

        if mangas_arg:
            if fmt not in ("pdf", "zip"):
                return "多部漫画批量下载只支持 PDF 或 ZIP（每部独立一个文件）。"
            nums = _parse_chapter_numbers(mangas_arg, 20)
            if not nums:
                return (
                    "多部漫画编号无效，请用 suwayomi_search 候选里的编号（如 1,2,3）。"
                )
            done: list[str] = []
            fails: list = []
            for n in nums:
                rr = _resolve_search_result(session, n)
                if not rr:
                    fails.append((n, "候选编号不存在"))
                    continue
                manga = {
                    "id": rr["id"],
                    "title": rr.get("title") or "",
                    "source_label": rr.get("source_label") or "",
                    "thumbnailUrl": rr.get("thumbnailUrl")
                    or rr.get("thumbnail_url")
                    or "",
                    "author": rr.get("author") or "",
                    "artist": rr.get("artist") or "",
                    "genre": _normalize_genre(rr.get("genre")),
                    "description": rr.get("description") or "",
                    "status": rr.get("status") or "UNKNOWN",
                }
                try:
                    payload = await asyncio.to_thread(
                        _fetch_manga_and_chapters, rr["id"]
                    )
                    _merge_manga_meta(manga, payload.get("manga") or {})
                    chs = payload.get("chapters") or []
                    if not chs:
                        fails.append((n, "没有可用章节"))
                        continue
                    chapter = _pick_first_chapter(chs)
                    out, pc, lp = await asyncio.to_thread(
                        _download_chapter_worker, manga, chapter, fmt
                    )
                    await _send_file_message(session, out, out.name)
                    _cleanup_paths([out])
                    _cleanup_paths(
                        [_downloads_dir() / f"{manga.get('id')}_{chapter.get('id')}"]
                    )
                    _cleanup_paths(lp)
                    done.append(
                        f"《{manga.get('title') or '未命名'}》{_chapter_label(chapter, 0)}（{pc}页）"
                    )
                except Exception as exc:
                    fails.append((n, str(exc)[:100]))
            head = (
                f"已下载并发送 {len(done)} 部漫画（每部独立一个文件）：\n"
                + "\n".join(f"  - {d}" for d in done)
            )
            if fails:
                head += (
                    "\n失败 "
                    + str(len(fails))
                    + " 部："
                    + "；".join(f"#{n} {msg}" for n, msg in fails)
                )
            return head
        recent = _recent_chapters.get(session)
        if search_index is None and (
            list_chapters
            or chapter_index is not None
            or chapter_id is not None
            or chapters_arg
        ):
            result = recent["manga"] if recent else None
        else:
            result = _resolve_search_result(session, search_index)
        if not result:
            if chapter_page_action or (
                chapter_page is not None and search_index is None
            ):
                return "还没有章节目录，请先选择漫画并打开目录。"
            return "没有找到对应的候选编号，请先调用 suwayomi_search 搜索并发候选列表。"
        if recent and str(recent["manga"].get("id")) != str(result["id"]):
            recent = None
        if chapter_page_action and recent is None:
            return "还没有这部漫画的章节目录，请先打开目录。"

        manga = {
            "id": result["id"],
            "title": result.get("title") or "",
            "source_label": result.get("source_label") or "",
            "thumbnailUrl": result.get("thumbnailUrl")
            or result.get("thumbnail_url")
            or "",
            "author": result.get("author") or "",
            "artist": result.get("artist") or "",
            "genre": _normalize_genre(result.get("genre")),
            "description": result.get("description") or "",
            "status": result.get("status") or "UNKNOWN",
        }
        use_recent = recent and (
            (
                list_chapters
                and (
                    search_index is None
                    or chapter_page is not None
                    or chapter_page_action
                )
            )
            or (
                not list_chapters
                and (
                    chapters_arg
                    or chapter_index is not None
                    or (chapter_id is not None and search_index is None)
                )
            )
        )
        if use_recent:
            cached = recent["chapters"]
            manga = recent["manga"]
        else:
            try:
                payload = await asyncio.to_thread(
                    _fetch_manga_and_chapters, result["id"]
                )
                _merge_manga_meta(manga, payload.get("manga") or {})
                cached = payload.get("chapters") or []
            except Exception as exc:
                logger.exception("Suwayomi chapter lookup failed")
                return f"读取《{manga.get('title')}》章节失败：{exc}"
        if list_chapters:
            if not cached:
                return f"《{manga.get('title')}》没有可用章节。"
            return await _show_chapter_directory(
                session,
                manga,
                cached,
                chapter_page,
                chapter_page_action,
                recent if use_recent else None,
            )

        if chapters_arg:
            if fmt not in ("pdf", "zip"):
                return "批量下载只支持 PDF（合并）或 ZIP（按章节打包），请用 format=pdf 或 format=zip。"
            chs = cached
            if not chs:
                return "还没有章节列表，请先用 suwayomi_download 的 list_chapters=true 列出章节。"
            nums = _parse_chapter_numbers(chapters_arg, len(chs))
            if not nums:
                return f"章节编号无效或超出范围，该漫画共 {len(chs)} 个章节。"
            selected_chs = [chs[n - 1] for n in nums]
            try:
                out, page_count, batch_work = await asyncio.to_thread(
                    _download_chapters_batch, manga, selected_chs, fmt, merge
                )
            except Exception as exc:
                logger.exception("suwayomi: batch download failed")
                return f"批量下载失败：{exc}"
            await _send_file_message(session, out, out.name)
            _cleanup_paths([out])
            _cleanup_paths([batch_work])
            ext = "PDF（合并）" if fmt == "pdf" else "ZIP（按章节分目录）"
            return (
                f"已下载并发送《{manga.get('title') or '未命名'}》共 {len(selected_chs)} 个章节，"
                f"{page_count} 页，格式：{ext}。"
            )

        if chapter_id is not None:
            chapter = _find_chapter_by_id(cached, chapter_id)
            if not chapter:
                return f"在章节列表里找不到 id={chapter_id}，请先列出章节查看 id。"
        elif chapter_index is not None:
            if not recent:
                return "还没有章节列表，请先用 suwayomi_download 的 list_chapters=true 列出章节。"
            try:
                idx = int(chapter_index)
            except (TypeError, ValueError):
                return "章节编号格式不正确。"
            chapters = recent["chapters"]
            if idx < 1 or idx > len(chapters):
                return f"章节编号超出范围，该漫画共 {len(chapters)} 个章节。"
            chapter = chapters[idx - 1]
            manga = recent.get("manga") or manga
        else:
            if not cached:
                return "《" + str(manga.get("title")) + "》没有可用章节。"
            chapter = _pick_first_chapter(cached)

        # Check the image count before sending and reuse the fetched URLs.
        job_pages = None
        if fmt == "image":
            try:
                job_pages = await asyncio.to_thread(
                    _ensure_chapter_pages, chapter.get("id")
                )
            except Exception as exc:
                logger.warning("suwayomi: check pages failed: %s", exc)
                job_pages = []
            if not job_pages:
                return "该章节暂时无法获取页面，可能需要在 Suwayomi 中先打开一次或检查源站登录。"
            threshold = max(1, int(_cfg("image_threshold", 15) or 15))
            if len(job_pages) > threshold:
                _pending_jobs[session] = {
                    "manga": manga,
                    "chapter": chapter,
                    "format": "image",
                }
                return (
                    f"该章节共 {len(job_pages)} 张图片，超过 {threshold} 张。"
                    "请先向用户发送消息询问：继续发图片（images）、转 PDF（pdf）还是转 ZIP（zip）？"
                )
        try:
            out, page_count, local_pages = await asyncio.to_thread(
                _download_chapter_worker, manga, chapter, fmt, job_pages
            )
        except Exception as exc:
            logger.exception("suwayomi: download failed")
            return f"下载失败：{exc}"
        if fmt == "image":
            try:
                await _send_images(
                    session,
                    f"{manga.get('title')}｜{_chapter_label(chapter, 0)}",
                    local_pages,
                    max(1, int(_cfg("images_per_message", 5) or 5)),
                )
                _cleanup_paths([out])
                return f"已把《{manga.get('title')}》{_chapter_label(chapter, 0)}的 {page_count} 张图片发给用户。"
            finally:
                _cleanup_paths(local_pages)
        await _send_file_message(session, out, out.name)
        _cleanup_paths([out])
        work_dir = _downloads_dir() / f"{manga.get('id')}_{chapter.get('id')}"
        _cleanup_paths([work_dir])
        _cleanup_paths(local_pages)
        ext = "PDF" if fmt == "pdf" else "ZIP"
        return f"已下载并发送《{manga.get('title')}》{_chapter_label(chapter, 0)}，共 {page_count} 页，格式：{ext}。"


@pydantic_dataclass
class SuwayomiSourcesTool(FunctionTool[AstrAgentContext]):
    name: str = "suwayomi_sources"
    description: str = (
        "查看本机 Suwayomi 已安装的漫画源，或切换默认搜索源。"
        "用户问“有哪些漫画源/默认源是什么”时用 action=list；"
        "用户说“默认源改成某个源”时用 action=set 并填 source；"
        "用户说“默认源改回自动”时用 action=set 并填 source=自动。"
        "设置会持久保存，重启插件后仍然生效。"
    )
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "set"],
                    "description": "list 列出全部源；set 切换默认搜索源。",
                },
                "source": {
                    "type": "string",
                    "description": "set 时填写 Suwayomi 中已安装的源名或源 ID；填“自动”表示按 Suwayomi 列表取第一个已安装的源。",
                },
            },
            "required": ["action"],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        action = (kwargs.get("action") or "list").strip().lower()
        if action not in ("list", "set"):
            return "suwayomi_sources 的 action 只支持 list 或 set。"
        name = (kwargs.get("source") or "").strip()
        if action == "set":
            if not name:
                return "请提供要切换的源名或源 ID。"
            if name.casefold() in ("全局", "全部", "所有", "all", "global"):
                return "默认源必须是具体漫画源，不能设为全局。"
            if name.casefold() in ("自动", "auto", "默认"):
                ok, message = await asyncio.to_thread(
                    _dashboard_save_settings, {"default_source": ""}
                )
                if not ok:
                    return message
                current = await asyncio.to_thread(_default_source_name)
                if current:
                    return f"默认漫画源已改回自动，当前使用：{current}。"
                return "默认漫画源已改回自动。当前未能确认可用的漫画源。"
        try:
            sources = await asyncio.to_thread(_fetch_sources, True)
        except Exception as exc:
            logger.exception("Could not list Suwayomi sources")
            return f"读取漫画源失败：{exc}"
        if not sources:
            return "Suwayomi 当前没有可用的漫画源。"
        if action == "list":
            configured = _configured_source()
            selected = _find_source(configured, sources) if configured else None
            current = selected or _auto_source(sources)
            lines = [
                f"当前默认源：{_source_label(current)}"
                + ("" if selected else "（自动：Suwayomi 列表里第一个已安装的源）")
            ]
            lines.extend(
                f"{_source_label(source)}（id={source['id']}，lang={source.get('lang') or '—'}）"
                for source in _source_order(sources)
            )
            return "\n".join(lines)
        source = _find_source(name, sources)
        if not source:
            return f"无法确定漫画源“{name}”。请用 suwayomi_sources 查看源列表并指定源 ID。"
        ok, message = await asyncio.to_thread(
            _dashboard_save_settings, {"default_source": str(source["id"])}
        )
        return f"已把默认漫画源切换为：{_source_label(source)}。" if ok else message


@pydantic_dataclass
class SuwayomiReadTool(FunctionTool[AstrAgentContext]):
    name: str = "suwayomi_read"
    description: str = (
        "在线阅读用户从 suwayomi_search 候选里选中的漫画：按批次发送当前章节的页面图片，"
        "并记住会话进度，支持下一页、上一页、下一话、上一话。"
        "QQ 私聊和群聊每批发一条合并转发，转发内含页码和继续阅读提示，成功后简短确认即可。"
        "用户说“在线阅读/打开看”时用 action=open 并填 search_index=编号；"
        "若用户已列过章节并指定第几话，可再填 chapter_index。"
        "继续阅读时按用户要求填 action=next_page/prev_page/next_chapter/prev_chapter；"
        "用户想一次多看几页时可填 batch_size（默认取插件配置 read_batch_pages）。"
        "打开漫画后优先从第一话开始；同一话有熟肉/汉化版本时自动选汉化版。"
    )
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "open",
                        "next_page",
                        "prev_page",
                        "next_chapter",
                        "prev_chapter",
                    ],
                    "description": "open 打开漫画并发首批页面；next_page/prev_page 翻页；next_chapter/prev_chapter 切换章节。",
                },
                "search_index": {
                    "type": "integer",
                    "description": "仅 open 需要：用户选中的候选编号，对应 suwayomi_search 结果或 suwayomi_library list/random 书架抽取。",
                },
                "chapter_index": {
                    "type": "integer",
                    "description": "可选，仅 open：从已列出的章节列表里指定第几话；不填自动从第一话开始。",
                },
                "batch_size": {
                    "type": "integer",
                    "description": "可选，临时指定本次发送页数（1–20）；省略时用插件里的在线阅读默认每批发送页数。",
                },
            },
            "required": ["action"],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        event = _event_from_context(context)
        session = _session_umo(event)
        if not session:
            return "无法确定发送目标，请确认这条消息来自受支持的消息平台。"
        action = (kwargs.get("action") or "").strip().lower()
        if action not in (
            "open",
            "next_page",
            "prev_page",
            "next_chapter",
            "prev_chapter",
        ):
            return "suwayomi_read 的 action 只支持 open、next_page、prev_page、next_chapter、prev_chapter。"
        default_batch_size = _CONF_DEFAULTS["read_batch_pages"]
        try:
            batch_size = int(
                kwargs.get("batch_size")
                or _cfg("read_batch_pages", default_batch_size)
                or default_batch_size
            )
        except (TypeError, ValueError, OverflowError):
            batch_size = default_batch_size
        batch_size = max(1, min(20, batch_size))
        forward_event = event if event.get_platform_name() == "aiocqhttp" else None
        previous_state = _reading_sessions.get(session)

        if action == "open":
            search_index = kwargs.get("search_index")
            result = _resolve_search_result(session, search_index)
            if not result:
                return "没有找到对应的候选编号，请先调用 suwayomi_search 搜索并发候选列表。"
            manga = {
                "id": result["id"],
                "title": result.get("title") or "",
                "source_label": result.get("source_label") or "",
            }
            recent = _recent_chapters.get(session)
            if (
                kwargs.get("chapter_index") is not None
                and recent
                and str(recent["manga"].get("id")) == str(result["id"])
            ):
                cached = recent["chapters"]
            else:
                try:
                    payload = await asyncio.to_thread(
                        _fetch_manga_and_chapters, result["id"]
                    )
                    cached = payload["chapters"]
                except Exception as exc:
                    logger.exception("Suwayomi chapter lookup for reading failed")
                    return f"读取《{manga.get('title')}》章节失败：{exc}"
            if not cached:
                return "《" + str(manga.get("title")) + "》没有可用章节。"
            if kwargs.get("chapter_index") is not None:
                try:
                    idx = int(kwargs["chapter_index"])
                except (TypeError, ValueError):
                    return "章节编号格式不正确。"
                if idx < 1 or idx > len(cached):
                    return f"章节编号超出范围，该漫画共 {len(cached)} 个章节。"
                chapter = cached[idx - 1]
            else:
                chapter = _pick_first_chapter(cached)
            try:
                page_urls = await asyncio.to_thread(
                    _ensure_chapter_pages, chapter.get("id")
                )
            except Exception as exc:
                logger.warning("suwayomi: read open pages failed: %s", exc)
                return "该章节暂时无法获取页面，可能需要在 Suwayomi 中先打开一次或检查源站登录。"
            if not page_urls:
                return "该章节暂时无法获取页面，可能需要在 Suwayomi 中先打开一次或检查源站登录。"
            state = {
                "manga": manga,
                "chapters": cached,
                "order": _reading_chapter_order(cached),
                "chapter": chapter,
                "page_urls": page_urls,
                "page_cursor": 0,
                "batch_size": batch_size,
            }
            return await _send_reading_batch(
                session, state, forward_event, previous_state=previous_state
            )

        state = previous_state
        if not state:
            return "当前没有正在阅读的漫画，请先用 suwayomi_read 的 action=open 打开。"
        current = state["page_cursor"]
        previous_end = state.get("page_end", current + state["batch_size"])
        state = {**state, "batch_size": batch_size}
        page_urls = state.get("page_urls") or []
        total = len(page_urls)

        if action == "next_page":
            if previous_end >= total:
                return "已经是最后一页了。"
            state["page_cursor"] = previous_end
            return await _send_reading_batch(
                session, state, forward_event, previous_state=previous_state
            )

        if action == "prev_page":
            prev_start = max(0, current - batch_size)
            if prev_start == current:
                return "已经是第一页了。"
            state["page_cursor"] = prev_start
            return await _send_reading_batch(
                session,
                state,
                forward_event,
                previous_state=previous_state,
                end_before=current,
            )

        order = state.get("order") or _reading_chapter_order(
            state.get("chapters") or []
        )
        if not order:
            return "该漫画没有可切换的章节。"
        chapter_id = str((state.get("chapter") or {}).get("id"))
        current_pos = next(
            (i for i, ch in enumerate(order) if str(ch.get("id")) == chapter_id),
            None,
        )
        if current_pos is None:
            cur_num = (state.get("chapter") or {}).get("chapterNumber")
            if cur_num is not None and str(cur_num).strip() not in ("", "-1", "-1.0"):
                current_pos = next(
                    (
                        i
                        for i, ch in enumerate(order)
                        if ch.get("chapterNumber") == cur_num
                    ),
                    None,
                )
            if current_pos is None:
                cur_order = (state.get("chapter") or {}).get("sourceOrder")
                current_pos = next(
                    (
                        i
                        for i, ch in enumerate(order)
                        if ch.get("sourceOrder") == cur_order
                    ),
                    None,
                )
            if current_pos is None:
                current_pos = 0
        if action == "next_chapter":
            if current_pos + 1 >= len(order):
                return "已经是最后一话。"
            state["chapter"] = order[current_pos + 1]
        else:
            if current_pos <= 0:
                return "已经是第一话。"
            state["chapter"] = order[current_pos - 1]
        return await _switch_reading_chapter(
            session, state, forward_event, previous_state
        )


@pydantic_dataclass
class SuwayomiSubscribeTool(FunctionTool[AstrAgentContext]):
    name: str = "suwayomi_subscribe"
    description: str = (
        "管理漫画订阅：用户说“订阅第几条/订阅这部漫画”时用 action=subscribe"
        "并填 search_index=编号（对应 suwayomi_search 候选里的第几条）；"
        "取消订阅用 action=unsubscribe，可填 search_index 或 manga_id，"
        "都支持多个用逗号分隔（如 search_index=1,3,5 或 manga_id=123,456）；"
        "查看已订阅作品用 action=list；用户要求“马上检查更新”时用 action=check"
        "检查本会话全部订阅（也可指定 search_index/manga_id 只查一部）。"
        "用户一次性给出多个漫画名称要求“批量订阅/都订阅/把这几部订上”时用"
        "action=batch 并填 names（多个名称用逗号或中文逗号分隔，一次最多 20 个），"
        "可选填 source 限定只在某个漫画源里搜索，默认用配置的默认源。"
        "用户说“订阅XX标签/订阅纯爱/订阅百合/把XX标签订上”时用 action=subscribe_tag"
        "并填 tag=标签词（多个用逗号或顿号分隔，如：纯爱、后宫），"
        "可选 source 限定源（不填默认用当前默认源）；"
        "“取消订阅XX标签”用 action=unsubscribe_tag 并填 tag（同样支持多个）；"
        "用户说“订阅XX画师/订阅XX老师/关注XX作者”时用 action=subscribe_artist"
        "并填 tag=画师名（多个用逗号或顿号分隔），只收录该画师的汉化作品；"
        "“取消订阅XX画师”用 action=unsubscribe_artist 并填 tag；"
        "订阅后插件按 subscription_check_interval 分钟检查一次该标签的新上架作品并推送。"
        "订阅后插件按 subscription_check_interval 分钟检查一次新章节，"
        "发现更新会主动推送通知，通知里的章节带 id，可用 suwayomi_download 的"
        "chapter_id 精确选择重复章节版本。"
    )
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "subscribe",
                        "unsubscribe",
                        "list",
                        "check",
                        "batch",
                        "subscribe_tag",
                        "unsubscribe_tag",
                        "subscribe_artist",
                        "unsubscribe_artist",
                    ],
                    "description": "subscribe 订阅候选漫画；unsubscribe 取消订阅（支持多个）；list 查看已订阅；check 检查更新；batch 按名称批量订阅；subscribe_tag 订阅标签（支持多个）；unsubscribe_tag 取消标签订阅（支持多个）；subscribe_artist 订阅画师（支持多个）；unsubscribe_artist 取消画师订阅（支持多个）。",
                },
                "tag": {
                    "type": "string",
                    "description": "subscribe_tag/unsubscribe_tag 填标签词；subscribe_artist/unsubscribe_artist 填画师名；多个用逗号或顿号分隔。",
                },
                "names": {
                    "type": "string",
                    "description": "batch 时填要订阅的漫画名称，多个名称用逗号或中文逗号分隔，一次最多 20 个。",
                },
                "source": {
                    "type": "string",
                    "description": "可选，batch 时只在该漫画源里搜索，默认使用配置的默认源。",
                },
                "search_index": {
                    "type": "string",
                    "description": "用户刚在 suwayomi_search 候选里选的是第几条；subscribe/unsubscribe/check 可用，unsubscribe 支持多个用逗号分隔（如 1,3,5）。",
                },
                "manga_id": {
                    "type": "string",
                    "description": "可选，直接按漫画 ID 取消订阅或检查；与 search_index 二选一；unsubscribe 支持多个用逗号分隔（如 123,456）。",
                },
            },
            "required": ["action"],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        session = _session_umo(_event_from_context(context))
        if not session:
            return "无法确定发送目标，请确认这条消息来自受支持的消息平台。"
        action = (kwargs.get("action") or "").strip().lower()
        if action not in (
            "subscribe",
            "unsubscribe",
            "list",
            "check",
            "batch",
            "subscribe_tag",
            "unsubscribe_tag",
            "subscribe_artist",
            "unsubscribe_artist",
        ):
            return (
                "suwayomi_subscribe 的 action 只支持 subscribe、unsubscribe、list、"
                "check、batch、subscribe_tag、unsubscribe_tag、"
                "subscribe_artist、unsubscribe_artist。"
            )

        if action in (
            "subscribe_tag",
            "unsubscribe_tag",
            "subscribe_artist",
            "unsubscribe_artist",
        ):
            is_artist = action.endswith("_artist")
            kind = "artist" if is_artist else "tag"
            kind_label = "画师" if is_artist else "标签"
            keywords = [
                t.strip()
                for t in re.split(r"[,，、;；\s]+", kwargs.get("tag") or "")
                if t.strip()
            ]
            if not keywords:
                return f"{kind_label}订阅需要提供 tag（{'画师名' if is_artist else '标签词'}）。"
            if len(keywords) > 20:
                return f"一次最多批量订阅 20 个{kind_label}，请拆分后再试。"
            if action in ("subscribe_tag", "subscribe_artist"):
                source_name = (
                    kwargs.get("source") or ""
                ).strip() or await asyncio.to_thread(_default_source_name)
                ok_count = 0
                exists_count = 0
                details = []
                card_results: list[tuple] = []
                for kw in keywords:
                    created, candidates = await asyncio.to_thread(
                        _subscribe_tag, session, kw, source_name, kind=kind
                    )
                    if not created:
                        exists_count += 1
                        details.append(f"{kind_label}「{kw}」（{source_name}·已订阅）")
                        continue
                    ok_count += 1
                    count = len(candidates)
                    details.append(
                        f"{kind_label}「{kw}」（{source_name}·{count} 部候选）"
                    )
                    card_results.append(
                        (kw, count, [row for row in candidates if not _is_blocked(row)])
                    )
                if card_results and _result_cards_enabled():
                    await _send_tag_subscribe_merged_card(
                        session, card_results, source_name, kind=kind
                    )
                return (
                    f"{kind_label}订阅完成：新增 {ok_count} 个，已存在 {exists_count} 个。\n"
                    + "\n".join(f"- {d}" for d in details)
                    + f"\n之后会按配置间隔自动检查这些{kind_label}的新上架作品并推送。"
                )
            source_name = (kwargs.get("source") or "").strip()
            removed_count = 0
            not_found = []
            for kw in keywords:
                removed = await asyncio.to_thread(
                    _remove_tag_sub, session, kw, source_name or None, kind
                )
                if removed:
                    removed_count += 1
                else:
                    not_found.append(kw)
            msg = f"已取消 {removed_count} 个{kind_label}订阅。"
            if not_found:
                msg += f"未找到：{'、'.join(not_found)}"
            return msg

        if action == "batch":
            names = [
                n.strip()
                for n in re.split(r"[,，;；]", kwargs.get("names") or "")
                if n.strip()
            ]
            if not names:
                return "批量订阅需要提供 names，多个名称用逗号或中文逗号分隔。"
            if len(names) > 20:
                return "一次最多批量订阅 20 部漫画，请拆分后再试。"
            source_name = (kwargs.get("source") or "").strip() or await asyncio.to_thread(
                _default_source_name
            )

            rows = []
            cards_enabled = _result_cards_enabled()
            ok_count = exists_count = fail_count = 0
            for name in names:
                try:
                    flat, _groups, _meta = await asyncio.to_thread(
                        _search_worker, name, source_name, 1, False, "day", "title", False
                    )
                    best = flat[0] if flat else None
                    if not best:
                        raise RuntimeError("没有找到匹配的漫画。")
                except Exception as exc:
                    logger.warning("suwayomi: batch search %s failed: %s", name, exc)
                    rows.append(
                        {
                            "mark": "失败",
                            "title": name,
                            "detail": "未找到匹配结果",
                        }
                    )
                    fail_count += 1
                    continue

                manga_id = str(best.get("id") or "")
                title = best.get("title") or name
                source_label = best.get("source_label") or source_name
                existing = _find_subscription(session, manga_id)
                if existing is not None:
                    rows.append(
                        {
                            **best,
                            "mark": "已有",
                            "title": title,
                            "detail": f"{source_label} · 已记录 {len(_subscription_chapter_ids(existing))} 章",
                            "synopsis": _clean_description_multiline(
                                best.get("description")
                            ),
                        }
                    )
                    exists_count += 1
                    continue

                sub = {
                    "manga_id": manga_id,
                    "title": title,
                    "source_label": source_label,
                    "chapter_ids": [],
                    "created_at": time.time(),
                }
                try:
                    payload = await asyncio.to_thread(
                        _fetch_manga_and_chapters, manga_id
                    )
                except Exception as exc:
                    logger.warning(
                        "Suwayomi batch subscription baseline for %s failed: %s",
                        manga_id,
                        exc,
                    )
                else:
                    _set_subscription_chapter_ids(
                        sub,
                        {
                            str(c["id"])
                            for c in payload["chapters"]
                            if c.get("id") is not None
                        },
                    )
                sub, created = await asyncio.to_thread(
                    _add_work_subscription, session, sub
                )
                ok_count += int(created)
                exists_count += int(not created)
                rows.append(
                    {
                        **best,
                        "mark": "新增" if created else "已有",
                        "title": title,
                        "detail": f"{source_label} · 已记录 {len(_subscription_chapter_ids(sub))} 章",
                        "synopsis": _clean_description_multiline(
                            best.get("description")
                        ),
                    }
                )

            summary = f"{ok_count} 新增, {exists_count} 已存在, {fail_count} 失败"
            if cards_enabled:
                await _send_collection_cards(
                    session,
                    "订阅管理",
                    "批量订阅完成",
                    f"新增 {ok_count} 部 · 已有 {exists_count} 部 · 失败 {fail_count} 部",
                    rows,
                )
            return f"批量订阅完成：{summary}。"

        search_index = kwargs.get("search_index")
        manga_id = kwargs.get("manga_id")
        if (
            action not in ("list", "unsubscribe")
            and search_index is not None
            and str(search_index).strip() != ""
        ):
            result = _resolve_search_result(session, search_index)
            if not result:
                return "没有找到对应的候选编号，请先调用 suwayomi_search 搜索并发候选列表。"
            manga_id = result["id"]

        if action == "subscribe":
            if manga_id is None or str(manga_id).strip() == "":
                return (
                    "订阅需要先由 suwayomi_search 选出候选，然后填 search_index=编号。"
                )
            existing = await asyncio.to_thread(_find_subscription, session, manga_id)
            if existing is not None:
                title = existing.get("title") or manga_id
                count = len(_subscription_chapter_ids(existing))
                return f"《{title}》已在订阅中，当前记录 {count} 个章节。"
            result = None
            if search_index is not None:
                result = _resolve_search_result(session, search_index)
            title = (result or {}).get("title") or ""
            source_label = (result or {}).get("source_label") or ""
            chapters: list[dict] = []
            payload: dict = {}
            try:
                payload = await asyncio.to_thread(_fetch_manga_and_chapters, manga_id)
                chapters = payload.get("chapters") or []
                if not title:
                    title = (payload.get("manga") or {}).get("title") or ""
            except Exception as exc:
                logger.warning("suwayomi: subscribe fetch %s failed: %s", manga_id, exc)
                if not title:
                    return f"订阅失败：无法读取该漫画信息：{exc}"
            sub = {
                "manga_id": str(manga_id),
                "title": title,
                "source_label": source_label,
                "created_at": time.time(),
            }
            _set_subscription_chapter_ids(
                sub,
                {str(c["id"]) for c in chapters if c.get("id") is not None},
            )
            sub, created = await asyncio.to_thread(_add_work_subscription, session, sub)
            count = len(_subscription_chapter_ids(sub))
            if not created:
                title = sub.get("title") or manga_id
                return f"《{title}》已在订阅中，当前记录 {count} 个章节。"
            if _result_cards_enabled():
                card_manga = dict(result or {})
                _merge_manga_meta(card_manga, payload.get("manga") or {})
                if not card_manga.get("source_label"):
                    card_manga["source_label"] = source_label
                card_manga["id"] = str(manga_id)
                await _send_subscription_notice(
                    session, "订阅成功", f"已记录 {count} 章", card_manga
                )
            return (
                f"已订阅《{title or manga_id}》（来源：{source_label or '未知源'}），"
                f"当前记录 {count} 个章节，之后会按配置间隔自动检查新章节。"
            )

        if action == "unsubscribe":
            target_ids: list[str] = []
            if search_index is not None and str(search_index).strip() != "":
                for part in re.split(r"[,，、;\s]+", str(search_index).strip()):
                    if not part:
                        continue
                    result = _resolve_search_result(session, part)
                    if not result:
                        return (
                            f"没有找到对应的候选编号 {part}，"
                            "请先调用 suwayomi_search 搜索并发候选列表。"
                        )
                    target_ids.append(str(result["id"]))
            if manga_id is not None and str(manga_id).strip() != "":
                for part in re.split(r"[,，、;\s]+", str(manga_id).strip()):
                    if part:
                        target_ids.append(str(part))
            if not target_ids:
                return "取消订阅需要填 search_index=编号 或 manga_id（支持多个用逗号分隔）。"
            removed = await asyncio.to_thread(
                _remove_work_subscriptions, session, set(target_ids)
            )
            removed_titles = []
            not_found = []
            for mid in target_ids:
                if (sub := removed.pop(mid, None)) is None:
                    not_found.append(mid)
                else:
                    removed_titles.append(str(sub.get("title") or mid))
            msg = f"已取消订阅 {len(removed_titles)} 部：{'、'.join(removed_titles)}。"
            if not_found:
                msg += f"未找到：{'、'.join(not_found)}"
            return msg

        if action == "list":
            subs = _get_session_subscriptions(session)
            tag_subs = _get_session_tag_subs(session)
            if not subs and not tag_subs:
                return "当前还没有任何订阅（漫画或标签）。"
            if _result_cards_enabled():
                sent_cards = []
                valid_tag_subs = [sub for sub in tag_subs if isinstance(sub, dict)]
                artist_subs = [
                    sub for sub in valid_tag_subs if sub.get("kind") == "artist"
                ]
                tag_only_subs = [
                    sub for sub in valid_tag_subs if sub.get("kind") != "artist"
                ]
                if subs:
                    metadata_slots = asyncio.Semaphore(4)

                    async def load_metadata(sub: dict) -> dict:
                        manga_id = sub.get("manga_id")
                        try:
                            async with metadata_slots:
                                return await asyncio.to_thread(
                                    _fetch_manga_card_metadata, manga_id
                                )
                        except Exception as exc:
                            logger.warning(
                                "Suwayomi: failed to load subscription metadata for %s: %s",
                                manga_id,
                                exc,
                            )
                            return {}

                    metadatas = await asyncio.gather(
                        *(load_metadata(sub) for sub in subs)
                    )
                    rows = []
                    for sub, manga in zip(subs, metadatas):
                        manga_id = sub.get("manga_id")
                        title = (
                            manga.get("title") or sub.get("title") or f"漫画 {manga_id}"
                        )
                        source = (
                            manga.get("source_label")
                            or sub.get("source_label")
                            or "未知源"
                        )
                        count = len(_subscription_chapter_ids(sub))
                        status = _status_text(manga.get("status") or "UNKNOWN")
                        rows.append(
                            {
                                **manga,
                                "title": title,
                                "detail": f"{source} · {count} 章 · ID {manga_id} · {status}",
                                "tags": _normalize_genre(manga.get("genre")),
                                "synopsis": _clean_description_multiline(
                                    manga.get("description")
                                ),
                            }
                        )
                    sent_cards.append(
                        await _send_collection_cards(
                            session,
                            "订阅管理",
                            "漫画订阅列表",
                            f"共 {len(rows)} 部",
                            rows,
                        )
                    )
                for group, kind_label in (
                    (artist_subs, "画师"),
                    (tag_only_subs, "标签"),
                ):
                    if not group:
                        continue
                    group_rows = []
                    for sub in group:
                        keyword = str(sub.get("tag") or "").strip()
                        if not keyword:
                            continue
                        source = (
                            str(sub.get("source") or "").strip()
                            or await asyncio.to_thread(_default_source_name)
                        )
                        count = len(sub.get("seen_ids") or [])
                        first = {}
                        try:
                            if kind_label == "画师":
                                candidates = await asyncio.to_thread(
                                    _build_artist_pool_candidates, keyword, source
                                )
                            else:
                                candidates, _ = await asyncio.to_thread(
                                    _build_tag_pool_candidates, keyword, source
                                )
                            first = next(
                                (
                                    manga
                                    for manga in candidates
                                    if manga.get("thumbnailUrl")
                                    or manga.get("thumbnail_url")
                                ),
                                {},
                            )
                        except Exception as exc:
                            logger.warning(
                                "Suwayomi: failed to find subscription cover: %s", exc
                            )
                        group_rows.append(
                            {
                                **first,
                                "title": keyword,
                                "detail": f"{source} · 已记录 {count} 部作品",
                            }
                        )
                    sent_cards.append(
                        await _send_collection_cards(
                            session,
                            "订阅管理",
                            f"{kind_label}订阅列表",
                            f"共 {len(group_rows)} 个{kind_label}",
                            group_rows,
                        )
                    )
                if sent_cards and all(sent_cards):
                    return (
                        f"已把订阅列表卡片发给用户"
                        f"（漫画 {len(subs)} 部，"
                        f"画师 {len(artist_subs)} 个，"
                        f"标签 {len(tag_only_subs)} 个）。"
                    )
            lines = []
            if subs:
                lines.append(f"已订阅 {len(subs)} 部漫画：")
                for i, sub in enumerate(subs, 1):
                    title = sub.get("title") or f"漫画 {sub.get('manga_id')}"
                    source = sub.get("source_label") or "未知源"
                    count = len(_subscription_chapter_ids(sub))
                    lines.append(
                        f"{i}. 《{title}》（来源：{source}，已记录章节：{count}）"
                    )
            if tag_subs:
                if lines:
                    lines.append("")
                lines.extend(_format_tag_subs(tag_subs).strip().splitlines())
            return "\n".join(lines)

        subs = _get_session_subscriptions(session)
        tag_subs = _get_session_tag_subs(session)
        targets = []
        if manga_id is not None and str(manga_id).strip() != "":
            sub = _find_subscription(session, manga_id)
            if sub:
                targets.append(sub)
        else:
            targets = subs
        if not targets and not tag_subs:
            return "当前没有可检查的订阅，先订阅一部漫画或标签吧。"
        reports = []
        for sub in targets:
            title = sub.get("title") or f"漫画 {sub.get('manga_id')}"
            new_chapters, delivered = await _check_subscription(session, sub)
            if new_chapters:
                delivery = "已推送" if delivered else "本次推送失败，下次检查会重试"
                reports.append(
                    f"《{title}》新增 {len(new_chapters)} 个章节，{delivery}。"
                )
            elif _subscription_failure_key(
                session, "work", str(sub.get("manga_id"))
            ) in _subscription_checkpoints:
                reports.append(f"《{title}》的通知已发送，订阅记录等待保存。")
            else:
                reports.append(f"《{title}》没有新章节。")
        for ts in tag_subs:
            tag = ts.get("tag") or ""
            label = "画师" if ts.get("kind") == "artist" else "标签"
            new_results, delivered, source_error, waiting = await _check_tag_subscription(
                session, ts
            )
            if new_results:
                delivery = "已推送" if delivered else "本次推送失败，下次检查会重试"
                reports.append(
                    f"{label}「{tag}」有 {len(new_results)} 部新作品，{delivery}。"
                )
            elif not source_error:
                reports.append(f"{label}「{tag}」没有新作品。")
            if source_error:
                reports.append(f"{label}「{tag}」检查异常：{source_error[:200]}。")
            if waiting:
                reports.append(f"{label}「{tag}」还有 {waiting} 部待推送。")
        return "\n".join(reports)


@pydantic_dataclass
class SuwayomiLibraryTool(FunctionTool[AstrAgentContext]):
    name: str = "suwayomi_library"
    description: str = (
        "管理 Suwayomi 书架（收藏）：把搜索结果加入/移出书架，或查看书架。"
        "用户说“加进书架/收藏/加入书架/收进书架”时用 action=add（默认）；"
        "“移出书架/取消收藏/删除收藏”用 action=remove；"
        "“看看书架/我收藏了什么/书架里有什么”用 action=list（默认只显示前 20 部并提示总数）；"
        "用户说“随机抽一部/随机来一部/帮我从书架挑一部/换个口味”用 action=random，"
        "count 可指定抽几部（默认 1）。"
        "查看或随机抽取后，按工具返回的实际发送形式回复。"
        "如果结果已直接发出，只需简短提示用户如何按编号选择。"
        "search_index 填候选编号（如 1,3,5，对应 suwayomi_search 结果的第几条），支持批量；"
        "也可以直接给 manga_id（数字 ID），多个用逗号/空格分隔。"
    )
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["add", "remove", "list", "random"],
                    "description": "add=加入书架（默认）、remove=移出书架、list=查看书架（前20部）、random=随机抽书架漫画。",
                },
                "search_index": {
                    "type": "string",
                    "description": "候选编号，多个用逗号/空格分隔（如 1,3,5），对应 suwayomi_search 刚发结果的第几条。",
                },
                "manga_id": {
                    "type": "string",
                    "description": "漫画数字 ID，多个用逗号/空格分隔；与 search_index 二选一。",
                },
                "count": {
                    "type": "integer",
                    "description": "仅 random 时用：随机抽几部，默认 1。",
                },
            },
            "required": [],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        action = (kwargs.get("action") or "add").strip().lower()
        if action not in ("add", "remove", "list", "random"):
            return f"不支持的操作：{action}。"
        session = _session_umo(_event_from_context(context))
        if not session:
            return "无法确定发送目标，请确认这条消息来自受支持的消息平台。"
        if action in ("list", "random"):
            random_pick = action == "random"
            try:
                nodes = await asyncio.to_thread(_fetch_library_mangas)
                if not nodes:
                    return "书架是空的，还没有收藏任何漫画。"
                total = len(nodes)
                hidden: list[str] = []
                if random_pick:
                    pool = _drop_blocked(nodes, hidden)
                    if not pool:
                        return _all_hidden_message(hidden)
                    count = min(max(1, int(kwargs.get("count") or 1)), len(pool))
                    shown = random.sample(pool, count)
                    heading = "随机抽取"
                    summary = f"从书架 {total} 部漫画里随机抽了 {count} 部"
                else:
                    shown = nodes[:20]
                    heading = "我的书架"
                    summary = f"书架共 {total} 部漫画（显示前 {len(shown)} 部）"
                _remember_library_nodes(session, shown)

                lines = [f"{summary}："]
                lines.extend(
                    f"{index}. {manga.get('title') or '未命名漫画'}（ID {manga.get('id')}）"
                    for index, manga in enumerate(shown, 1)
                )
                lines.append("想看哪部，回复「看第 N 部」或「下载第 N 部」。")
                if note := _hidden_note(hidden):
                    lines.append(note)
                if not random_pick and total > len(shown):
                    lines.append("想换换口味，也可以说「从书架里随机抽几部」。")
                listing = "\n".join(lines)

                cards_enabled = _result_cards_enabled()
                if cards_enabled and await _send_library_card(
                    session, shown, summary, heading, show_creator=random_pick
                ):
                    return f"发送形式：图片卡片已直接发出。\n{listing}"

                reason = "图片卡片发送未完成" if cards_enabled else "漫画卡片已关闭"
                if ctx := _plugin_context:
                    text = MessageEventResult().message(
                        f"{reason}，以下是文字版。\n\n{listing}"
                    )
                    try:
                        if await ctx.send_message(session, text) is not False:
                            return f"发送形式：编号文字列表已直接发出（{reason}）。\n{listing}"
                    except Exception as exc:
                        logger.warning("Suwayomi library text delivery failed: %s", exc)
                return f"{reason}。请在回复中直接展示以下编号文字列表。\n{listing}"
            except Exception as exc:
                logger.exception("Suwayomi library %s failed", action)
                operation = "随机抽取" if random_pick else "读取书架"
                return f"{operation}失败：{exc}"
        works = (kwargs.get("search_index") or "").strip()
        allow_id = False
        if not works:
            works = (kwargs.get("manga_id") or "").strip()
            allow_id = True
        if not works:
            return "请提供要加入/移出书架的候选编号（search_index）或 manga_id。"
        manga_ids = _resolve_manga_ids(works, session, allow_id=allow_id)
        if not manga_ids:
            return "没有解析到有效的漫画编号/ID，请确认候选编号或 manga_id 是否正确。"
        in_lib = action == "add"
        ok: list = []
        fail: list = []
        for mid in manga_ids:
            try:
                await asyncio.to_thread(_set_in_library, mid, in_lib)
                ok.append(mid)
            except Exception as exc:
                fail.append((mid, str(exc)[:120]))
        verb = "加入书架" if in_lib else "移出书架"
        lines = [f"已把 {len(ok)} 部漫画{verb}："]
        for mid in ok:
            lines.append(f"- id {mid} 成功")
        if fail:
            lines.append(f"失败 {len(fail)} 部：")
            for mid, detail in fail:
                lines.append(f"- id {mid}：{detail}")
        return "\n".join(lines)


class SuwayomiPlugin(Star):
    def __init__(self, context: Context, config: Any = None):
        super().__init__(context)
        global _client, _plugin_config, _plugin_context
        _client = self._client = SuwayomiClient(_UA)
        self._source_plugin_task: asyncio.Task | None = None
        _plugin_config = self.config = config or {}
        _plugin_context = self.context
        _load_dashboard_settings()
        _registered_tools.clear()
        for tool in (
            SuwayomiSearchTool(),
            SuwayomiDownloadTool(),
            SuwayomiSourcesTool(),
            SuwayomiReadTool(),
            SuwayomiSubscribeTool(),
            SuwayomiLibraryTool(),
            SuwayomiToplistTool(),
        ):
            _register_tool(self.context, tool)
        try:
            _source_plugin_dir().mkdir(parents=True, exist_ok=True)
            _reload_source_plugins(force=True)
        except Exception:
            logger.exception("suwayomi: 读取插件失败")

    async def initialize(self) -> None:
        global _subscription_task
        if _subscription_task is not None and not _subscription_task.done():
            return
        try:
            state = await asyncio.to_thread(_read_state)
            receipts = state.get("subscription_checkpoints")
            if isinstance(receipts, dict):
                saved = {
                    ident: receipt
                    for ident, receipt in receipts.items()
                    if isinstance(receipt, dict)
                    and isinstance(receipt.get("current"), dict)
                    and isinstance(receipt.get("updated"), dict)
                }
                for ident, receipt in saved.items():
                    if _subscription_checkpoints.setdefault(ident, receipt) == receipt:
                        _saved_subscription_checkpoints.add(ident)
        except OSError as exc:
            logger.warning("Could not load Suwayomi subscription delivery backups: %s", exc)
        self._register_page_api()
        logger.info("suwayomi: 插件初始化，开始订阅检查任务")
        self._source_plugin_task = asyncio.create_task(_watch_source_plugins())
        _subscription_task = asyncio.create_task(_subscription_loop())

    async def terminate(self) -> None:
        global _client, _subscription_task
        task, _subscription_task = _subscription_task, None
        source_task, self._source_plugin_task = self._source_plugin_task, None
        if source_task is not None:
            source_task.cancel()
        routes = getattr(self.context, "registered_web_apis", None)
        if isinstance(routes, list):
            routes[:] = [
                route for route in routes if getattr(route[1], "__self__", None) is not self
            ]
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        if source_task is not None:
            try:
                await source_task
            except asyncio.CancelledError:
                pass
        if _client is self._client:
            _client = None
        await asyncio.to_thread(self._client.close)

    def _register_page_api(self) -> None:
        register_api = getattr(self.context, "register_web_api", None)
        if not callable(register_api):
            return
        register_api(
            f"{PAGE_API_PREFIX}/status",
            self._page_status,
            ["GET"],
            "Suwayomi dashboard status",
        )
        register_api(
            f"{PAGE_API_PREFIX}/settings",
            self._page_save_settings,
            ["POST"],
            "Suwayomi dashboard settings",
        )
        register_api(
            f"{PAGE_API_PREFIX}/subscriptions/remove",
            self._page_remove_subscription,
            ["POST"],
            "Remove a Suwayomi subscription",
        )
        register_api(
            f"{PAGE_API_PREFIX}/subscriptions/check",
            self._page_check_subscriptions,
            ["POST"],
            "Check Suwayomi subscriptions now",
        )
        register_api(
            f"{PAGE_API_PREFIX}/subscriptions/status",
            self._page_subscription_status,
            ["GET"],
            "Read Suwayomi subscription check progress",
        )
        register_api(
            f"{PAGE_API_PREFIX}/reading/end",
            self._page_end_reading,
            ["POST"],
            "End a Suwayomi reading session",
        )
        register_api(
            f"{PAGE_API_PREFIX}/subscriptions/test-push",
            self._page_test_push,
            ["POST"],
            "Send a test subscription notice",
        )
        register_api(
            f"{PAGE_API_PREFIX}/connection/test",
            self._page_test_connection,
            ["POST"],
            "Test a Suwayomi connection",
        )
        register_api(
            f"{PAGE_API_PREFIX}/server/info",
            self._page_server_info,
            ["POST"],
            "Suwayomi server information",
        )
        register_api(
            f"{PAGE_API_PREFIX}/cache/stats",
            self._page_cache_stats,
            ["POST"],
            "Plugin cache usage",
        )
        register_api(
            f"{PAGE_API_PREFIX}/cache/clear",
            self._page_clear_cache,
            ["POST"],
            "Clear plugin cache",
        )
        register_api(
            f"{PAGE_API_PREFIX}/search/try",
            self._page_try_search,
            ["POST"],
            "Try a Suwayomi search",
        )
        register_api(
            f"{PAGE_API_PREFIX}/search/log/clear",
            self._page_clear_search_log,
            ["POST"],
            "Clear Suwayomi search log",
        )
        for route, handler, title in (
            ("plugins/reload", self._page_reload_source_plugins, "Reload manga library plugins"),
            ("plugins/toggle", self._page_toggle_source_plugin, "Enable or disable a manga library plugin"),
            ("plugins/import", self._page_import_source_plugin, "Import a manga library plugin"),
            ("plugins/import-url", self._page_import_source_plugin_url, "Import a manga library plugin from a URL"),
        ):
            register_api(f"{PAGE_API_PREFIX}/{route}", handler, ["POST"], title)
        register_api(
            f"{PAGE_API_PREFIX}/search/seen/clear",
            self._page_clear_search_memory,
            ["POST"],
            "Clear Suwayomi search history",
        )
        register_api(
            f"{PAGE_API_PREFIX}/cards/preview",
            self._page_card_preview,
            ["POST"],
            "Preview Suwayomi chat cards",
        )

    async def _page_check_subscriptions(self) -> dict:
        ok, message = _request_subscription_check()
        return {"ok": ok, "message": message, "data": {**_dashboard_runtime_snapshot(), "message": message, "failed": not ok}}

    async def _page_subscription_status(self) -> dict:
        runtime = _dashboard_runtime_snapshot()
        return {
            "ok": True,
            "data": {
                "subscription_check": runtime["subscription_check"],
                "subscription_failures": runtime["subscription_failures"],
                "push_log": await asyncio.to_thread(_dashboard_push_log),
            },
        }

    async def _page_end_reading(self) -> dict:
        if request is None:
            return {"ok": False, "message": "页面请求上下文不可用。"}
        payload = await request.get_json(silent=True)
        ok, message = _dashboard_end_reading(payload)
        return {"ok": ok, "message": message, "data": {**_dashboard_runtime_snapshot(), "message": message, "failed": not ok}}

    async def _page_test_push(self) -> dict:
        if request is None:
            return {"ok": False, "message": "页面请求上下文不可用。"}
        try:
            payload = await request.get_json(silent=True)
            ok, message = await _dashboard_test_push(payload)
            return {"ok": ok, "message": message, "data": {"message": message, "failed": not ok}}
        except Exception:
            logger.exception("Could not send a Suwayomi test notice")
            return {"ok": False, "message": "测试推送失败，请查看 AstrBot 日志。"}

    async def _page_test_connection(self) -> dict:
        if request is None:
            return {"ok": False, "message": "页面请求上下文不可用。"}
        try:
            payload = await request.get_json(silent=True)
            data = await asyncio.to_thread(_dashboard_test_connection, payload)
            message = "连接正常。" if data["passed"] else "连接有问题。"
            return {"ok": True, "message": message, "data": {**data, "message": message}}
        except Exception:
            logger.exception("Could not test the Suwayomi connection")
            return {"ok": False, "message": "测试连接失败，请查看 AstrBot 日志。"}

    async def _page_server_info(self) -> dict:
        try:
            payload = await request.get_json(silent=True) if request is not None else None
            refresh = bool((payload or {}).get("refresh")) if isinstance(payload, dict) else False
            data = await asyncio.to_thread(_dashboard_server_info, refresh)
            return {"ok": True, "data": data}
        except Exception:
            logger.exception("Could not read Suwayomi server information")
            return {"ok": False, "message": "读取服务器信息失败，请查看 AstrBot 日志。"}

    async def _page_cache_stats(self) -> dict:
        try:
            return {"ok": True, "data": {"cache": await asyncio.to_thread(_dashboard_cache_stats)}}
        except Exception:
            logger.exception("Could not measure plugin cache")
            return {"ok": False, "message": "统计缓存失败。"}

    async def _page_clear_cache(self) -> dict:
        if request is None:
            return {"ok": False, "message": "页面请求上下文不可用。"}
        try:
            payload = await request.get_json(silent=True)
            ok, message = await asyncio.to_thread(_dashboard_clear_cache, payload)
            stats = await asyncio.to_thread(_dashboard_cache_stats)
            return {"ok": ok, "message": message, "data": {"cache": stats, "message": message, "failed": not ok}}
        except Exception:
            logger.exception("Could not clear plugin cache")
            return {"ok": False, "message": "清理缓存失败，请稍后重试。"}

    async def _page_try_search(self) -> dict:
        if request is None:
            return {"ok": False, "message": "页面请求上下文不可用。"}
        try:
            payload = await request.get_json(silent=True)
            ok, message, data = await asyncio.to_thread(_dashboard_try_search, payload)
            return {"ok": ok, "message": message, "data": {**data, "message": message, "failed": not ok}}
        except Exception:
            logger.exception("Could not run a Suwayomi trial search")
            return {"ok": False, "message": "试搜失败，请查看 AstrBot 日志。"}

    async def _page_clear_search_log(self) -> dict:
        try:
            ok, message = await asyncio.to_thread(_dashboard_clear_search_log)
            return {"ok": ok, "message": message, "data": {"search_log": [], "message": message}}
        except Exception:
            logger.exception("Could not clear Suwayomi search log")
            return {"ok": False, "message": "清除近期检索失败，请稍后重试。"}

    async def _page_source_plugin_action(self, action, failure: str) -> dict:
        if request is None:
            return {"ok": False, "message": "页面请求上下文不可用。"}
        try:
            payload = await request.get_json(silent=True)
            ok, message, data = await asyncio.to_thread(action, payload)
            return {
                "ok": ok,
                "message": message,
                "data": {"source_plugins": data, "message": message, "failed": not ok},
            }
        except Exception:
            logger.exception("Manga library plugin action failed")
            return {"ok": False, "message": failure}

    async def _page_reload_source_plugins(self) -> dict:
        return await self._page_source_plugin_action(
            lambda _payload: _dashboard_reload_source_plugins(), "重新读取插件失败，请查看 AstrBot 日志。"
        )

    async def _page_toggle_source_plugin(self) -> dict:
        return await self._page_source_plugin_action(
            _dashboard_toggle_source_plugin, "切换插件失败，请查看 AstrBot 日志。"
        )

    async def _page_import_source_plugin(self) -> dict:
        return await self._page_source_plugin_action(
            _dashboard_import_source_plugin, "导入插件失败，请查看 AstrBot 日志。"
        )

    async def _page_import_source_plugin_url(self) -> dict:
        return await self._page_source_plugin_action(
            _dashboard_import_source_plugin_url, "从网址导入插件失败，请查看 AstrBot 日志。"
        )

    async def _page_clear_search_memory(self) -> dict:
        try:
            ok, message = await asyncio.to_thread(_dashboard_clear_search_memory)
            memory = await asyncio.to_thread(_dashboard_search_memory)
            return {"ok": ok, "message": message, "data": {"search_memory": memory, "message": message}}
        except Exception:
            logger.exception("Could not clear Suwayomi search history")
            return {"ok": False, "message": "清空查重记录失败，请稍后重试。"}

    async def _page_card_preview(self) -> dict:
        if request is None:
            return {"ok": False, "message": "页面请求上下文不可用。"}
        try:
            payload = await request.get_json(silent=True)
            data = await asyncio.to_thread(_render_card_preview, payload)
            return {"ok": True, "data": data}
        except Exception:
            logger.exception("Could not render a Suwayomi card preview")
            return {"ok": False, "message": "卡片预览生成失败。"}

    async def _page_remove_subscription(self) -> dict:
        if request is None:
            return {"ok": False, "message": "页面请求上下文不可用。"}
        try:
            payload = await request.get_json(silent=True)
            return await asyncio.to_thread(_dashboard_remove_subscription, payload)
        except Exception:
            logger.exception(
                "Could not delete a Suwayomi subscription from the dashboard"
            )
            return {"ok": False, "message": "删除订阅失败，请稍后重试。"}

    async def _page_status(self) -> dict:
        try:
            data = await asyncio.to_thread(_dashboard_status_snapshot)
            data.update(_dashboard_runtime_snapshot())
            data["push_log"] = await asyncio.to_thread(_dashboard_push_log)
            return {"ok": True, "data": data}
        except Exception as exc:
            return {
                "ok": False,
                "message": str(exc)[:300],
                "data": {
                    "connected": False,
                    "error": str(exc)[:300],
                    "config": _dashboard_snapshot(),
                },
            }

    async def _page_save_settings(self) -> dict:
        if request is None:
            return {"ok": False, "message": "页面请求上下文不可用"}
        try:
            payload = await request.get_json(silent=True) or {}
            ok, message = await asyncio.to_thread(
                _dashboard_save_settings,
                payload.get("settings") or {},
                str(payload.get("action") or "").strip(),
            )
        except Exception as exc:
            return {"ok": False, "message": str(exc)[:300]}
        return {
            "ok": ok,
            "message": message,
            "data": {"message": message, "failed": not ok},
            "settings": {
                key: "" if key in _DASHBOARD_SECRET_KEYS else value
                for key, value in _dashboard_settings.items()
            },
        }
