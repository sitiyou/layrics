"""Optical wavefront karaoke Hook template for desktop lyrics (kara-templater v2.0).

Preserves native ASS typography, layout, shadows, and configured resting colors
before and after singing, compiling directly on kara-templater's single-path
Rust engine into a self-contained overlay libplacebo Hook.
"""

from __future__ import annotations

import colorsys
import re
from dataclasses import dataclass, replace
from typing import Literal

from kara_templater import (
    AssEvent,
    AssStyle,
    Color,
    Document,
    LyricSegment,
    LyricSource,
    LyricUnit,
    Rect,
    Scanline,
    Scene,
    Track,
    Vec2,
    WipeHighlight,
    em,
)

from layrics.LDDC.common.models import FSLyricsData, FSLyricsWord

WHITE = Color(255, 255, 255)
BLACK = Color(0, 0, 0)
SWEEP_SLANT_DEG = 14.0
ITALIC_SLANT_DEG = 20.0
_TAG_RE = re.compile(r"\{[^}]*\}")


@dataclass(frozen=True)
class _WavePalette:
    before_fill: Color
    after_fill: Color
    outline_color: Color
    shadow_color: Color
    crest_fill: Color
    crest_strength: float


def _parse_ass_color(raw: str | None, fallback: Color) -> Color:
    if not raw:
        return fallback
    text = raw.strip().removesuffix("&")
    if text.startswith(("&H", "&h")):
        text = text[2:]
    elif text.startswith("H"):
        text = text[1:]
    try:
        packed = int(text, 16)
    except ValueError:
        return fallback
    red = packed & 0xFF
    green = (packed >> 8) & 0xFF
    blue = (packed >> 16) & 0xFF
    alpha_byte = (packed >> 24) & 0xFF if len(text) > 6 else 0
    return Color(red, green, blue, max(0, min(255, 255 - alpha_byte)))


def _extract_raw_style_colors(ass: str) -> dict[str, dict[str, str]]:
    """Read ASS color fields from [V4+ Styles] since v2.0 AssStyle omits colors."""
    styles: dict[str, dict[str, str]] = {}
    in_styles = False
    columns: list[str] = []
    for raw_line in ass.splitlines():
        line = raw_line.strip()
        if line.startswith("[") and line.endswith("]"):
            in_styles = line.lower() in {"[v4+ styles]", "[v4 styles]"}
            continue
        if not in_styles:
            continue
        if line.startswith("Format:"):
            columns = [c.strip().lower() for c in line[7:].split(",")]
        elif line.startswith("Style:") and columns:
            parts = [p.strip() for p in line[6:].split(",")]
            mapping = dict(zip(columns, parts, strict=False))
            name = mapping.get("name")
            if name:
                styles[name] = mapping
    return styles


def _relative_luminance(color: Color) -> float:
    def linear(channel: int) -> float:
        value = channel / 255.0
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    return (
        0.2126 * linear(color.r)
        + 0.7152 * linear(color.g)
        + 0.0722 * linear(color.b)
    )


def _hsv_color(hue: float, sat: float, val: float) -> Color:
    r, g, b = colorsys.hsv_to_rgb(
        hue % 1.0,
        max(0.0, min(1.0, sat)),
        max(0.0, min(1.0, val)),
    )
    return Color(round(r * 255), round(g * 255), round(b * 255))


def _derive_wave_palette(raw_fields: dict[str, str]) -> _WavePalette:
    after_fill = _parse_ass_color(raw_fields.get("primarycolour"), WHITE)
    before_fill = _parse_ass_color(raw_fields.get("secondarycolour"), WHITE)
    outline_color = _parse_ass_color(raw_fields.get("outlinecolour"), BLACK)
    shadow_color = _parse_ass_color(raw_fields.get("backcolour"), Color(0, 0, 0, 128))

    ha, sa, va = colorsys.rgb_to_hsv(
        after_fill.r / 255.0, after_fill.g / 255.0, after_fill.b / 255.0
    )
    hb, sb, _ = colorsys.rgb_to_hsv(
        before_fill.r / 255.0, before_fill.g / 255.0, before_fill.b / 255.0
    )
    lum_after = _relative_luminance(after_fill)
    chromatic = sa >= 0.14 or sb >= 0.14
    anchor_hue = ha if sa >= 0.14 else (hb if sb >= 0.14 else 0.11)
    anchor_sat = sa if sa >= 0.14 else (sb * 0.55 if sb >= 0.14 else 0.08)

    if lum_after < 0.18:
        crest_fill = _hsv_color(
            anchor_hue + 0.045, min(0.45, anchor_sat * 0.85), min(0.72, va + 0.42)
        )
        crest_strength = 0.46
    elif lum_after > 0.84 and sa < 0.14:
        crest_fill = _hsv_color(anchor_hue + 0.04, 0.10, 1.0)
        crest_strength = 0.36
    else:
        crest_fill = _hsv_color(
            anchor_hue + 0.05,
            anchor_sat * 0.32 if chromatic else 0.06,
            min(1.0, max(va, 0.92) + 0.08),
        )
        crest_strength = 0.56 if lum_after < 0.72 else 0.44

    return _WavePalette(
        before_fill=before_fill,
        after_fill=after_fill,
        outline_color=outline_color,
        shadow_color=shadow_color,
        crest_fill=crest_fill,
        crest_strength=crest_strength,
    )


