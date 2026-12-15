"""Fit exact text in a measured pixel box. Shared by figure.py; requires Pillow."""
import math
import re
import unicodedata as ud
from functools import lru_cache

from PIL import Image, ImageColor, ImageDraw, ImageFont

CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff01-\uff60\U00020000-\U000323af]")
OPEN = "（《〈【〔「『“‘([{"
CLOSE = "，。、：；！）》】〕〉」』”’％℃°±×！？,.!?%:;)]}"
JOIN = "−-–/·×±=<>≤≥≈^_+∓"


def breakpoints(text, parts):
    """Break after a space or beside a Han character. Preserve raw slices."""
    if parts is not None:
        if (not isinstance(parts, list) or not parts
                or not all(isinstance(p, str) and p.strip() for p in parts)
                or "".join(parts) != text):
            raise ValueError(f"parts must concatenate exactly to {text!r}")
        ends = [0]
        for part in parts:
            ends.append(ends[-1] + len(part))
        return ends
    ends = [0]
    for i in range(1, len(text)):
        if text[i] != " " and (text[i-1] == " " or CJK.match(text[i-1]) or CJK.match(text[i])):
            a = text[:i].rstrip(" ")
            b = text[i:]
            if not a or a[-1] in OPEN + JOIN or b[0] in CLOSE + JOIN:
                continue
            if ud.category(b[0]).startswith("M") or a[-1] in "\u00a0\u202f" or b[0] in "\u00a0\u202f":
                continue
            if a[-1].isnumeric() and not CJK.match(a[-1]):
                continue  # number + unit, including superscript digits
            ends.append(i)
    return ends + [len(text)]


def wrap(font, text, parts, width):
    # Minimize number of lines first, then squared slack (balanced lengths).
    ends = breakpoints(text, parts)
    best = {0: (0, 0, [])}
    for j, end in enumerate(ends[1:], 1):
        for start in reversed(ends[:j]):
            raw = text[start:end]
            line = raw.strip(" ")
            x0, y0, x1, y1 = font.getbbox(line, anchor="ls")
            w = x1 - x0
            if w > width:
                break
            if start not in best:
                continue
            n, cost, prev = best[start]
            key = (n+1, cost+(width-w)**2)
            if end not in best or key < best[end][:2]:
                best[end] = (*key, prev+[(line, raw, x0, y0, w, y1-y0)])
    return best[len(text)][2] if len(text) in best else []


@lru_cache(maxsize=64)
def face(path, size, index):
    return ImageFont.truetype(path, size=size, index=index)


@lru_cache(maxsize=32)
def cmap(path, index):
    try:
        from fontTools.ttLib import TTFont
    except ImportError:
        return None
    with TTFont(path, fontNumber=index, lazy=True) as tt:
        return set(tt.getBestCmap() or {})


@lru_cache(maxsize=512)
def coverage(path, index, text):
    points = cmap(path, index)
    chars = set(text) - {" "}
    if points is not None:
        missing = {c for c in chars if ord(c) not in points}
        method = "cmap"
    else:
        probe = face(path, 36, index)
        blank = bytes(probe.getmask("\U0010ffff"))
        missing = {c for c in chars if bytes(probe.getmask(c)) == blank}
        method = "heuristic only; inspect glyphs"
    if missing:
        raise ValueError(f"{path} missing or suspect glyphs: " +
                         ", ".join(f"{c} U+{ord(c):04X}" for c in sorted(missing)))
    return method


