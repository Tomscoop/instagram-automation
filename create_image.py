"""
카드뉴스 이미지 생성기

텍스트 렌더링 규칙(최신)
1) 카드는 최대 5장: 표지(제목+소제목) 1 + 핵심 불릿 3장 + 팔로우 CTA 1장
2) 불릿 1개 = 카드 1장. 넘치면 폰트 크기 유지·텍스트만 잘라 표시
3) 텍스트: 좌우 120px 안에서 가로·세로 정중앙 (Pillow anchor=mm로 시각 중앙 맞춤)
4) 마지막 카드: "@beforetrend 팔로우!" 80px 정중앙
5) Unsplash: 한글 키워드에 따라 고정 영어 검색어 매핑(Gemini 번역 없음)
6) caption.txt: 해시태그만 저장
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from io import BytesIO
from typing import Dict, List, Optional, Tuple

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps


# -----------------------------
# 기본 스펙
# -----------------------------

CARD_W, CARD_H = 1080, 1080
CARD_SIZE: Tuple[int, int] = (CARD_W, CARD_H)
BG_BASE = "#0D1B2A"

# 좌우 여백 120px 고정(요청). 세로는 이미지 전체 높이 안에서 중앙 정렬합니다.
PADDING_X = 120
TEXT_LEFT = PADDING_X
TEXT_RIGHT = CARD_W - PADDING_X
TEXT_TOP = 0
TEXT_BOTTOM = CARD_H
MAX_TEXT_W = TEXT_RIGHT - TEXT_LEFT
MAX_TEXT_H = TEXT_BOTTOM - TEXT_TOP

BULLET = "● "
FOLLOW_CTA_TEXT = "@beforetrend 팔로우!"

TITLE_COLOR = "#FFFFFF"  # 표지 제목: 순수 흰색
SUBTITLE_COLOR = "#FFFFFF"  # 표지 소제목: 순수 흰색
BODY_COLOR = "#FFFFFF"  # 불릿(카드 2~4): 순수 흰색
BOTTOM_COLOR = "#6EC6FF"

# Windows: 맑은 고딕 볼드. Linux: Nanum(apt 또는 저장소 내 TTF). 없으면 load_font에서 기본 폰트로 fallback.
WIN_KOREAN_BOLD_FONT = r"C:/Windows/Fonts/malgunbd.ttf"

TITLE_FONT_SIZE = 90  # 60 * 1.5 (표지 제목)
BODY_FONT_SIZE = 60  # 40 * 1.5 (불릿)
SMALL_FONT_SIZE = 45  # 30 * 1.5 (표지 소제목)
FOLLOW_FONT_SIZE = 80

LINE_GAP = 18
PARAGRAPH_GAP = 28  # 제목 블록과 소제목 블록 사이

CAPTION_PATH = "caption.txt"

# 표지 1 + 핵심 3 + 팔로우 1 = 최대 5장
MAX_CARDS = 5

# 이미지 가로 정중앙(px). 텍스트는 항상 이 x와 anchor="mm"로 정렬합니다.
CENTER_X = CARD_W // 2

# 한글 키워드(부분 일치) → Unsplash 검색용 고정 영어 구문 (위에서부터 우선 매칭)
# (get_trends 등에서 나오는 변형 키워드는 같은 카테고리로 묶음)
UNSPLASH_QUERY_RULES: List[Tuple[Tuple[str, ...], str]] = [
    (("화재", "폭발"), "fire disaster emergency"),
    (("사망", "사고"), "accident emergency rescue"),
    (("지진", "홍수", "태풍", "재난"), "natural disaster flood"),
    (
        ("범죄", "폭행", "살인", "납치", "사기", "성범죄"),
        "crime police investigation",
    ),
    (("전쟁", "테러", "충돌"), "war conflict military"),
    (
        ("경제위기", "주가폭락", "주가급락", "파산", "부도", "도산"),
        "stock market crash economy",
    ),
    (("이혼", "열애", "폭로", "논란"), "celebrity entertainment"),
    (("바이러스", "신종", "감염병", "발암", "식중독"), "virus pandemic medical"),
]

# 어떤 규칙에도 안 걸릴 때
DEFAULT_UNSPLASH_QUERY = "news journalism editorial"



# -----------------------------
# 콘솔 한글 깨짐 방지
# -----------------------------

def reconfigure_stdout_utf8() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass


def korean_keyword_to_unsplash_query(keyword: str) -> str:
    """
    선정된 한글 키워드에 포함된 단어로 카테고리를 판별하고,
    Unsplash 검색용 고정 영어 구문을 반환합니다. (Gemini 미사용)
    """
    k = (keyword or "").strip()
    if not k:
        return DEFAULT_UNSPLASH_QUERY
    for triggers, query in UNSPLASH_QUERY_RULES:
        if any(t in k for t in triggers):
            return query
    return DEFAULT_UNSPLASH_QUERY


def load_env_file(env_path: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not os.path.exists(env_path):
        return values
    with open(env_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    return values


# -----------------------------
# generate_content.py 실행/파싱
# -----------------------------

def run_generate_content_and_parse(get_script_path: str) -> Dict[str, object]:
    proc = subprocess.run(
        [sys.executable, get_script_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        cwd=os.path.dirname(get_script_path) or None,
    )
    output = (proc.stdout or "") + "\n" + (proc.stderr or "")

    if proc.returncode != 0:
        raise RuntimeError(
            f"generate_content.py 실행 실패(exit={proc.returncode}). 출력:\n{output}"
        )

    keyword = _extract_after_colon(output, r"^키워드:\s*(.+?)\s*$", re.MULTILINE)
    title = _extract_after_colon(output, r"^제목:\s*(.+?)\s*$", re.MULTILINE)
    subtitle = _extract_after_colon(output, r"^소제목:\s*(.+?)\s*$", re.MULTILINE)
    tags_line = _extract_after_colon(output, r"^해시태그:\s*(.+?)\s*$", re.MULTILINE)
    hashtags = [t.strip() for t in tags_line.split(" ") if t.strip()]

    # generate_content.py: 핵심내용 3줄만 사용 (배경/요약 블록 없음)
    core_block = _extract_block(output, "핵심내용:", "해시태그:")
    contents = _extract_numbered_items(core_block, expected_max=3)

    if not keyword or not title or not subtitle:
        raise RuntimeError("콘솔 출력 파싱 실패: 키워드/제목/소제목을 찾지 못했습니다.")
    if len(contents) != 3:
        raise RuntimeError(f"콘솔 출력 파싱 실패: 핵심내용은 3줄이어야 합니다. got={len(contents)}")
    if not hashtags:
        raise RuntimeError("콘솔 출력 파싱 실패: 해시태그를 찾지 못했습니다.")

    return {
        "keyword": keyword.strip(),
        "title": title.strip(),
        "subtitle": subtitle.strip(),
        "contents": contents[:3],
        "hashtags": hashtags[:5],
    }


def _extract_after_colon(text: str, pattern: str, flags: int = 0) -> str:
    m = re.search(pattern, text, flags=flags)
    if not m:
        return ""
    return (m.group(1) or "").strip()


def _extract_block(text: str, start_marker: str, end_marker: str) -> str:
    pattern = rf"{re.escape(start_marker)}\n(.*?){re.escape(end_marker)}"
    m = re.search(pattern, text, flags=re.DOTALL)
    return (m.group(1) or "") if m else ""


def _extract_numbered_items(block: str, expected_max: int) -> List[str]:
    items: List[Tuple[int, str]] = []
    for m in re.finditer(r"^\s*([1-9])\.\s*(.+?)\s*$", block, flags=re.MULTILINE):
        idx = int(m.group(1))
        if idx > expected_max:
            continue
        items.append((idx, m.group(2).strip()))
    items_sorted = sorted(items, key=lambda x: x[0])
    return [v for _, v in items_sorted][:expected_max]


# -----------------------------
# 폰트 / 측정
# -----------------------------


def resolve_korean_font_path(base_dir: str) -> Optional[str]:
    """
    한글 표시용 볼드 폰트 경로를 찾습니다.
    - Windows: C:/Windows/Fonts/malgunbd.ttf
    - Linux (GitHub Actions 등): apt fonts-nanum 설치 시 시스템 경로,
      또는 프로젝트 루트의 NanumGothicBold.ttf / fonts/NanumGothicBold.ttf
    없으면 None → load_font에서 Pillow 기본 폰트로 fallback.
    """
    if sys.platform == "win32":
        candidates = [WIN_KOREAN_BOLD_FONT]
    else:
        # Ubuntu: sudo apt-get install -y fonts-nanum 후 사용되는 경로
        candidates = [
            "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
            "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
            os.path.join(base_dir, "NanumGothicBold.ttf"),
            os.path.join(base_dir, "fonts", "NanumGothicBold.ttf"),
        ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return None


def load_font(size: int, path: str | None = None, base_dir: str | None = None) -> ImageFont.FreeTypeFont:
    """
    TrueType 로드. path가 있으면 우선 시도 후, resolve_korean_font_path 결과를 시도.
    모두 실패 시 Pillow 기본 비트맵 폰트(한글 미지원 가능).
    """
    bd = base_dir or os.path.dirname(os.path.abspath(__file__)) or "."
    try_paths: List[str] = []
    if path:
        try_paths.append(path)
    resolved = resolve_korean_font_path(bd)
    if resolved and resolved not in try_paths:
        try_paths.append(resolved)
    for p in try_paths:
        if not p or not os.path.isfile(p):
            continue
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    return ImageFont.load_default()


def text_height(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> int:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[3] - bbox[1]


def text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> int:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0]


# =============================================================================
# 텍스트 렌더링 (전면 신규)
# =============================================================================


def _split_oversized_token(
    draw: ImageDraw.ImageDraw,
    token: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
) -> List[str]:
    """한 토큰이 max_width보다 길면 글자 단위로 잘라 여러 줄 조각으로 만듭니다."""
    if not token:
        return []
    if text_width(draw, token, font) <= max_width:
        return [token]
    parts: List[str] = []
    buf = ""
    for ch in token:
        cand = buf + ch
        if text_width(draw, cand, font) <= max_width:
            buf = cand
        else:
            if buf:
                parts.append(buf)
            buf = ch
    if buf:
        parts.append(buf)
    return parts


def wrap_plain_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
) -> List[str]:
    """불릿 없는 본문: 단어 단위 줄바꿈. 넘치는 단어는 잘라서 배치."""
    src = (text or "").strip()
    if not src:
        return []

    tokens = re.findall(r"\S+", src)
    lines: List[str] = []
    cur = ""

    def flush_cur() -> None:
        nonlocal cur
        if cur.strip():
            lines.append(cur.strip())
        cur = ""

    for tok in tokens:
        pieces = _split_oversized_token(draw, tok, font, max_width)
        for piece in pieces:
            if not cur:
                if text_width(draw, piece, font) <= max_width:
                    cur = piece
                else:
                    lines.append(piece)
                continue
            cand = cur + " " + piece
            if text_width(draw, cand, font) <= max_width:
                cur = cand
            else:
                flush_cur()
                if text_width(draw, piece, font) <= max_width:
                    cur = piece
                else:
                    lines.append(piece)

    flush_cur()
    return lines


def wrap_bullet_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
) -> List[str]:
    """
    첫 줄만 '● ' 접두어를 붙이고, 이어지는 줄은 max_width 전체를 사용합니다.
    """
    src = (text or "").strip()
    prefix = BULLET
    prefix_w = text_width(draw, prefix, font)
    first_w = max(1, max_width - prefix_w)

    if not src:
        return [prefix.rstrip()]

    tokens = re.findall(r"\S+", src)
    lines: List[str] = []
    first_line = True
    cur = ""

    def line_limit() -> int:
        return first_w if first_line else max_width

    def prefix_for_line() -> str:
        return prefix if first_line else ""

    def flush_cur() -> None:
        nonlocal cur, first_line
        if not cur.strip():
            return
        p = prefix_for_line()
        lines.append(p + cur.strip())
        cur = ""
        first_line = False

    for tok in tokens:
        pieces = _split_oversized_token(draw, tok, font, line_limit())
        for piece in pieces:
            if not cur:
                w = text_width(draw, prefix_for_line() + piece, font)
                if w <= max_width:
                    cur = piece
                else:
                    lines.append(prefix_for_line() + piece)
                    if first_line:
                        first_line = False
                continue

            cand = cur + " " + piece
            w = text_width(draw, prefix_for_line() + cand, font)
            if w <= max_width:
                cur = cand
            else:
                flush_cur()
                w2 = text_width(draw, prefix_for_line() + piece, font)
                if w2 <= max_width:
                    cur = piece
                else:
                    lines.append(prefix_for_line() + piece)
                    if first_line:
                        first_line = False

    flush_cur()
    return [ln for ln in lines if ln.strip() != ""]


def lines_total_height(
    draw: ImageDraw.ImageDraw,
    lines: List[str],
    font: ImageFont.FreeTypeFont,
    line_gap: int,
) -> int:
    if not lines:
        return 0
    h = 0
    for i, ln in enumerate(lines):
        h += text_height(draw, ln, font)
        if i < len(lines) - 1:
            h += line_gap
    return h


def truncate_prefix_to_fit_height_plain(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_height: int,
    line_gap: int,
) -> List[str]:
    """
    폰트 크기 고정. text의 접두어만 남겨 wrap 했을 때 세로 높이가 max_height 이하가 되도록 잘라냅니다.
    """
    text = (text or "").strip()
    if not text:
        return []

    lo, hi = 1, len(text)
    best: List[str] = []
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = text[:mid].rstrip()
        if not cand:
            hi = mid - 1
            continue
        lines = wrap_plain_lines(draw, cand, font, max_width)
        th = lines_total_height(draw, lines, font, line_gap)
        if th <= max_height:
            best = lines
            lo = mid + 1
        else:
            hi = mid - 1

    if best:
        return best

    # 극단적으로 한 글자도 높이 초과 시(거의 없음): 한 글자라도 반환
    one = text[0]
    return [one]


def truncate_prefix_to_fit_height_bullet(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_height: int,
    line_gap: int,
) -> List[str]:
    """불릿 1개 분량을 한 카드 안에만 표시(넘치면 잘라냄)."""
    text = (text or "").strip()
    if not text:
        return [BULLET.rstrip()]

    lo, hi = 1, len(text)
    best: List[str] = []
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = text[:mid].rstrip()
        if not cand:
            hi = mid - 1
            continue
        lines = wrap_bullet_lines(draw, cand, font, max_width)
        th = lines_total_height(draw, lines, font, line_gap)
        if th <= max_height:
            best = lines
            lo = mid + 1
        else:
            hi = mid - 1

    if best:
        return best
    return wrap_bullet_lines(draw, text[0], font, max_width)


def build_title_subtitle_specs(
    draw: ImageDraw.ImageDraw,
    title: str,
    subtitle: str,
    title_font: ImageFont.FreeTypeFont,
    subtitle_font: ImageFont.FreeTypeFont,
    max_width: int,
    max_height: int,
    line_gap: int,
    paragraph_gap: int,
) -> Tuple[List[Tuple[str, ImageFont.FreeTypeFont, str]], List[int]]:
    """
    제목 블록 + 간격 + 소제목 블록을 한 카드에 배치.
    전체 높이가 max_height를 넘지 않게, 소제목 예산을 먼저 확보한 뒤 제목을 맞춥니다.
    """
    title = (title or "").strip()
    subtitle = (subtitle or "").strip()

    sub_budget = max(int(max_height * 0.35), subtitle_font.size + line_gap)
    title_budget = max(1, max_height - sub_budget - paragraph_gap)

    title_lines = truncate_prefix_to_fit_height_plain(
        draw, title, title_font, max_width, title_budget, line_gap
    )
    h_title = lines_total_height(draw, title_lines, title_font, line_gap)

    remaining = max_height - h_title - paragraph_gap
    remaining = max(1, remaining)
    subtitle_lines = truncate_prefix_to_fit_height_plain(
        draw, subtitle, subtitle_font, max_width, remaining, line_gap
    )

    specs: List[Tuple[str, ImageFont.FreeTypeFont, str]] = []
    between_gaps: List[int] = []

    for i, ln in enumerate(title_lines):
        specs.append((ln, title_font, TITLE_COLOR))
        if i < len(title_lines) - 1:
            between_gaps.append(line_gap)

    if subtitle_lines:
        if title_lines:
            between_gaps.append(paragraph_gap)
        for i, ln in enumerate(subtitle_lines):
            specs.append((ln, subtitle_font, SUBTITLE_COLOR))
            if i < len(subtitle_lines) - 1:
                between_gaps.append(line_gap)

    return specs, between_gaps


# 불릿 카드 텍스트 그림자 설정
SHADOW_OFFSET = (2, 2)
SHADOW_COLOR = (0, 0, 0, 180)  # RGBA, 반투명 검정


def draw_centered_line_specs(
    img: Image.Image,
    specs: List[Tuple[str, ImageFont.FreeTypeFont, str]],
    between_gaps: List[int],
    shadow_offset: Tuple[int, int] | None = None,
) -> None:
    """
    이미지 세로 방향 정중앙에 텍스트 블록을 두고,
    각 줄은 가로 좌표 CARD_W//2 + anchor="mm"로 정확히 가운데 정렬합니다.
    shadow_offset이 있으면 그림자를 먼저 그립니다 (배경사진 위 가독성).
    """
    if not specs:
        return
    if len(between_gaps) != len(specs) - 1:
        raise ValueError("between_gaps 길이는 len(specs)-1 이어야 합니다.")

    # 그림자용 RGBA 변환 (alpha 지원 시)
    use_shadow = shadow_offset is not None and shadow_offset != (0, 0)
    if use_shadow and img.mode == "RGB":
        img_rgba = img.convert("RGBA")
        draw = ImageDraw.Draw(img_rgba)
    else:
        img_rgba = None
        draw = ImageDraw.Draw(img)

    heights = [text_height(draw, t, f) for t, f, _ in specs]
    total_h = sum(heights) + sum(between_gaps)

    y_row_top = max(0, (CARD_H - total_h) // 2)
    cx = CENTER_X

    for i, (t, font, fill) in enumerate(specs):
        h = heights[i]
        cy = y_row_top + h // 2
        if use_shadow and img_rgba is not None:
            _draw_text_centered_mm_with_shadow(
                draw, cx, cy, t, font, fill, shadow_offset, SHADOW_COLOR
            )
        else:
            _draw_text_centered_mm(draw, cx, cy, t, font, fill)
        y_row_top += h
        if i < len(between_gaps):
            y_row_top += between_gaps[i]

    if img_rgba is not None:
        img.paste(img_rgba.convert("RGB"))


def _draw_text_centered_mm_with_shadow(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: str,
    offset: Tuple[int, int],
    shadow_rgba: Tuple[int, int, int, int],
) -> None:
    """그림자 먼저, 그 위에 본문 텍스트 (RGBA 모드)."""
    dx, dy = offset
    shadow_fill = shadow_rgba if len(shadow_rgba) == 4 else (0, 0, 0, 180)
    try:
        draw.text((cx + dx, cy + dy), text, font=font, fill=shadow_fill, anchor="mm")
    except TypeError:
        draw.text((cx + dx, cy + dy), text, font=font, fill=(0, 0, 0), anchor="mm")
    _draw_text_centered_mm(draw, cx, cy, text, font, fill)


def _draw_text_centered_mm(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: str,
) -> None:
    """
    텍스트를 카드 정중앙에 배치. (cx, cy)가 텍스트 박스의 정확한 중심.
    anchor="mm": 가로·세로 모두 중앙 정렬 (중간에 맞춤).
    - Pillow 8+: anchor="mm" 사용
    - 구버전: textbbox 중심을 수동으로 (cx, cy)에 맞춤
    """
    try:
        draw.text((cx, cy), text, font=font, fill=fill, anchor="mm")
    except TypeError:
        bb = draw.textbbox((0, 0), text, font=font)
        ox = (bb[0] + bb[2]) / 2.0
        oy = (bb[1] + bb[3]) / 2.0
        draw.text((int(round(cx - ox)), int(round(cy - oy))), text, font=font, fill=fill)


def draw_follow_card_centered(img: Image.Image, font: ImageFont.FreeTypeFont) -> None:
    """마지막 카드: 80px 문구 단일 블록 이미지 정중앙."""
    draw = ImageDraw.Draw(img)
    _draw_text_centered_mm(
        draw, CARD_W // 2, CARD_H // 2, FOLLOW_CTA_TEXT, font, BOTTOM_COLOR
    )


# -----------------------------
# 배경 / Unsplash
# -----------------------------

def hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
    h = (hex_color or "").lstrip("#")
    if len(h) != 6:
        return (13, 27, 42)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def apply_dark_overlay(base_img: Image.Image, overlay_alpha: float = 0.6) -> Image.Image:
    r, g, b = hex_to_rgb(BG_BASE)
    alpha = int(255 * overlay_alpha)
    overlay = Image.new("RGBA", CARD_SIZE, (r, g, b, alpha))
    out = Image.alpha_composite(base_img.convert("RGBA"), overlay)
    return out.convert("RGB")


def fetch_unsplash_photo_background(keyword: str, access_key: str, page: int) -> Optional[Image.Image]:
    if not access_key.strip():
        return None
    url = "https://api.unsplash.com/search/photos"
    params = {"query": keyword, "per_page": 1, "page": page}
    headers = {"Authorization": f"Client-ID {access_key}"}
    try:
        r = requests.get(url, params=params, headers=headers, timeout=30)
        r.raise_for_status()
        data = r.json()
        results = data.get("results", []) or []
        if not results:
            return None
        urls = results[0].get("urls", {}) or {}
        photo_url = urls.get("regular") or urls.get("small")
        if not photo_url:
            return None
        img_r = requests.get(photo_url, timeout=30)
        img_r.raise_for_status()
        img = Image.open(BytesIO(img_r.content)).convert("RGB")
        img = ImageOps.fit(img, CARD_SIZE, method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
        return img
    except Exception as e:
        print(f"Unsplash 배경 실패: {type(e).__name__}: {e}")
        return None


# -----------------------------
# 카드 타입 / 렌더
# -----------------------------


def render_one_card(
    img: Image.Image,
    kind: str,
    payload: object,
    fonts: Dict[str, ImageFont.FreeTypeFont],
    measure_draw: ImageDraw.ImageDraw,
) -> None:
    if kind == "title_sub":
        title, subtitle = payload  # type: ignore[misc]
        specs, between_gaps = build_title_subtitle_specs(
            measure_draw,
            str(title),
            str(subtitle),
            fonts["title"],
            fonts["subtitle"],
            MAX_TEXT_W,
            MAX_TEXT_H,
            LINE_GAP,
            PARAGRAPH_GAP,
        )
        draw_centered_line_specs(img, specs, between_gaps, shadow_offset=SHADOW_OFFSET)
    elif kind == "bullet":
        lines = truncate_prefix_to_fit_height_bullet(
            measure_draw,
            str(payload),
            fonts["body"],
            MAX_TEXT_W,
            MAX_TEXT_H,
            LINE_GAP,
        )
        entries = [(ln, fonts["body"], BODY_COLOR) for ln in lines]
        gaps = [LINE_GAP] * (len(entries) - 1) if len(entries) > 1 else []
        draw_centered_line_specs(img, entries, gaps, shadow_offset=SHADOW_OFFSET)
    elif kind == "follow":
        draw_follow_card_centered(img, fonts["follow"])
    else:
        raise ValueError(f"알 수 없는 카드 종류: {kind}")


def main() -> None:
    reconfigure_stdout_utf8()

    base_dir = os.path.dirname(__file__) or "."
    env = load_env_file(os.path.join(base_dir, ".env"))
    unsplash_key = env.get("UNSPLASH_ACCESS_KEY", "").strip()

    get_script_path = os.path.join(base_dir, "generate_content.py")
    if not os.path.exists(get_script_path):
        raise FileNotFoundError(f"`generate_content.py`를 찾지 못했습니다: {get_script_path}")

    data = run_generate_content_and_parse(get_script_path)

    keyword = str(data["keyword"])
    unsplash_query = korean_keyword_to_unsplash_query(keyword)
    title = str(data["title"])
    subtitle = str(data["subtitle"])
    contents: List[str] = list(data["contents"])
    hashtags: List[str] = list(data["hashtags"])

    with open(os.path.join(base_dir, CAPTION_PATH), "w", encoding="utf-8") as f:
        f.write(" ".join(hashtags).strip() + "\n")

    # base_dir 기준으로 Windows/Linux 폰트 해석, 없으면 기본 폰트
    fonts = {
        "title": load_font(TITLE_FONT_SIZE, base_dir=base_dir),
        "subtitle": load_font(SMALL_FONT_SIZE, base_dir=base_dir),
        "body": load_font(BODY_FONT_SIZE, base_dir=base_dir),
        "follow": load_font(FOLLOW_FONT_SIZE, base_dir=base_dir),
    }

    dummy = Image.new("RGB", CARD_SIZE, BG_BASE)
    measure_draw = ImageDraw.Draw(dummy)

    # 카드 순서: 표지 1 + 핵심 불릿 3 + 팔로우 1 = 총 5장(고정 상한)
    cards: List[Tuple[str, object]] = [("title_sub", (title, subtitle))]
    for c in contents[:3]:
        cards.append(("bullet", c))
    cards.append(("follow", FOLLOW_CTA_TEXT))

    if len(cards) > MAX_CARDS:
        cards = cards[:MAX_CARDS]

    for page_idx, (kind, payload) in enumerate(cards, start=1):
        bg = fetch_unsplash_photo_background(
            keyword=unsplash_query,
            access_key=unsplash_key,
            page=page_idx,
        )
        if bg is not None:
            base = apply_dark_overlay(bg, overlay_alpha=0.6)
        else:
            base = Image.new("RGB", CARD_SIZE, BG_BASE)

        render_one_card(base, kind, payload, fonts, measure_draw)
        out_path = os.path.join(base_dir, f"card_{page_idx}.png")
        base.save(out_path)

    print("카드 이미지 생성 완료:")
    for page_idx in range(1, len(cards) + 1):
        print(f"- card_{page_idx}.png")
    print(f"- {CAPTION_PATH}")


if __name__ == "__main__":
    main()