def project_words(
    words: list[FSLyricsWord],
    *,
    line_id: str,
    start: float,
    end: float,
    style: str,
) -> LyricSource | None:
    """Convert timed layrics words (including pipe-separated ruby) into a v2.0 LyricSource."""
    parts: list[str] = []
    units: list[LyricUnit] = []
    offset = 0
    for word in words:
        body, sep, ruby = word.text.replace("｜", "|").partition("|")
        if sep:
            reading = ruby.rstrip(" \t")
            body += ruby[len(reading) :]
            ruby = reading
        mode: Literal["join", "break", "spill"] = "join"
        if ruby.startswith(("<", "＜")):
            mode, ruby = "spill", ruby[1:]
        elif ruby.startswith(("!", "！")):
            mode, ruby = "break", ruby[1:]
        continuation = bool(units) and body.strip() in ("#", "＃")
        if continuation:
            u_start, u_end = units[-1].start, units[-1].end
        else:
            u_start, u_end = offset, offset + len(body)
            if body:
                parts.append(body)
            offset = u_end
        segment = LyricSegment(
            start=word.start / 1000.0,
            end=max(word.start, word.end) / 1000.0,
            reading=ruby or None,
            mode=mode,
        )
        if continuation:
            previous = units[-1]
            units[-1] = replace(previous, segments=(*previous.segments, segment))
        else:
            units.append(LyricUnit(start=u_start, end=u_end, segments=(segment,)))

    text = "".join(parts)
    if not text.strip() or end <= start:
        return None
    return LyricSource(
        id=line_id,
        start=start,
        end=end,
        text=text,
        units=tuple(units),
        style=style,
    )


def _plain_source(event: AssEvent) -> LyricSource | None:
    text = _TAG_RE.sub("", event.text).replace(r"\N", " ").replace(r"\n", " ")
    if not text.strip() or event.end <= event.start:
        return None
    return LyricSource(
        id=f"secondary-{event.index}",
        start=event.start,
        end=event.end,
        text=text,
        units=(
            LyricUnit(
                start=0,
                end=len(text),
                segments=(LyricSegment(start=event.start, end=event.end),),
            ),
        ),
        style=event.style,
    )


def _style_region(
    width: int, height: int, style: AssStyle
) -> tuple[Rect, Literal["top", "center", "bottom"]]:
    band_w = max(64.0, float(width - style.margin_l - style.margin_r))
    row = (style.alignment - 1) // 3
    if row == 2:
        return (
            Rect(
                x=float(style.margin_l),
                y=float(style.margin_v),
                width=band_w,
                height=max(64.0, float(height - style.margin_v)),
            ),
            "top",
        )
    if row == 1:
        return (
            Rect(x=float(style.margin_l), y=0.0, width=band_w, height=float(height)),
            "center",
        )
    return (
        Rect(
            x=float(style.margin_l),
            y=0.0,
            width=band_w,
            height=max(64.0, float(height - style.margin_v)),
        ),
        "bottom",
    )


