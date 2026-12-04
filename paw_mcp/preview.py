# -*- coding: utf-8 -*-
""" A wireframe preview of a book tab, drawn from its JSON with Pillow.

The preview shows the layout before anything is pushed to PAW: real canvas size and
positions, fills and borders, text with its size and colour, button roles, images,
and placeholders for data widgets (grids, selectors, single cells, charts) with their
names. It is an approximation: PAW draws grid data, chart contents and its own fonts
from the server, so those show only as labelled boxes.
"""
import base64
import html
import io
import os
import re
from typing import Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from paw_mcp.paw_workbook import Workbook, _content_html, _mi, _px, _unit, kind_of

# Carbon theme classes used by PAW books (the rest fall back to grey)
THEME = {
    "color1": "#ffffff", "color2": "#e0e0e0", "color3": "#c6c6c6", "color4": "#8d8d8d",
    "color5": "#198038", "color6": "#f1c21b", "color7": "#da1e28", "color8": "#a6c8ff",
    "color9": "#0f62fe", "color10": "#002d9c", "color13": "#161616", "color14": "#393939",
    "grayShade1": "#f4f4f4",
}
FONT_FILES = {
    False: ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"],
    True: ["segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"],
}
FONT_DIRS = [os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
             "/usr/share/fonts/truetype/dejavu", "/Library/Fonts"]
_font_cache = {}


def _font(size: float, bold: bool = False):
    key = (round(size), bold)
    if key not in _font_cache:
        font = None
        for name in FONT_FILES[bold]:
            for d in FONT_DIRS:
                path = os.path.join(d, name)
                if os.path.exists(path):
                    font = ImageFont.truetype(path, max(6, round(size)))
                    break
            if font:
                break
        _font_cache[key] = font or ImageFont.load_default()
    return _font_cache[key]


def _color(token) -> Optional[str]:
    """A PAW colour token ('color9', 'customColorD0E2FF', '#f4f4f4', 'rgb(...)') as #rrggbb."""
    if not token or not isinstance(token, str) or token == "transparent":
        return None
    token = token.strip()
    token = re.sub(r"^(fill|border)-", "", token)
    if token.startswith("#") and len(token) in (4, 7):
        return token if len(token) == 7 else "#" + "".join(c * 2 for c in token[1:])
    m = re.match(r"customColor([0-9A-Fa-f]{6})$", token)
    if m:
        return "#" + m.group(1)
    m = re.match(r"rgb\(\s*(\d+),\s*(\d+),\s*(\d+)", token)
    if m:
        return "#%02x%02x%02x" % tuple(int(v) for v in m.groups())
    return THEME.get(token)


def _box(style: dict, parent: Tuple[float, float, float, float]):
    """Widget box in page px: % is a share of the parent box (canvas or group)."""
    px, py, pw, ph = parent

    def axis(key, origin, dim):
        v = style.get(key)
        if v is None:
            return 0.0
        return (_px(v) / 100.0 * dim if _unit(v) == "%" else _px(v)) + origin

    x, y = axis("left", px, pw), axis("top", py, ph)
    w = axis("width", 0, pw)
    h = axis("height", 0, ph)
    return x, y, w, h


def _text_runs(markup: str):
    """(text, font size, colour, bold) per line of a text or button widget."""
    out = []
    for p in re.findall(r"<p[^>]*>(.*?)</p>", markup, re.S) or [markup]:
        size = re.findall(r"font-size:\s*([\d.]+)px", p)
        color = re.findall(r"color:\s*(#[0-9a-fA-F]{3,6}|rgb\([^)]*\))", p)
        blocks = re.split(r'<span style="display: block;', p)
        if len(blocks) > 1:  # launcher tile: title and description blocks
            for b in blocks[1:]:
                s = re.findall(r"font-size:\s*([\d.]+)px", b)
                c = re.findall(r"color:\s*(#[0-9a-fA-F]{3,6}|rgb\([^)]*\))", b)
                t = html.unescape(re.sub(r"<[^>]+>", "", '<span style="display: block;' + b))
                t = t.replace("\ufeff", "").replace("\xa0", " ").strip()
                if t:
                    out.append((t, float(s[0]) if s else 14, _color(c[0]) if c else None, False))
            continue
        for line in re.split(r"<br\s*/?>", p):
            t = html.unescape(re.sub(r"<[^>]+>", "", line)).replace("\ufeff", "").replace("\xa0", " ").strip()
            # bold only when the line's text sits inside a bold element
            parts = re.findall(r"<(?:b|strong)\b[^>]*>(.*?)</(?:b|strong)>|"
                               r"<span[^>]*font-weight:\s*(?:700|bold)[^>]*>(.*?)</span>", line, re.S)
            bold_text = re.sub(r"<[^>]+>", "", "".join(a + b for a, b in parts)).strip()
            bold = bool(t) and len(bold_text) >= 0.8 * len(t)
            if t:
                out.append((t, float(size[-1]) if size else 14, _color(color[-1]) if color else None, bold))
    return out


