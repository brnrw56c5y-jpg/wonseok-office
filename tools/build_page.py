#!/usr/bin/env python3
"""index.html 빌드: 템플릿 + 3D 엔지니어링 랩 오피스 그림 + 핀 12개 좌표를 합쳐 단일 파일로 만든다.

- 배경: assets/office_bg_engineering.png (1402×1122, 3D 엔지니어링 관제실·랩 오피스)
- 핀  : tools/pin_positions.json — AI 비서실 자리 8개(mate) + 업무 구역 4개(room)
- 캐릭터 SVG·애니메이션·회의실 모이기·모션 토글은 넣지 않는다(정적 화면).

사용: python3 wonseok_office/tools/build_page.py
"""

import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))

TEMPLATE = os.path.join(HERE, "index.template.html")
PINS = os.path.join(HERE, "pin_positions.json")
OUT = os.path.join(ROOT, "index.html")

BG_REL = "assets/office_bg_engineering.png"
BG_W, BG_H = 1402, 1122

DEFAULT_DETAIL = """<div class="detail-head">
              <div class="detail-ico" aria-hidden="true">🥒</div>
              <div><h3>지휘실</h3><p>피클 · 팀장 · 총괄·실전 배포</p></div>
              <span class="badge badge--green">가동 중</span>
            </div>
            <p class="stamp">오피스 맵의 자리 핀이나 구역 핀을 누르면 파트별 현황이 열려요.</p>"""


def art_tag():
    return ('<img src="%s" width="%d" height="%d" '
            'alt="AI 비서실 9명이 일하는 3D 엔지니어링 랩 오피스">' % (BG_REL, BG_W, BG_H))


def build_pins(pins):
    """핀 12개 HTML — 위에서 아래 순서(같은 높이면 왼쪽부터)."""
    rows = sorted(pins.items(), key=lambda kv: (kv[1]["top"], kv[1]["left"]))
    out = []
    for key, p in rows:
        mate = p.get("kind") == "mate"
        parts = [
            '<button class="pin%s" type="button" data-part="%s" aria-pressed="false" '
            'style="left:%s%%;top:%s%%" aria-label="%s 현황 보기">'
            % (" pin--mate" if mate else "", key, p["left"], p["top"], p["label"])
        ]
        if mate:
            parts.append('<span class="mate-ava" aria-hidden="true">%s</span>' % p.get("ava", "•"))
        else:
            parts.append('<span class="dot" aria-hidden="true"></span>')
        parts.append('<span class="pin-name">%s</span>' % p["label"])
        if not mate:  # 모바일에서 긴 공간 이름만 줄임 — 자리 핀은 이름이 짧아 그대로
            parts.append('<span class="pin-name-short">%s</span>' % p.get("short", p["label"]))
        parts.append('<span class="sub">%s</span></button>' % p["tag"])
        out.append("".join(parts))
    return "\n              ".join(out)


def main():
    with open(TEMPLATE, encoding="utf-8") as f:
        html = f.read()
    with open(PINS, encoding="utf-8") as f:
        pins = json.load(f)

    html = html.replace("<!--OFFICE_ART-->", art_tag())
    html = html.replace("<!--PINS-->", build_pins(pins))
    html = html.replace("<!--DETAIL_DEFAULT-->", DEFAULT_DETAIL)
    html = html.replace("/*PINS*/{}", json.dumps(pins, ensure_ascii=False))

    with open(OUT, "w", encoding="utf-8") as f:
        f.write(html)
    print("wrote", OUT, len(html), "bytes ·", len(pins), "pins")


if __name__ == "__main__":
    main()
