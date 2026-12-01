import contextvars
import io
import os
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
from pathlib import Path

from PIL import (
    Image,
    ImageColor,
    ImageDraw,
    ImageEnhance,
    ImageFilter,
    ImageFont,
    ImageOps,
)

WIDTH = 1080
LEFT = 60
RIGHT = 1032
PAPER = "#f4efe6"
INK = "#1c1a17"
MUTED = "#665e53"
RULE = "#d8cfc0"
RED = "#b93928"
CHIP = "#e8e0d2"
CHAPTER_FIRST_PAGE_SIZE = 10
CHAPTER_CONTINUATION_PAGE_SIZE = 13
WORKS_PER_CARD = 6

_WINDOWS_FONTS = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
_NOTO = Path("/usr/share/fonts/opentype/noto")
_PINGFANG = Path("/System/Library/Fonts/PingFang.ttc")
_FONTS = {
    "regular": (
        _WINDOWS_FONTS / "msyh.ttc",
        _NOTO / "NotoSansCJK-Regular.ttc",
        _PINGFANG,
    ),
    "bold": (_WINDOWS_FONTS / "msyhbd.ttc", _NOTO / "NotoSansCJK-Bold.ttc", _PINGFANG),
    "book": (
        _WINDOWS_FONTS / "simsun.ttc",
        _NOTO / "NotoSerifCJK-Regular.ttc",
        _PINGFANG,
    ),
    "numeral": (
        _WINDOWS_FONTS / "georgia.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf"),
        Path("/System/Library/Fonts/Supplemental/Georgia.ttf"),
    ),
    "mono": (
        _WINDOWS_FONTS / "consola.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
        Path("/System/Library/Fonts/Menlo.ttc"),
    ),
    "symbols": (
        _WINDOWS_FONTS / "seguisym.ttf",
        Path("/usr/share/fonts/truetype/noto/NotoSansSymbols2-Regular.ttf"),
        Path("/System/Library/Fonts/Apple Symbols.ttf"),
    ),
}


@lru_cache(maxsize=48)
def _font(size: int, role: str = "regular") -> ImageFont.FreeTypeFont:
    for path in _FONTS[role]:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size)
            except OSError:
                continue
    if role != "regular":
        return _font(size)
    raise OSError("No CJK font found for Suwayomi cards")


@lru_cache(maxsize=32)
def _missing_glyph(face: ImageFont.FreeTypeFont) -> tuple[tuple[int, int], bytes]:
    mask = face.getmask(chr(0x10FFFF))
    return mask.size, bytes(mask)


@lru_cache(maxsize=256)
def _symbol_face(face: ImageFont.FreeTypeFont, char: str) -> ImageFont.FreeTypeFont:
    mask = face.getmask(char)
    if (mask.size, bytes(mask)) == _missing_glyph(face):
        return _font(face.size, "symbols")
    return face


def _runs(value: str, face: ImageFont.FreeTypeFont):
    for active, chars in groupby(
        value,
        lambda char: (
            _symbol_face(face, char)
            if unicodedata.category(char).startswith("S")
            else face
        ),
    ):
        yield "".join(chars), active


def _width(value: str, face: ImageFont.FreeTypeFont) -> float:
    return sum(active.getlength(text) for text, active in _runs(value, face))


def _label(draw, xy, value, size, color=INK, role="regular", anchor="lt"):
    face = _font(size, role)
    runs = list(_runs(value, face))
    if len(runs) <= 1:
        draw.text(
            xy, value, fill=color, font=runs[0][1] if runs else face, anchor=anchor
        )
        return
    x, top = xy
    width = _width(value, face)
    if anchor[0] == "r":
        x -= width
    elif anchor[0] == "m":
        x -= width / 2
    bounds = [active.getbbox(text, anchor="ls") for text, active in runs]
    upper = min(box[1] for box in bounds)
    lower = max(box[3] for box in bounds)
    baseline = top - upper if anchor[1] == "t" else top - (upper + lower) / 2
    for text, active in runs:
        draw.text((x, baseline), text, fill=color, font=active, anchor="ls")
        x += active.getlength(text)


def _wrap(value, width, size, role="bold", limit=2, prefer_spaces=True) -> list[str]:
    face = _font(size, role)
    remaining = " ".join(str(value or "").split())
    result = []
    for index in range(limit):
        if not remaining:
            break
        if _width(remaining, face) <= width:
            result.append(remaining)
            break
        suffix = "…" if index == limit - 1 else ""
        end = 1
        while (
            end < len(remaining)
            and _width(remaining[: end + 1] + suffix, face) <= width
        ):
            end += 1
        if prefer_spaces and not suffix and " " in remaining[:end]:
            space = remaining.rfind(" ", 0, end)
            if space >= end // 2:
                end = space
        result.append(remaining[:end].rstrip() + suffix)
        remaining = remaining[end:].lstrip()
    return result


@dataclass(frozen=True)
class _Palette:
    paper: str
    accent: str
    ink: str = INK
    muted: str = MUTED
    rule: str = RULE
    chip: str = CHIP


def _palette(background: str, number_color: str) -> _Palette:
    if background.lower() == PAPER:
        return _Palette(background, number_color)

    channels = [channel / 255 for channel in ImageColor.getrgb(background)]
    red, green, blue = [
        channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    luminance = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    if luminance < 0.18:
        return _Palette(
            background, number_color, "#fffaf3", "#f4eee4", "#948a7c", "#302b25"
        )
    ink = "#000000" if luminance < 0.23 else INK
    muted = MUTED if luminance >= 0.70 else ink
    return _Palette(background, number_color, ink, muted)


def _line(draw, y, left=LEFT, color=RULE, weight=2):
    draw.line((left, y, RIGHT, y), fill=color, width=weight)


def _canvas(height, colors: _Palette):
    image = Image.new("RGB", (WIDTH, height), colors.paper)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 11, height), fill=colors.accent)
    return image, draw


