import io
import os
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps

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


def _wrap(value, width, size, role="bold", limit=2) -> list[str]:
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
        if not suffix and " " in remaining[:end]:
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
    block = None
    if payload:
        try:
            with Image.open(io.BytesIO(payload)) as original:
                art = ImageOps.exif_transpose(original).convert("RGB")
                block = ImageOps.fit(art, size, method=Image.Resampling.LANCZOS)
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
    if block is None:
        colors = ("#2f4a5a", "#6e3b3b", "#3e5641", "#755a38")
        block = Image.new("RGB", size, colors[sum(map(ord, title)) % len(colors)])
        draw = ImageDraw.Draw(block)
        inset = max(6, width // 10)
        draw.rectangle(
            (inset, inset, width - inset - 1, height - inset - 1),
            outline="#c8bca8",
            width=2,
        )
        _label(
            draw,
            (width // 2, height // 2),
            (title.strip() or "·")[0],
            round(width * 0.43),
            PAPER,
            "book",
            "mm",
        )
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
        item.get("jm"),
        creator,
        item.get("count_label"),
    ]
    values = [str(value).strip() for value in values if value and str(value).strip()]
    if values:
        text = _wrap(" · ".join(values), RIGHT - x, size, "regular", 1)[0]
        _label(draw, (x, y), text, size, color)


def _encode(image: Image.Image) -> bytes:
    with io.BytesIO() as buffer:
        image.save(buffer, "JPEG", quality=88, optimize=True, subsampling=0)
        return buffer.getvalue()


def render_search_cards(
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


def render_chapter_cards(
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
    for page, entries in pages:
        first = page == 1
        top, row_height = (528 if first else 190), 103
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
                    fill=CHIP,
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


def render_collection_cards(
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


def render_subscription_notice(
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