def fit(label, plan, base, folder):
    x0, y0, x1, y1 = label["box"]
    angle = label.get("rotate", 0)
    if angle not in (0, 90, -90):
        raise ValueError("rotate must be 0, 90 or -90")
    width, height = x1-x0, y1-y0
    if angle:
        width, height = height, width
    align = label.get("align", "center")
    if align not in ("left", "center", "right"):
        raise ValueError("align must be left, center or right")
    # Line baselines use one spacing per face. Extents include superscripts and descenders.
    lines = []
    bottom = 0
    for lang, text in label["_rows"]:
        if any(ud.category(c) == "Cc" for c in text):
            raise ValueError("control character in text; use explicit lines for hard breaks")
        style = dict(plan["fonts"].get(lang, {}))
        style.update(label.get("fonts", {}).get(lang, {}))
        # Do not let FreeType silently search by basename and choose another face.
        path = str((folder / style["file"]).resolve(strict=True))
        index = style.get("index", 0)
        size = round(base * style.get("scale", 1))
        if size < 1:
            raise ValueError("invalid font scale")
        font = face(path, size, index)
        method = coverage(path, index, text)
        hard = label.get("lines", {}).get(lang)
        parts = label.get("parts", {}).get(lang)
        if hard is not None:
            breakpoints(text, hard)  # exact concatenation
            if parts is not None:
                raise ValueError("choose either lines or parts for one language")
            rows = []
            for fragment in hard:
                row = wrap(font, fragment, [fragment], width)
                if not row:
                    return
                rows.extend(row)
        else:
            rows = wrap(font, text, parts, width)
        if not rows:
            return
        if lines:
            row_gap = math.ceil(base * label.get("row_gap", plan.get("row_gap", 0.25)))
            if row_gap < 0:
                raise ValueError("negative row_gap")
            bottom += row_gap
        gap = math.ceil(size * label.get("gap", plan.get("gap", 0.14)))
        if gap < 0:
            raise ValueError("negative gap")
        pitch = max(round(1.13*size), max(r[3]+r[5] for r in rows)-min(r[3] for r in rows)+gap)
        baseline = bottom - rows[0][3]
        color = ImageColor.getrgb(label.get("color", style.get("color", plan.get("color", "#171717"))))
        if len(color) != 3:
            raise ValueError("use opaque text colors")
        for visible, raw, left, top, w, h in rows:
            x = {"left": 0, "center": (width-w)//2, "right": width-w}[align]
            bottom = baseline + top + h
            if bottom > height or h <= 0:
                return
            lines.append((font, x-left, baseline, color, dict(
                lang=lang, source=raw, visible=visible, font=font.getname(), index=index,
                px=size, coverage=method)))
            baseline += pitch
    if len(lines) > label.get("max_lines", len(lines)):
        return
    layer = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(layer)
    for font, x, y, color, info in lines:
        draw.text((x, y+(height-bottom)//2), info["visible"], font=font, fill=color, anchor="ls")
    if angle:
        layer = layer.rotate(angle, expand=True)
    ink = layer.getbbox()
    if ink is None:
        raise ValueError("empty text layer")
    return layer, dict(base_px=base, rotate=angle, lines=[r[-1] for r in lines],
                       ink=[x0+ink[0], y0+ink[1], x0+ink[2], y0+ink[3]])


def typeset(plan, folder):
    """Return all layers before changing any pixels. A group shares one base size."""
    groups = {}
    for label in plan["labels"]:
        groups.setdefault(label.get("group", "default"), []).append(label)
    output = {}
    for group, labels in groups.items():
        limits = [label.get("px", plan.get("px")) for label in labels]
        for pair in limits:
            if (not isinstance(pair, list) or len(pair) != 2 or
                    any(type(v) is not int for v in pair) or not 1 <= pair[0] <= pair[1]):
                raise ValueError("px must be [minimum, preferred] in positive integers")
        for base in range(min(v[1] for v in limits), max(v[0] for v in limits)-1, -1):
            trial = {}
            for label in labels:
                try:
                    result = fit(label, plan, base, folder)
                except (KeyError, OSError, ValueError, TypeError) as e:
                    raise ValueError(f"{label['id']}: {e}") from e
                if not result:
                    break
                trial[label["id"]] = result
            else:
                output.update(trial)
                break
        else:
            raise ValueError(f"no common size fits group {group!r}: {[x['id'] for x in labels]}; "
                             "review wrap points, available area and size limits")
    return output