def _cover(image, xy, size, payload: bytes | None, title: str, outline: str):
    x, y = xy
    width, height = size
    block = _load_cover(payload, size, _COVER_MODE.get(), _COVER_TONES.get())
    if block is None:
        colors = ("#2f4a5a", "#6e3b3b", "#3e5641", "#755a38")
        fill = colors[sum(map(ord, title or "·")) % len(colors)]
        block = _bookplate(size, title, fill, "#c8bca8", PAPER)
    mask = Image.new("L", (width * 3, height * 3))
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, mask.width - 1, mask.height - 1), radius=30, fill=255
    )
    image.paste(block, (x, y), mask.resize(size, Image.Resampling.LANCZOS))
    ImageDraw.Draw(image).rounded_rectangle(
        (x, y, x + width - 1, y + height - 1), radius=10, outline=outline, width=2
    )


def _tags(draw, x, y, tags, colors: _Palette, max_visible=3):
    size, pad, gap = 35, 15, 12
    face = _font(size)
    for visible in range(min(max_visible, len(tags)), -1, -1):
        chips = [
            (_wrap(tag, 220, size, "regular", 1) or [""])[0] for tag in tags[:visible]
        ]
        if hidden := len(tags) - visible:
            chips.append(f"+{hidden}")
        widths = [round(_width(chip, face)) + 2 * pad for chip in chips]
        if sum(widths) + gap * max(0, len(widths) - 1) <= RIGHT - x:
            break
    else:
        return
    for chip, width in zip(chips, widths):
        draw.rounded_rectangle((x, y, x + width, y + 48), radius=8, fill=colors.chip)
        _label(draw, (x + width // 2, y + 25), chip, size, colors.muted, anchor="mm")
        x += width + gap


def _meta(draw, x, y, item, color, size=37):
    creator = item.get("author") or item.get("artist")
    values = [
        item.get("source_label"),
        item.get("code"),
        creator,
        item.get("count_label"),
    ]
    values = [str(value).strip() for value in values if value and str(value).strip()]
    if values:
        width = RIGHT - x
        line = " · ".join(values)
        if item.get("count_label") and len(values) > 1:
            while size > 30 and _width(line, _font(size, "regular")) > width:
                size -= 1
            if _width(line, _font(size, "regular")) > width:
                line = " · ".join([values[-1], *values[:-1]])
        text = _wrap(line, width, size, "regular", 1)[0]
        _label(draw, (x, y), text, size, color)


def _encode(image: Image.Image) -> bytes:
    with io.BytesIO() as buffer:
        image.save(buffer, "JPEG", quality=88, optimize=True, subsampling=0)
        return buffer.getvalue()


def _classic_search_cards(
    subtitle: str,
    entries: list[dict],
    *,
    background: str = PAPER,
    number_color: str = RED,
) -> list[bytes]:
    """Render search results in the same numbered order as the input.

    Args:
        subtitle: Search keyword or ranking label.
        entries: Comic metadata and optional cover bytes.
        background: Card paper color.
        number_color: Number and accent color.

    Returns:
        One JPEG per group of up to six candidates.
    """
    colors = _palette(background, number_color)
    images = []
    total = len(entries)
    for offset in range(0, total, WORKS_PER_CARD):
        page = entries[offset : offset + WORKS_PER_CARD]
        top, row_height = 202, 256
        bottom = top + len(page) * row_height
        image, draw = _canvas(bottom + 99, colors)
        _label(draw, (LEFT, 44), "搜索结果", 37, colors.accent, "bold")
        heading = _wrap(subtitle or "漫画", 675, 57, "book", 1)[0]
        _label(draw, (LEFT, 105), heading, 57, colors.ink, role="book")
        _label(draw, (RIGHT, 119), f"{total} 部作品", 38, colors.muted, anchor="rt")
        _line(draw, 183, color=colors.ink, weight=4)
        for row_index, item in enumerate(page):
            y = top + row_index * row_height
            title = item.get("title") or "未命名漫画"
            tags = item.get("tags") or []
            index = offset + row_index + 1
            _label(
                draw, (148, y + 61), f"{index:02d}", 80, colors.accent, "numeral", "rt"
            )
            _cover(
                image, (184, y + 32), (128, 192), item.get("cover"), title, colors.rule
            )
            title_lines = _wrap(title, RIGHT - 350, 52)
            block_height = len(title_lines) * 61 + 44 + (58 if tags else 0)
            content_y = y + (row_height - block_height) // 2
            for line_index, line in enumerate(title_lines):
                _label(
                    draw,
                    (350, content_y + line_index * 61),
                    line,
                    52,
                    colors.ink,
                    role="bold",
                )
            meta_y = content_y + len(title_lines) * 61 + 5
            _meta(draw, 350, meta_y, item, colors.muted)
            if tags:
                _tags(draw, 350, meta_y + 47, tags, colors)
            if row_index + 1 < len(page):
                _line(draw, y + row_height, 350, colors.rule)
        _line(draw, bottom + 4, color=colors.ink, weight=3)
        _label(
            draw,
            (LEFT, bottom + 36),
            "回复作品编号，查看章节或开始阅读",
            36,
            colors.muted,
        )
        images.append(_encode(image))
    return images


def _classic_chapter_cards(
    work: dict,
    pages: list[tuple[int, list[dict]]],
    page_count: int,
    *,
    background: str = PAPER,
    number_color: str = RED,
) -> list[bytes]:
    """Render one JPEG per requested directory page.

    Args:
        work: The selected comic's metadata and optional cover bytes.
        pages: One-based page numbers and their chapter rows.
        page_count: Total number of pages in the directory.
        background: Card paper color.
        number_color: Number and accent color.

    Returns:
        JPEGs in directory order.
    """
    colors = _palette(background, number_color)
    images = []
    remaining = page_count - pages[-1][0] if pages else 0
    # 有简介时在封面下方留一块简介区（最多 3 行），没有简介时版式不变。
    synopsis_lines = _wrap_synopsis(work.get("synopsis"), RIGHT - LEFT - 28, 33, 3)
    synopsis_extra = 30 + 46 * len(synopsis_lines) if synopsis_lines else 0
    for page, entries in pages:
        first = page == 1
        top, row_height = (528 + synopsis_extra if first else 190), 103
        bottom = top + row_height * len(entries)
        image, draw = _canvas(bottom + 96, colors)
        _label(draw, (LEFT, 44), "章节目录", 37, colors.accent, "bold")
        _label(
            draw,
            (RIGHT, 54),
            f"第 {page} / {page_count} 页",
            38,
            colors.muted,
            anchor="rt",
        )
        _line(draw, 114, color=colors.ink, weight=4)
        if first:
            title = work.get("title") or "未命名漫画"
            _cover(
                image, (LEFT, 149), (180, 270), work.get("cover"), title, colors.rule
            )
            title_lines = _wrap(title, RIGHT - 279, 64, "book", 2)
            for index, line in enumerate(title_lines):
                _label(draw, (279, 169 + index * 71), line, 64, colors.ink, role="book")
            meta_y = 175 + 71 * len(title_lines)
            _meta(draw, 279, meta_y, work, colors.muted, 38)
            if work.get("tags"):
                _tags(draw, 279, meta_y + 58, work["tags"], colors, max_visible=6)
            if synopsis_lines:
                synopsis_y = 449
                draw.rectangle(
                    (LEFT, synopsis_y + 6, LEFT + 4, synopsis_y + 46 * len(synopsis_lines) - 8),
                    fill=colors.rule,
                )
                for index, line in enumerate(synopsis_lines):
                    _label(draw, (LEFT + 26, synopsis_y + index * 46), line, 33, colors.muted)
            _line(draw, top - 77, color=colors.ink, weight=3)
        _label(draw, (64, top - 57), "编号", 36, colors.muted)
        _label(draw, (178, top - 57), "章节 / 版本", 36, colors.muted)
        _label(draw, (1028, top - 57), "章节 ID", 36, colors.muted, anchor="rt")
        _line(draw, top - 10, color=colors.rule)
        for index, chapter in enumerate(entries):
            y = top + index * row_height
            number = f"{chapter['index']:02d}"
            number_size = 59
            while (
                number_size > 32 and _width(number, _font(number_size, "numeral")) > 91
            ):
                number_size -= 1
            _label(
                draw, (149, y + 24), number, number_size, colors.accent, "numeral", "rt"
            )
            cid = str(chapter.get("id") if chapter.get("id") is not None else "—")
            id_size = 36
            while id_size > 28 and _width(cid, _font(id_size, "mono")) > 206:
                id_size -= 1
            id_width = _width(cid, _font(id_size, "mono"))
            id_left = 1028 - id_width
            title_right = min(776, id_left - 30)
            if version := chapter.get("version"):
                version_x = min(688, id_left - 202)
                chip = (_wrap(version, 150, 34, "regular", 1) or [""])[0]
                chip_width = round(_width(chip, _font(34))) + 28
                draw.rounded_rectangle(
                    (version_x, y + 27, version_x + chip_width, y + 76),
                    radius=8,
                    fill=colors.chip,
                )
                _label(
                    draw,
                    (version_x + chip_width // 2, y + 52),
                    chip,
                    34,
                    colors.muted,
                    anchor="mm",
                )
                title_right = version_x - 17
            chapter_lines = _wrap(chapter["label"], title_right - 178, 37, limit=2)
            for line_index, line in enumerate(chapter_lines):
                _label(
                    draw,
                    (
                        178,
                        y + (31 if len(chapter_lines) == 1 else 10) + line_index * 42,
                    ),
                    line,
                    37,
                    colors.ink,
                    role="bold",
                )
            _label(draw, (1028, y + 35), cid, id_size, colors.muted, "mono", "rt")
            if index + 1 < len(entries):
                _line(draw, y + row_height - 1, 178, colors.rule)
        _line(draw, bottom, color=colors.ink, weight=3)
        if remaining:
            footer = "回复章节编号选择 · 回复目录下一页继续查看"
        else:
            footer = "回复编号选择章节 · 同话多版本可用 ID 区分"
        _label(draw, (LEFT, bottom + 35), footer, 36, colors.muted)
        images.append(_encode(image))
    return images


def _collection_header(draw, section, heading, summary, page, page_count, colors):
    _label(draw, (LEFT, 44), section, 37, colors.accent, "bold")
    if page_count > 1:
        _label(
            draw,
            (RIGHT, 54),
            f"第 {page} / {page_count} 页",
            35,
            colors.muted,
            anchor="rt",
        )
    title = (_wrap(heading, RIGHT - LEFT, 58, "book", 1) or [section])[0]
    _label(draw, (LEFT, 107), title, 58, colors.ink, "book")
    bottom = 190
    if summary:
        line = (_wrap(summary, RIGHT - LEFT, 34, "regular", 1) or [""])[0]
        _label(draw, (LEFT, 186), line, 34, colors.muted)
        bottom = 244
    _line(draw, bottom, color=colors.ink, weight=4)
    return bottom + 18


def _classic_collection_cards(
    section: str,
    heading: str,
    summary: str,
    entries: list[dict],
    *,
    footer: str = "",
    first_page: int = 1,
    page_count: int | None = None,
    background: str = PAPER,
    number_color: str = RED,
) -> list[bytes]:
    """Render library and subscription lists in the same order as their entries.

    Args:
        section: Small heading for the collection type.
        heading: Main title above the entries.
        summary: Count or context shown below the title.
        entries: Rows with titles, optional marks, covers, and metadata.
        footer: Optional instruction shown below the entries.
        first_page: Page number of the first image in this batch.
        page_count: Total pages when the caller sends the list in batches.
        background: Card paper color.
        number_color: Number and accent color.

    Returns:
        One JPEG per group of up to six entries.
    """
    colors = _palette(background, number_color)
    has_marks = any(row.get("index") is not None or row.get("mark") for row in entries)
    cover_x, text_x = (184, 350) if has_marks else (LEFT, 225)
    text_width = RIGHT - text_x
    page_count = page_count or (len(entries) + WORKS_PER_CARD - 1) // WORKS_PER_CARD
    images = []
    for offset in range(0, len(entries), WORKS_PER_CARD):
        page = first_page + offset // WORKS_PER_CARD
        rows = []
        for row in entries[offset : offset + WORKS_PER_CARD]:
            title = str(row.get("title") or "未命名漫画").strip() or "未命名漫画"
            lines = [
                (line, 48, "bold", colors.ink, 58)
                for line in _wrap(title, text_width, 48)
            ]
            for key, size, color in (
                ("detail", 34, colors.muted),
                ("synopsis", 32, colors.muted),
            ):
                lines.extend(
                    (line, size, "regular", color, 43)
                    for line in _wrap(row.get(key), text_width, size, "regular", 2)
                )
            tags = row.get("tags") or []
            content_height = sum(line[4] for line in lines) + (55 if tags else 0)
            rows.append(
                (row, title, lines, tags, content_height, max(222, content_height + 42))
            )

        header_height = 262 if summary else 208
        bottom = header_height + sum(row[-1] for row in rows)
        image, draw = _canvas(bottom + (92 if footer else 42), colors)
        y = _collection_header(
            draw, section, heading, summary, page, page_count, colors
        )
        for row, title, lines, tags, content_height, row_height in rows:
            _cover(
                image,
                (cover_x, y + (row_height - 184) // 2),
                (126, 184),
                row.get("cover"),
                title,
                colors.rule,
            )
            if (index := row.get("index")) is not None:
                number = f"{index:02d}"
                size = 70 if len(number) < 3 else 48 if len(number) < 4 else 34
                _label(
                    draw,
                    (148, y + row_height // 2),
                    number,
                    size,
                    colors.accent,
                    "numeral",
                    "rm",
                )
            elif mark := row.get("mark"):
                color = colors.accent if mark != "已有" else colors.muted
                draw.rounded_rectangle(
                    (62, y + row_height // 2 - 24, 153, y + row_height // 2 + 24),
                    radius=8,
                    fill=colors.chip,
                )
                _label(draw, (107, y + row_height // 2), mark, 31, color, "bold", "mm")

            text_y = y + (row_height - content_height) // 2
            for line, size, role, color, line_height in lines:
                _label(draw, (text_x, text_y), line, size, color, role)
                text_y += line_height
            if tags:
                _tags(draw, text_x, text_y, tags, colors)
            y += row_height
            if y < bottom:
                _line(draw, y, text_x, colors.rule)
        _line(draw, bottom + 3, color=colors.ink, weight=3)
        if footer:
            _label(draw, (LEFT, bottom + 31), footer, 34, colors.muted)
        images.append(_encode(image))
    return images


def _classic_subscription_notice(
    heading: str,
    summary: str,
    item: dict,
    chapters: tuple[str, ...],
    *,
    background: str = PAPER,
    number_color: str = RED,
) -> list[bytes]:
    """Render a subscription confirmation or chapter update.

    Args:
        heading: Notice title.
        summary: Current subscription status or count of new chapters.
        item: Work title, cover, status, metadata, tags, and synopsis.
        chapters: Chapter labels to display in order.
        background: Card paper color.
        number_color: Number and accent color.

    Returns:
        The notice and any additional pages of chapters as JPEGs.
    """
    colors = _palette(background, number_color)
    title = str(item.get("title") or "未命名漫画").strip() or "未命名漫画"
    meta_x = 278
    available = RIGHT - meta_x
    title_lines = _wrap(title, available, 57, "book", 2)
    detail = _wrap(item.get("detail"), available, 35, "regular", 2)
    synopsis = _wrap(item.get("synopsis"), available, 33, "regular", 3)
    chips = [item.get("status") or "状态未知", *(item.get("tags") or [])]
    hero_height = max(
        314, 56 + len(title_lines) * 67 + len(detail) * 44 + len(synopsis) * 43
    )
    page_size = 12
    page_count = max(1, (len(chapters) + page_size - 1) // page_size)
    header_height = 262 if summary else 208
    images = []
    for page in range(1, page_count + 1):
        start = (page - 1) * page_size
        labels = chapters[start : start + page_size]
        list_top = header_height + (hero_height + 20 if page == 1 else 0)
        bottom = list_top + (64 + 68 * len(labels) if labels else 0)
        image, draw = _canvas(bottom + 45, colors)
        top = _collection_header(
            draw, "漫画订阅", heading, summary, page, page_count, colors
        )
        if page == 1:
            _cover(
                image,
                (LEFT, top + 18),
                (180, 260),
                item.get("cover"),
                title,
                colors.rule,
            )
            y = top + 14
            for line in title_lines:
                _label(draw, (meta_x, y), line, 57, colors.ink, "book")
                y += 67
            for line in detail:
                _label(draw, (meta_x, y), line, 35, colors.muted)
                y += 44
            _tags(draw, meta_x, y, chips, colors, max_visible=4)
            y += 57
            for line in synopsis:
                _label(draw, (meta_x, y), line, 33, colors.muted)
                y += 43
        if labels:
            _line(draw, list_top, color=colors.rule)
            _label(draw, (LEFT, list_top + 18), "更新章节", 34, colors.accent, "bold")
            for index, label in enumerate(labels, start + 1):
                y = list_top + 64 + (index - start - 1) * 68
                _line(draw, y, 162, colors.rule)
                _label(
                    draw,
                    (140, y + 15),
                    f"{index:02d}",
                    41,
                    colors.accent,
                    "numeral",
                    "rt",
                )
                text = (_wrap(label, RIGHT - 172, 36, "bold", 1) or ["—"])[0]
                _label(draw, (172, y + 17), text, 36, colors.ink, "bold")
        _line(draw, bottom + 3, color=colors.ink, weight=3)
        images.append(_encode(image))
    return images


# ---------------------------------------------------------------------------
# 卡片样式与封面处理
#
# style: "classic"（古典纸张，默认）或 "showcase"（橱窗：深色底、封面为主角）
# cover_mode: "original" 原色 / "soft" 柔和 / "ink" 墨印 / "hidden" 隐去
# ---------------------------------------------------------------------------

CARD_STYLES = ("classic", "showcase")
COVER_MODES = ("original", "soft", "ink", "hidden")
_COVER_MODE = contextvars.ContextVar("comic_card_cover_mode", default="original")
_COVER_TONES = contextvars.ContextVar("comic_card_cover_tones", default=(INK, PAPER, RED))


_NO_LINE_START = set("，。、；：！？）》」』”’…·.,;:!?)")


def _wrap_k(value, width, size, role="bold", limit=2, prefer_spaces=True) -> list[str]:
    """折行并避头：标点不放在行首，挪回上一行末尾。"""
    lines = _wrap(value, width, size, role, limit, prefer_spaces)
    for i in range(1, len(lines)):
        while lines[i] and lines[i][0] in _NO_LINE_START and not lines[i - 1].endswith("…"):
            lines[i - 1] += lines[i][0]
            lines[i] = lines[i][1:]
    return [line for line in lines if line]


def _wrap_synopsis(value, width, size, limit) -> list[str]:
    """简介折行：以中日文为主时按字折行（不因为偶尔的空格提前断行），并做避头。"""
    text = str(value or "")
    cjk = sum(1 for ch in text if "\u3040" <= ch <= "\u30ff" or "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff")
    return _wrap_k(text, width, size, "regular", limit, prefer_spaces=cjk * 3 < len(text))


def _hex_mix(a: str, b: str, t: float) -> str:
    ra, rb = ImageColor.getrgb(a)[:3], ImageColor.getrgb(b)[:3]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ra, rb))


def _lum(value: str) -> float:
    channels = [c / 255 for c in ImageColor.getrgb(value)[:3]]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _treat_cover(art: Image.Image, mode: str, tones: tuple[str, str, str]) -> Image.Image:
    """按封面处理方式调色。tones = (墨色, 纸色, 强调色)。"""
    ink, paper, accent = tones
    if mode == "soft":
        art = ImageEnhance.Color(art).enhance(0.42)
        art = ImageEnhance.Contrast(art).enhance(0.9)
        art = Image.blend(art, Image.new("RGB", art.size, paper), 0.2)
    elif mode == "ink":
        dark, light = (ink, paper) if _lum(ink) < _lum(paper) else (paper, ink)
        gray = ImageOps.autocontrast(ImageOps.grayscale(art), cutoff=1)
        mid = _hex_mix(_hex_mix(dark, light, 0.5), accent, 0.18)
        art = ImageOps.colorize(gray, black=dark, white=light, mid=mid)
    return art


def _load_cover(payload: bytes | None, size: tuple[int, int], mode: str, tones) -> Image.Image | None:
    if not payload or mode == "hidden":
        return None
    try:
        with Image.open(io.BytesIO(payload)) as original:
            art = ImageOps.exif_transpose(original).convert("RGB")
            art = ImageOps.fit(art, size, method=Image.Resampling.LANCZOS)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    return _treat_cover(art, mode, tones)


def _bookplate(size: tuple[int, int], title: str, fill: str, line: str, text: str) -> Image.Image:
    """没有封面（或隐去封面）时的书签式扉页：边框 + 竖排书名前几个字。"""
    width, height = size
    block = Image.new("RGB", size, fill)
    draw = ImageDraw.Draw(block)
    inset = max(6, width // 11)
    draw.rectangle((inset, inset, width - inset - 1, height - inset - 1), outline=line, width=2)
    draw.rectangle(
        (inset + 5, inset + 5, width - inset - 6, height - inset - 6),
        outline=_hex_mix(fill, line, 0.45),
        width=1,
    )
    chars = [c for c in (title or "").strip() if not c.isspace()]
    count = 4 if height / width > 1.3 else 3
    chars = chars[:count] or ["·"]
    face = max(14, round(min(width * 0.34, (height - 4 * inset) / (len(chars) * 1.18))))
    top = height / 2 - (len(chars) - 1) * face * 0.59
    for i, char in enumerate(chars):
        _label(draw, (width / 2, top + i * face * 1.18), char, face, text, "book", "mm")
    return block


# ---------------------------- 橱窗样式 ----------------------------

SC_BG = "#141418"
SC_SURFACE = "#1f2027"
SC_LINE = "#2e2f38"
SC_TEXT = "#f3f0ea"
SC_MUTED = "#a6a29a"
SC_PAD = 48


@dataclass(frozen=True)
class _Showcase:
    accent: str
    accent_text: str
    label: str
    tones: tuple[str, str, str]


def _showcase(number_color: str) -> _Showcase:
    accent = number_color
    if _lum(accent) < 0.06:
        accent = _hex_mix(accent, "#ffffff", 0.3)
    accent_text = "#16110a" if _lum(accent) > 0.4 else "#ffffff"
    label = accent if _lum(accent) > 0.2 else _hex_mix(accent, "#ffffff", 0.42)
    return _Showcase(accent, accent_text, label, ("#101014", "#efe9dd", accent))


def _sc_canvas(height: int):
    image = Image.new("RGB", (WIDTH, height), SC_BG)
    return image, ImageDraw.Draw(image)


def _sc_rounded_paste(image, block, xy, radius):
    w, h = block.size
    mask = Image.new("L", (w * 3, h * 3))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * 3 - 1, h * 3 - 1), radius=radius * 3, fill=255)
    image.paste(block, xy, mask.resize((w, h), Image.Resampling.LANCZOS))


def _sc_cover(image, xy, size, payload, title, theme: _Showcase, mode: str, radius=14):
    block = _load_cover(payload, size, mode, theme.tones)
    if block is None:
        tones = ("#3b2f52", "#24414f", "#55283a", "#2f4a3a", "#57442a")
        fill = tones[sum(map(ord, title or "·")) % len(tones)]
        block = _bookplate(size, title, fill, "#c9a45c", "#f3ead8")
    _sc_rounded_paste(image, block, xy, radius)


def _sc_backdrop(image, payload, title, theme: _Showcase, mode: str, height: int):
    """页头背景：放大模糊的封面（隐去时用强调色渐变），向下渐隐到底色。"""
    art = _load_cover(payload, (WIDTH // 4, height // 4), mode, theme.tones)
    if art is None:
        art = Image.new("RGB", (WIDTH // 4, height // 4), _hex_mix(theme.accent, SC_BG, 0.55))
    art = art.resize((WIDTH, height), Image.Resampling.BICUBIC).filter(ImageFilter.GaussianBlur(26))
    art = Image.blend(art, Image.new("RGB", art.size, SC_BG), 0.52)
    fade = Image.linear_gradient("L").resize((WIDTH, height))
    image.paste(Image.new("RGB", (WIDTH, height), SC_BG), (0, 0))
    image.paste(art, (0, 0), ImageOps.invert(fade))


def _sc_header(draw, theme: _Showcase, kicker: str, heading: str, right: str = "", y: int = 44):
    _label(draw, (SC_PAD, y), kicker, 30, theme.label, "bold")
    if right:
        _label(draw, (WIDTH - SC_PAD, y + 4), right, 28, SC_MUTED, anchor="rt")
    title = (_wrap_k(heading, WIDTH - 2 * SC_PAD, 60, "bold", 1) or [kicker])[0]
    _label(draw, (SC_PAD, y + 50), title, 60, SC_TEXT, "bold")
    return y + 140


def _sc_badge(draw, center, text, theme: _Showcase, radius=32):
    cx, cy = center
    draw.ellipse((cx - radius - 3, cy - radius - 3, cx + radius + 3, cy + radius + 3), fill=SC_BG)
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=theme.accent)
    size = 32 if text.isdigit() and len(text) <= 2 else 26 if text.isdigit() else 22
    _label(draw, (cx, cy + 1), text, size, theme.accent_text, "bold", "mm")


def _sc_pill(draw, x, y, text, size=24, fill=SC_SURFACE, color=SC_MUTED):
    face = _font(size)
    width = round(_width(text, face)) + 24
    draw.rounded_rectangle((x, y, x + width, y + size + 18), radius=(size + 18) // 2, fill=fill)
    _label(draw, (x + width // 2, y + (size + 18) // 2 + 1), text, size, color, anchor="mm")
    return x + width + 8


def _sc_footer(draw, y, text, theme: _Showcase):
    face = _font(30, "bold")
    width = round(_width(text, face)) + 80
    x = (WIDTH - width) // 2
    draw.rounded_rectangle((x, y, x + width, y + 64), radius=32, fill=SC_SURFACE, outline=theme.accent, width=2)
    _label(draw, (WIDTH // 2, y + 33), text, 30, SC_TEXT, "bold", "mm")
    return y + 64


SC_COLS = 3
SC_GAP = 28
SC_COL_W = (WIDTH - 2 * SC_PAD - (SC_COLS - 1) * SC_GAP) // SC_COLS
SC_COVER_H = round(SC_COL_W * 1.42)


def _sc_grid(image, draw, y, rows, theme: _Showcase, mode: str):
    """封面墙：三列，封面左上角编号角标，底部压来源。返回下一行的 y。"""
    for start in range(0, len(rows), SC_COLS):
        chunk = rows[start : start + SC_COLS]
        heights = []
        for col, row in enumerate(chunk):
            x = SC_PAD + col * (SC_COL_W + SC_GAP)
            title = str(row.get("title") or "未命名漫画")
            _sc_cover(image, (x, y), (SC_COL_W, SC_COVER_H), row.get("cover"), title, theme, mode)
            shade = Image.linear_gradient("L").resize((SC_COL_W, 96))
            bottom = Image.new("RGB", (SC_COL_W, 96), "#000000")
            image.paste(bottom, (x, y + SC_COVER_H - 96), shade.point(lambda v: v * 0.75))
            if source := str(row.get("source") or "").strip():
                _label(draw, (x + 16, y + SC_COVER_H - 18), source, 24, "#f3f0ea", anchor="lb")
            if badge := row.get("badge"):
                _sc_badge(draw, (x + 40, y + 40), badge, theme)
            ty = y + SC_COVER_H + 16
            for line in _wrap_k(title, SC_COL_W, 32, "bold", 2):
                _label(draw, (x, ty), line, 32, SC_TEXT, "bold")
                ty += 42
            if meta := (_wrap_k(row.get("meta"), SC_COL_W, 24, "regular", 1) or [""])[0]:
                _label(draw, (x, ty + 4), meta, 24, SC_MUTED)
                ty += 36
            if count := (
                _wrap_k(row.get("count_label"), SC_COL_W, 24, "regular", 1) or [""]
            )[0]:
                _label(draw, (x, ty + 4), count, 24, SC_MUTED)
                ty += 36
            tags = [str(t) for t in (row.get("tags") or []) if str(t).strip()]
            if tags:
                tx = x
                for tag in tags[:3]:
                    tag = (_wrap_k(tag, 120, 22, "regular", 1) or [""])[0]
                    if tx + _width(tag, _font(22)) + 24 > x + SC_COL_W:
                        break
                    tx = _sc_pill(draw, tx, ty + 8, tag, 22)
                ty += 50
            heights.append(ty - y)
        y += max(heights) + 40
    return y


def _sc_grid_height(rows) -> int:
    total = 0
    for start in range(0, len(rows), SC_COLS):
        chunk = rows[start : start + SC_COLS]
        best = 0
        for row in chunk:
            h = SC_COVER_H + 16 + 42 * len(_wrap_k(str(row.get("title") or "未命名漫画"), SC_COL_W, 32, "bold", 2))
            h += 36 if row.get("meta") else 0
            h += 36 if row.get("count_label") else 0
            h += 50 if row.get("tags") else 0
            best = max(best, h)
        total += best + 40
    return total


def _sc_meta(item) -> str:
    creator = item.get("author") or item.get("artist")
    values = [item.get("code"), creator]
    return " · ".join(str(v).strip() for v in values if v and str(v).strip())


def _showcase_search(subtitle, entries, *, background=PAPER, number_color=RED, cover_mode="original"):
    theme = _showcase(number_color)
    images = []
    total = len(entries)
    for offset in range(0, total, WORKS_PER_CARD):
        page = entries[offset : offset + WORKS_PER_CARD]
        rows = [
            {
                "title": item.get("title") or "未命名漫画",
                "cover": item.get("cover"),
                "source": item.get("source_label"),
                "badge": f"{offset + i + 1:02d}",
                "meta": _sc_meta(item),
                "count_label": item.get("count_label"),
                "tags": item.get("tags") or [],
            }
            for i, item in enumerate(page)
        ]
        height = 200 + _sc_grid_height(rows) + 130
        image, draw = _sc_canvas(height)
        pages = (total + WORKS_PER_CARD - 1) // WORKS_PER_CARD
        right = f"{total} 部作品" + (f" · {offset // WORKS_PER_CARD + 1}/{pages}" if pages > 1 else "")
        y = _sc_header(draw, theme, "搜索结果", subtitle or "漫画", right)
        y = _sc_grid(image, draw, y + 12, rows, theme, cover_mode)
        _sc_footer(draw, y + 10, "回复编号，查看章节或开始阅读", theme)
        images.append(_encode(image))
    return images


def _showcase_collection(section, heading, summary, entries, *, footer="", first_page=1, page_count=None,
                         background=PAPER, number_color=RED, cover_mode="original"):
    theme = _showcase(number_color)
    page_count = page_count or (len(entries) + WORKS_PER_CARD - 1) // WORKS_PER_CARD
    images = []
    for offset in range(0, len(entries), WORKS_PER_CARD):
        page = first_page + offset // WORKS_PER_CARD
        rows = []
        for row in entries[offset : offset + WORKS_PER_CARD]:
            index, mark = row.get("index"), row.get("mark")
            rows.append(
                {
                    "title": row.get("title") or "未命名漫画",
                    "cover": row.get("cover"),
                    "source": row.get("source_label"),
                    "badge": f"{index:02d}" if index is not None else (str(mark) if mark else None),
                    "meta": row.get("detail") or _sc_meta(row),
                    "count_label": None if row.get("detail") else row.get("count_label"),
                    "tags": row.get("tags") or [],
                }
            )
        height = 200 + (44 if summary else 0) + _sc_grid_height(rows) + (130 if footer else 40)
        image, draw = _sc_canvas(height)
        right = f"{page} / {page_count}" if page_count > 1 else ""
        y = _sc_header(draw, theme, section, heading, right)
        if summary:
            _label(draw, (SC_PAD, y - 6), (_wrap_k(summary, WIDTH - 2 * SC_PAD, 28, "regular", 1) or [""])[0], 28, SC_MUTED)
            y += 44
        y = _sc_grid(image, draw, y + 12, rows, theme, cover_mode)
        if footer:
            _sc_footer(draw, y + 10, footer, theme)
        images.append(_encode(image))
    return images


def _sc_hero(image, draw, theme, item, kicker, heading, right, cover_mode, y_top=0):
    """大封面页头：模糊封面做底，左侧封面，右侧书名与信息。返回页头底部 y。"""
    hero_h = 520
    _sc_backdrop(image, item.get("cover"), item.get("title") or "", theme, cover_mode, hero_h)
    _label(draw, (SC_PAD, 44), kicker, 30, theme.label, "bold")
    if right:
        _label(draw, (WIDTH - SC_PAD, 48), right, 28, SC_MUTED, anchor="rt")
    cw, ch = 240, 340
    _sc_cover(image, (SC_PAD, 112), (cw, ch), item.get("cover"), item.get("title") or "", theme, cover_mode)
    tx = SC_PAD + cw + 36
    avail = WIDTH - SC_PAD - tx
    ty = 120
    if heading:
        _label(draw, (tx, ty), (_wrap_k(heading, avail, 30, "bold", 1) or [""])[0], 30, theme.label, "bold")
        ty += 50
    for line in _wrap_k(item.get("title") or "未命名漫画", avail, 52, "bold", 2):
        _label(draw, (tx, ty), line, 52, SC_TEXT, "bold")
        ty += 64
    for line in _wrap_k(item.get("detail") or _meta_line(item), avail, 28, "regular", 1):
        _label(draw, (tx, ty + 6), line, 28, SC_MUTED)
        ty += 44
    chips = [str(t) for t in ([item.get("status")] if item.get("status") else []) + list(item.get("tags") or []) if str(t).strip()]
    px = tx
    for chip in chips[:5]:
        chip = (_wrap_k(chip, 160, 24, "regular", 1) or [""])[0]
        if px + _width(chip, _font(24)) + 24 > WIDTH - SC_PAD:
            break
        px = _sc_pill(draw, px, ty + 10, chip, 24, fill="#00000066", color=SC_TEXT)
    ty += 60
    for line in _wrap_synopsis(item.get("synopsis"), avail, 26, 2):
        _label(draw, (tx, ty + 6), line, 26, SC_MUTED)
        ty += 38
    return max(112 + ch, ty) + 36


def _meta_line(item) -> str:
    values = [item.get("source_label"), item.get("code"), item.get("author") or item.get("artist"), item.get("count_label")]
    return " · ".join(str(v).strip() for v in values if v and str(v).strip())


def _showcase_chapters(work, pages, page_count, *, background=PAPER, number_color=RED, cover_mode="original"):
    theme = _showcase(number_color)
    images = []
    remaining = page_count - pages[-1][0] if pages else 0
    row_h = 84
    for page, entries in pages:
        first = page == 1
        top = 560 if first else 200
        height = top + 56 + row_h * len(entries) + 140
        image, draw = _sc_canvas(height)
        right = f"第 {page} / {page_count} 页"
        if first:
            y = _sc_hero(image, draw, theme, work, "章节目录", "", right, cover_mode)
        else:
            y = _sc_header(draw, theme, "章节目录", work.get("title") or "未命名漫画", right) + 10
        _label(draw, (SC_PAD, y), "编号", 24, SC_MUTED)
        _label(draw, (SC_PAD + 110, y), "章节", 24, SC_MUTED)
        _label(draw, (WIDTH - SC_PAD, y), "章节 ID", 24, SC_MUTED, anchor="rt")
        y += 44
        for index, chapter in enumerate(entries):
            ry = y + index * row_h
            draw.rounded_rectangle((SC_PAD - 12, ry, WIDTH - SC_PAD + 12, ry + row_h - 10), radius=14, fill=SC_SURFACE)
            cy = ry + (row_h - 10) // 2
            _label(draw, (SC_PAD + 70, cy), f"{chapter['index']:02d}", 40, theme.label, "bold", "rm")
            cid = str(chapter.get("id") if chapter.get("id") is not None else "—")
            id_w = _width(cid, _font(28, "mono"))
            _label(draw, (WIDTH - SC_PAD, cy), cid, 28, SC_MUTED, "mono", "rm")
            right_x = WIDTH - SC_PAD - id_w - 24
            if version := chapter.get("version"):
                chip = (_wrap_k(version, 150, 24, "regular", 1) or [""])[0]
                cw = round(_width(chip, _font(24))) + 24
                draw.rounded_rectangle((right_x - cw, cy - 19, right_x, cy + 19), radius=19, outline=theme.accent, width=2)
                _label(draw, (right_x - cw // 2, cy + 1), chip, 24, theme.label, anchor="mm")
                right_x -= cw + 16
            title_x = SC_PAD + 110
            title_lines = _wrap_k(chapter["label"], right_x - title_x, 34, "bold", 2)
            title_y = cy - (len(title_lines) - 1) * 18
            for line in title_lines:
                _label(draw, (title_x, title_y), line, 34, SC_TEXT, "bold", "lm")
                title_y += 36
        foot = y + len(entries) * row_h + 20
        hint = "回复章节编号选择 · 回复目录下一页继续查看" if remaining else "回复编号选择章节 · 同话多版本可用 ID 区分"
        _sc_footer(draw, foot, hint, theme)
        images.append(_encode(image))
    return images


def _showcase_notice(heading, summary, item, chapters, *, background=PAPER, number_color=RED, cover_mode="original"):
    theme = _showcase(number_color)
    page_size = 12
    page_count = max(1, (len(chapters) + page_size - 1) // page_size)
    images = []
    for page in range(1, page_count + 1):
        start = (page - 1) * page_size
        labels = chapters[start : start + page_size]
        first = page == 1
        top = 560 if first else 200
        height = top + (80 + 74 * len(labels) if labels else 0) + 50
        image, draw = _sc_canvas(height)
        right = f"{page} / {page_count}" if page_count > 1 else ""
        if first:
            y = _sc_hero(image, draw, theme, item, "漫画订阅", heading, right, cover_mode)
        else:
            y = _sc_header(draw, theme, "漫画订阅", heading, right) + 10
        if labels:
            _label(draw, (SC_PAD, y), "更新章节", 30, SC_TEXT, "bold")
            if summary:
                _sc_pill(draw, SC_PAD + 150, y - 4, summary, 24, fill=theme.accent, color=theme.accent_text)
            y += 62
            for index, label in enumerate(labels, start + 1):
                draw.rounded_rectangle((SC_PAD - 12, y, WIDTH - SC_PAD + 12, y + 62), radius=14, fill=SC_SURFACE)
                _label(draw, (SC_PAD + 56, y + 32), f"{index:02d}", 32, theme.label, "bold", "rm")
                text = (_wrap_k(label, WIDTH - 2 * SC_PAD - 90, 30, "bold", 1) or ["—"])[0]
                _label(draw, (SC_PAD + 84, y + 32), text, 30, SC_TEXT, "bold", "lm")
                y += 74
        images.append(_encode(image))
    return images


# ---------------------------- 对外入口 ----------------------------

def _options(kwargs) -> tuple[str, str]:
    style = str(kwargs.pop("style", "classic") or "classic")
    mode = str(kwargs.pop("cover_mode", "original") or "original")
    return (style if style in CARD_STYLES else "classic"), (mode if mode in COVER_MODES else "original")


def _classic(renderer, args, kwargs, mode):
    colors = _palette(kwargs.get("background", PAPER), kwargs.get("number_color", RED))
    token_mode = _COVER_MODE.set(mode)
    token_tones = _COVER_TONES.set((colors.ink, colors.paper, colors.accent))
    try:
        return renderer(*args, **kwargs)
    finally:
        _COVER_MODE.reset(token_mode)
        _COVER_TONES.reset(token_tones)


def render_search_cards(*args, **kwargs) -> list[bytes]:
    """搜索结果卡片。额外参数 style、cover_mode 见模块说明。"""
    style, mode = _options(kwargs)
    if style == "showcase":
        return _showcase_search(*args, cover_mode=mode, **kwargs)
    return _classic(_classic_search_cards, args, kwargs, mode)


def render_chapter_cards(*args, **kwargs) -> list[bytes]:
    """章节目录卡片。额外参数 style、cover_mode 见模块说明。"""
    style, mode = _options(kwargs)
    if style == "showcase":
        return _showcase_chapters(*args, cover_mode=mode, **kwargs)
    return _classic(_classic_chapter_cards, args, kwargs, mode)


def render_collection_cards(*args, **kwargs) -> list[bytes]:
    """书架与订阅列表卡片。额外参数 style、cover_mode 见模块说明。"""
    style, mode = _options(kwargs)
    if style == "showcase":
        return _showcase_collection(*args, cover_mode=mode, **kwargs)
    return _classic(_classic_collection_cards, args, kwargs, mode)


def render_subscription_notice(*args, **kwargs) -> list[bytes]:
    """订阅确认与更新卡片。额外参数 style、cover_mode 见模块说明。"""
    style, mode = _options(kwargs)
    if style == "showcase":
        return _showcase_notice(*args, cover_mode=mode, **kwargs)
    return _classic(_classic_subscription_notice, args, kwargs, mode)