def _wrap(draw, text, font, width):
    words, lines, cur = text.split(), [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        if draw.textlength(trial, font=font) <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def _draw_text(draw, runs, box, s, align="left", pad=10, default_color="#161616", valign="top"):
    x, y, w, h = box
    lines = []
    for text, size, color, bold in runs:
        font = _font(size * s, bold)
        for line in _wrap(draw, text, font, max(1, (w - 2 * pad) * s)):
            lines.append((line, font, color or default_color, size * s * 1.35))
    total = sum(lh for *_, lh in lines)
    cy = (y * s + (h * s - total) / 2) if valign == "middle" else y * s + pad * s * 0.6
    for line, font, color, lh in lines:
        if cy + lh > (y + h) * s + lh * 0.3:
            break
        tw = draw.textlength(line, font=font)
        cx = x * s + pad * s if align == "left" else (
            x * s + (w * s - tw) / 2 if align == "center" else (x + w) * s - pad * s - tw)
        draw.text((cx, cy), line, fill=color, font=font)
        cy += lh


def _name(mi) -> str:
    n = mi.get("name")
    n = n.get("translationTable", {}).get("Default") if isinstance(n, dict) else n
    return (n or "").replace("\ufeff", "").strip()


def _image(mi) -> Optional[Image.Image]:
    link = mi.get("imageLink") or ""
    m = re.match(r"data:image/[a-z+]+;base64,(.*)$", link, re.S)
    if not m:
        return None
    try:
        return Image.open(io.BytesIO(base64.b64decode(m.group(1)))).convert("RGBA")
    except Exception:
        return None


def _rect(draw, box, s, fill=None, outline=None, width=1, dash=False):
    x, y, w, h = box
    xy = [x * s, y * s, (x + w) * s, (y + h) * s]
    if dash and outline:
        if fill:
            draw.rectangle(xy, fill=fill)
        step = 8
        for i in range(int(xy[0]), int(xy[2]), step * 2):
            draw.line([(i, xy[1]), (min(i + step, xy[2]), xy[1])], fill=outline, width=width)
            draw.line([(i, xy[3]), (min(i + step, xy[2]), xy[3])], fill=outline, width=width)
        for j in range(int(xy[1]), int(xy[3]), step * 2):
            draw.line([(xy[0], j), (xy[0], min(j + step, xy[3]))], fill=outline, width=width)
            draw.line([(xy[2], j), (xy[2], min(j + step, xy[3]))], fill=outline, width=width)
    else:
        draw.rectangle(xy, fill=fill, outline=outline, width=width)


def _draw_shape(img, draw, w, mi, box, s):
    svg = _content_html(mi)
    x, y, bw, bh = box
    if bw <= 40 and bh <= 40 and "<path" in svg:  # an icon: drawn as a ring in its ink colour
        ink = _color((re.findall(r'fill="(#[0-9a-fA-F]{3,6})"', svg) or ["#0f62fe"])[0])
        draw.ellipse([x * s + bw * s * 0.15, y * s + bh * s * 0.15,
                      (x + bw) * s - bw * s * 0.15, (y + bh) * s - bh * s * 0.15], outline=ink,
                     width=max(1, round(1.5 * s)))
        return
    stroke = re.findall(r'stroke="(#[0-9a-fA-F]{3,6})"', svg)
    fills = [f for f in re.findall(r'fill="(#[0-9a-fA-F]{3,6})"', svg)]
    fill = _color(fills[0]) if fills else _color(mi.get("fillColor"))
    if mi.get("subType") == "shapesLine" or (stroke and bh <= 32 and not fills):
        cy = (y + bh / 2) * s
        draw.line([(x * s, cy), ((x + bw) * s, cy)], fill=_color(stroke[0]) if stroke else "#e0e0e0",
                  width=max(1, round(2 * s)))
        return
    border = _color(stroke[0]) if stroke else _color(mi.get("borderColor"))
    if fill or border:
        _rect(draw, box, s, fill=fill, outline=border)
    if len(fills) > 1:  # e.g. a launcher tile: Gray 10 field plus a Blue 60 icon at 16, 16
        icon = _color(fills[1])
        draw.ellipse([(x + 16) * s, (y + 16) * s, (x + 36) * s, (y + 36) * s], outline=icon,
                     width=max(1, round(1.5 * s)))
        draw.text(((x + bw - 32) * s, (y + bh - 34) * s), "→", fill=icon, font=_font(16 * s))


def _draw_button(draw, mi, box, s):
    fill = _color(mi.get("fillColor"))
    border = _color(mi.get("borderColor"))
    markup = _content_html(mi)
    runs = _text_runs(markup)
    if fill or border:
        _rect(draw, box, s, fill=fill, outline=border, width=max(1, round(s)))
    align = "center" if "text-align: center" in markup else (
        "right" if "text-align: right" in markup else "left")
    tile = 'display: block;' in markup
    default = "#ffffff" if fill == "#0f62fe" else "#0f62fe"
    if tile:
        x, y, w, h = box
        _draw_text(draw, runs, (x, y + 52, w, h - 52), s, pad=16, default_color="#161616")
    else:
        _draw_text(draw, runs, box, s, align=align, pad=16, default_color=default, valign="middle")


def _draw_live(draw, w, mi, box, s):
    kind = kind_of(w)
    x, y, bw, bh = box
    name = _name(mi)
    small = _font(12 * s)
    if kind == "live:pacubeviewer":
        _rect(draw, box, s, fill=_color(mi.get("fillColor")) or "#ffffff", outline="#8d8d8d")
        header = min(40, bh)
        _rect(draw, (x, y, bw, header), s, fill="#e0e0e0")
        rh = 40
        yy = y + header + rh
        while yy < y + bh - 4:
            draw.line([(x * s, yy * s), ((x + bw) * s, yy * s)], fill="#e0e0e0", width=1)
            yy += rh
        draw.line([((x + min(146, bw / 3)) * s, (y + header) * s), ((x + min(146, bw / 3)) * s, (y + bh) * s)],
                  fill="#c6c6c6", width=1)
        label = "Grid" + (f" · {name}" if name else "")
        draw.text(((x + 10) * s, (y + 12) * s), label, fill="#393939", font=_font(13 * s, True))
    elif kind == "live:paselector":
        _rect(draw, box, s, fill="#ffffff", outline="#8d8d8d")
        draw.text(((x + 10) * s, (y + bh / 2 - 8) * s), name or "Selector", fill="#525252",
                  font=_font(13 * s))
        ax, ay = (x + bw - 22) * s, (y + bh / 2 - 2) * s
        draw.polygon([(ax, ay), (ax + 10 * s, ay), (ax + 5 * s, ay + 5 * s)], fill="#161616")
    elif kind == "live:pasinglecell":
        _rect(draw, box, s, outline="#a6c8ff", dash=True)
        if bh >= 24:  # small cells (deltas, statuses) stay unlabelled so labels never overlap
            label = name or "Single cell"
            while label and draw.textlength(label, font=small) > (bw - 12) * s:
                label = label[:-2]
            draw.text(((x + 6) * s, (y + 4) * s), label, fill="#0f62fe", font=small)
    else:
        vis = (mi.get("visId") or kind).replace("com.ibm.vis.", "")
        _rect(draw, box, s, fill="#f4f4f4", outline="#c6c6c6")
        draw.text(((x + 10) * s, (y + 10) * s), f"Chart: {vis}" + (f" · {name}" if name else ""),
                  fill="#393939", font=_font(13 * s, True))


def render_tab(wb: Workbook, tab=0, scale: float = 0.6) -> Image.Image:
    """Draw one tab of a book at 'scale' (1 = the canvas in px)."""
    cw, ch = wb.page_size()
    s = scale
    img = Image.new("RGB", (max(1, round(cw * s)), max(1, round(ch * s))), "#ffffff")
    draw = ImageDraw.Draw(img)
    t = wb._tab(tab)

    def walk(items, parent):
        for w in items:
            if w.get("type") == "templateIndicator":
                continue
            box = _box(w.get("style") or {}, parent)
            if w.get("type") == "group":
                walk(w.get("items", []), box)
                continue
            mi = _mi(w)
            kind = kind_of(w)
            opacity = (w.get("style") or {}).get("opacity")
            try:
                if kind == "image":
                    pic = _image(mi)
                    if pic is not None and box[2] > 0 and box[3] > 0:
                        pic = pic.resize((max(1, round(box[2] * s)), max(1, round(box[3] * s))))
                        if opacity not in (None, 1, "1"):
                            alpha = pic.getchannel("A").point(lambda a: int(a * float(opacity)))
                            pic.putalpha(alpha)
                        img.paste(pic, (round(box[0] * s), round(box[1] * s)), pic)
                    else:
                        _rect(draw, box, s, fill="#f4f4f4", outline="#c6c6c6")
                elif kind == "shape":
                    _draw_shape(img, draw, w, mi, box, s)
                elif kind == "actionButton":
                    _draw_button(draw, mi, box, s)
                elif kind == "text":
                    fill = _color(mi.get("fillColor"))
                    if fill:
                        _rect(draw, box, s, fill=fill)
                    markup = _content_html(mi)
                    align = "center" if "text-align: center" in markup else (
                        "right" if "text-align: right" in markup else "left")
                    _draw_text(draw, _text_runs(markup), box, s, align=align)
                elif kind.startswith("live"):
                    _draw_live(draw, w, mi, box, s)
                else:
                    _rect(draw, box, s, outline="#c6c6c6", dash=True)
            except Exception:  # a widget the preview can't read must not stop the page
                _rect(draw, box, s, outline="#da1e28", dash=True)

    walk(wb._page(t).get("items", []), (0.0, 0.0, cw, ch))
    return img


def render_png(wb: Workbook, tab=0, scale: float = 0.6) -> bytes:
    buf = io.BytesIO()
    render_tab(wb, tab, scale).save(buf, format="PNG", optimize=True)
    return buf.getvalue()