def build_scene(ass: str, rows: FSLyricsData) -> Scene:
    """Build a seekable overlay Hook Scene preserving ASS styles and wavefront sweep."""
    doc = Document.parse(ass)
    scene = Scene(
        width=doc.width,
        height=doc.height,
        overlay=True,
        reconcile_tracks=False,
    )
    styles = {s.name: s for s in doc.styles}
    if not any(name.startswith("Primary") for name in styles):
        return scene
    raw_colors = _extract_raw_style_colors(ass)

    primary_by_style: dict[str, list[LyricSource]] = {}
    secondary_sources: list[LyricSource] = []

    row_index = 0
    for event in doc.events:
        if event.kind != "dialogue":
            continue
        if event.style == "Secondary":
            src = _plain_source(event)
            if src is not None:
                secondary_sources.append(src)
            continue
        if row_index >= len(rows):
            continue
        words = rows[row_index].words
        row_index += 1
        src = project_words(
            words,
            line_id=f"desktop-{event.index}",
            start=event.start,
            end=event.end,
            style=event.style,
        )
        if src is not None:
            primary_by_style.setdefault(event.style, []).append(src)

    # Double-line mode (PrimaryLeft + PrimaryRight): combine into one 2-row alternating Track
    if "PrimaryLeft" in primary_by_style or "PrimaryRight" in primary_by_style:
        left_style = styles.get("PrimaryLeft") or styles["PrimaryRight"]
        right_style = styles.get("PrimaryRight") or left_style
        palette = _derive_wave_palette(raw_colors.get(left_style.name, {}))
        combined = sorted(
            [
                *primary_by_style.get("PrimaryLeft", []),
                *primary_by_style.get("PrimaryRight", []),
            ],
            key=lambda s: (s.start, s.id),
        )
        if combined:
            x_left = float(min(left_style.margin_l, right_style.margin_l))
            x_right = float(min(left_style.margin_r, right_style.margin_r))
            bottom_v = float(min(left_style.margin_v, right_style.margin_v))
            region = Rect(
                x=x_left,
                y=0.0,
                width=max(64.0, float(doc.width) - x_left - x_right),
                height=max(64.0, float(doc.height) - bottom_v),
            )
            scene.add(
                Track(
                    source=combined,
                    font=left_style.fontname,
                    size=left_style.fontsize,
                    ruby_size=left_style.fontsize * 0.5,
                    bold=left_style.bold,
                    italic=left_style.italic,
                    border=left_style.outline,
                    shadow=Vec2(left_style.shadow, left_style.shadow),
                    shadow_color=palette.shadow_color,
                    color=palette.before_fill,
                    outline_color=palette.outline_color,
                    rows=2,
                    anchor="bottom",
                    region=region,
                    preview=0.0,
                    highlight=WipeHighlight(
                        color=palette.after_fill,
                        outline_color=palette.outline_color,
                        feather=em(0.14),
                        angle=ITALIC_SLANT_DEG if left_style.italic else SWEEP_SLANT_DEG,
                        pulse="utopia",
                        scanline=Scanline(
                            color=palette.crest_fill,
                            width=em(0.24),
                            softness=em(0.14),
                            strength=palette.crest_strength,
                        ),
                    ),
                )
            )
    else:
        for style_name, sources in primary_by_style.items():
            style = styles.get(style_name)
            if style is None or not sources:
                continue
            palette = _derive_wave_palette(raw_colors.get(style_name, {}))
            region, anchor = _style_region(doc.width, doc.height, style)
            scene.add(
                Track(
                    source=sources,
                    font=style.fontname,
                    size=style.fontsize,
                    ruby_size=style.fontsize * 0.5,
                    bold=style.bold,
                    italic=style.italic,
                    border=style.outline,
                    shadow=Vec2(style.shadow, style.shadow),
                    shadow_color=palette.shadow_color,
                    color=palette.before_fill,
                    outline_color=palette.outline_color,
                    rows=1,
                    anchor=anchor,
                    region=region,
                    preview=0.0,
                    highlight=WipeHighlight(
                        color=palette.after_fill,
                        outline_color=palette.outline_color,
                        feather=em(0.14),
                        angle=ITALIC_SLANT_DEG if style.italic else SWEEP_SLANT_DEG,
                        pulse="utopia",
                        scanline=Scanline(
                            color=palette.crest_fill,
                            width=em(0.24),
                            softness=em(0.14),
                            strength=palette.crest_strength,
                        ),
                    ),
                )
            )

    if secondary_sources and "Secondary" in styles:
        sec = styles["Secondary"]
        sec_raw = raw_colors.get("Secondary", {})
        sec_fill = _parse_ass_color(sec_raw.get("primarycolour"), WHITE)
        sec_outline = _parse_ass_color(sec_raw.get("outlinecolour"), BLACK)
        sec_shadow = _parse_ass_color(sec_raw.get("backcolour"), Color(0, 0, 0, 128))
        region, anchor = _style_region(doc.width, doc.height, sec)
        scene.add(
            Track(
                source=secondary_sources,
                font=sec.fontname,
                size=sec.fontsize,
                bold=sec.bold,
                italic=sec.italic,
                border=sec.outline,
                shadow=Vec2(sec.shadow, sec.shadow),
                shadow_color=sec_shadow,
                color=sec_fill,
                outline_color=sec_outline,
                rows=1,
                anchor=anchor,
                region=region,
                preview=0.0,
                highlight=None,
            )
        )

    return scene
