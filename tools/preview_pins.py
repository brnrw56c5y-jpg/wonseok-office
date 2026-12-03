#!/usr/bin/env python3
"""오피스 배경(office_bg_engineering.png) 위에 핀 12개를 실제 크기로 합성해 겹침을 눈으로 확인한다.

실제 페이지의 .map 은 1402x1122(가로 80.0%) 비율이고, 핀 글자 크기는 화면 폭에
따라 달라진다(모바일 10px / 데스크톱 13px). 그래서 SVG 가 아니라 배경 PNG 위에
실제 비율로 그린 뒤, 라벨 박스가 서로 겹치는지 계산한다.

- kind "mate"  : AI 비서실 8명 자리 핀 (흰 배경 + 얼굴 원 + 이름)
- kind "room"  : 업무 공간 핀 (진한 배경 + 초록 점 + 이름)

사용: python3 wonseok_office/tools/preview_pins.py
"""

import json
import os
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
BG = os.path.join(ROOT, "assets", "office_bg_engineering.png")
PINS = os.path.join(HERE, "pin_positions.json")
FONT_DIR = os.path.join(ROOT, "..", "fonts")
FONT_B = os.path.join(FONT_DIR, "NanumGothic-Bold.ttf")
FONT_R = os.path.join(FONT_DIR, "NanumGothic-Regular.ttf")
EMOJI = "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"
OUT_DIR = os.path.join(ROOT, "..", "tmp", "svgtest")

ASPECT = 1122 / 1402  # .map::after padding-top:80.0%


def load_pins():
    return json.load(open(PINS, encoding="utf-8"))


def boxes_for(pins, map_w, fs, show_sub, scale=2):
    """CSS 픽셀 기준으로 핀 박스 크기를 계산한다."""
    font = ImageFont.truetype(FONT_B, int(fs * scale))
    small = ImageFont.truetype(FONT_R, int(fs * 0.86 * scale))
    out = []
    for key, p in pins.items():
        mate = p.get("kind") == "mate"
        label = p["label"] if (mate or show_sub) else p.get("short", p["label"])
        sub = p["tag"]
        if mate:
            pad_x, ava, gap = 3.5, 7.5, 4
            w = pad_x * 2 + ava + gap + font.getlength(label) / scale
            if show_sub:
                w += 4 + small.getlength(sub) / scale
            h = 22
        else:
            pad_x, dot, gap = 9.5, 6.5, 5
            w = pad_x * 2 + dot + gap + font.getlength(label) / scale
            if show_sub:
                w += 4 + small.getlength(sub) / scale
            h = 24
        out.append({
            "key": key,
            "label": label,
            "mate": mate,
            "cx": p["left"] / 100 * map_w,
            "cy": p["top"] / 100 * map_w * ASPECT,
            "w": w,
            "h": h,
        })
    return out


def draw_emoji(dr, cx, cy, ch, size):
    try:
        f = ImageFont.truetype(EMOJI, size)
        dr.text((cx, cy), ch, font=f, embedded_color=True, anchor="mm")
        return True
    except Exception:  # noqa
        return False


def render(map_w, out_path, fs, show_sub, scale=2):
    img = Image.open(BG).convert("RGBA")
    img = img.resize((int(map_w * scale), int(map_w * ASPECT * scale)), Image.LANCZOS)
    dr = ImageDraw.Draw(img, "RGBA")
    font = ImageFont.truetype(FONT_B, int(fs * scale))
    small = ImageFont.truetype(FONT_R, int(fs * 0.86 * scale))
    pins = load_pins()

    boxes = boxes_for(pins, map_w, fs, show_sub, scale)
    hits = []
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            ox = min(a["cx"] + a["w"] / 2, b["cx"] + b["w"] / 2) - max(a["cx"] - a["w"] / 2, b["cx"] - b["w"] / 2)
            oy = min(a["cy"] + a["h"] / 2, b["cy"] + b["h"] / 2) - max(a["cy"] - a["h"] / 2, b["cy"] - b["h"] / 2)
            if ox > 0.5 and oy > 0.5:
                hits.append((a["label"], b["label"], ox, oy))
    for b in boxes:
        x, y = b["cx"] * scale, b["cy"] * scale
        w, h = b["w"] * scale, b["h"] * scale
        left, top = x - w / 2, y - h / 2
        p = pins[b["key"]]
        if b["mate"]:
            dr.rounded_rectangle([left, top, left + w, top + h], radius=h / 2,
                                 fill=(255, 255, 255, 244), outline=(34, 197, 94, 190), width=scale)
            ava_cx = left + (3.5 + 7.5) * scale
            dr.ellipse([ava_cx - 7.5 * scale, y - 7.5 * scale, ava_cx + 7.5 * scale, y + 7.5 * scale],
                       fill=(234, 248, 239, 255))
            if not draw_emoji(dr, ava_cx, y, p.get("ava", ""), int(11.5 * scale)):
                dr.text((ava_cx, y), "•", font=font, fill=(27, 36, 48), anchor="mm")
            text_x = left + (3.5 + 7.5 + 4) * scale
            dr.text((text_x, y), b["label"], font=font, fill=(27, 36, 48), anchor="lm")
            if show_sub:
                dr.text((text_x + font.getlength(b["label"]) + 4 * scale, y), p["tag"],
                        font=small, fill=(127, 139, 132), anchor="lm")
        else:
            dr.rounded_rectangle([left, top, left + w, top + h], radius=h / 2, fill=(24, 32, 42, 232))
            dr.ellipse([left + 9.5 * scale, y - 3.25 * scale, left + 9.5 * scale + 6.5 * scale, y + 3.25 * scale],
                       fill=(34, 197, 94))
            text_x = left + (9.5 + 6.5 + 5) * scale
            dr.text((text_x, y), b["label"], font=font, fill=(255, 255, 255), anchor="lm")
            if show_sub:
                dr.text((text_x + font.getlength(b["label"]) + 4 * scale, y), p["tag"],
                        font=small, fill=(185, 198, 192), anchor="lm")
        dr.rectangle([left, top, left + w, top + h], outline=(239, 68, 68, 90), width=1)

    os.makedirs(OUT_DIR, exist_ok=True)
    img.convert("RGB").save(out_path)
    print("saved", out_path, img.size)
    return hits


if __name__ == "__main__":
    print("── 모바일 390px (지도 344px, 글자 10px) ──")
    hits = render(344, os.path.join(OUT_DIR, "pins_mobile.png"), fs=10, show_sub=False)
    for h in hits:
        print("  겹침: %s ↔ %s (%.1f x %.1f)" % h)
    print("── 데스크톱 940px (지도 557px, 글자 13px) ──")
    hits = render(557, os.path.join(OUT_DIR, "pins_desktop.png"), fs=13, show_sub=True)
    for h in hits:
        print("  겹침: %s ↔ %s (%.1f x %.1f)" % h)
