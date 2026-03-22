"""
네이버 뉴스 검색 API로 최근 3일(KST) 뉴스를 모은 뒤,
'자극적 이슈' 카테고리 키워드에 해당하는 기사만 사용해 가중 점수 Top 1 키워드를 고릅니다.

흐름
1) 네이버 뉴스 검색 API로 최근 3일치 기사 수집(최신순)
2) 제목에 아래 카테고리 키워드가 포함된 기사만 사용 (해당 없으면 제외)
3) 가중치를 곱해 누적한 뒤 Top 1 키워드 선택
4) 선택 키워드 + 실제 뉴스 헤드라인 3개를 출력 → generate_content.py / Gemini가 근거로 사용

※ 홍보성 기사(예: 삼성'화재' 보험상품명 속 '화재')는 가능한 한 걸러냅니다.
"""

from __future__ import annotations

import html
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Dict, List, Optional, Tuple

import requests


NAVER_NEWS_SEARCH_API_URL = "https://openapi.naver.com/v1/search/news.json"
DEFAULT_QUERY = "뉴스"
KST = timezone(timedelta(hours=9))

# ---------------------------------------------------------------------------
# 카테고리별 가중치 (요청사항)
# ---------------------------------------------------------------------------
WEIGHT_TIER1 = 3  # 1순위
WEIGHT_TIER2 = 2  # 2순위
WEIGHT_TIER3 = 1  # 3순위

# 1순위: 사건·범죄·재난 (긴 구문을 먼저 검사하도록 아래에서 길이순 정렬해 사용)
TIER1_PHRASES: Tuple[str, ...] = (
    "성범죄",
    "사망",
    "사고",
    "화재",
    "폭발",
    "붕괴",
    "살인",
    "폭행",
    "납치",
    "사기",
    "지진",
    "홍수",
    "태풍",
    "재난",
)

# 보험사/법인명에 붙는 '화재' 등 — 실제 화재 뉴스가 아닌 홍보 기사 오탐 완화
# (이 문자열들을 제거한 뒤에만 '화재' 매칭을 허용)
FIRE_NOISE_PHRASES: Tuple[str, ...] = (
    "삼성화재",
    "DB손해보험",
    "현대해상",
    "한화손해보험",
    "메리츠화재",
    "KB손해보험",
    "NH농협손해보험",
    "롯데손해보험",
)

# 2순위: 경제 충격 (긴 것 우선)
TIER2_ECON_PHRASES: Tuple[str, ...] = (
    "주가폭락",
    "경제위기",
    "파산",
    "부도",
    "도산",
)

# 주가·증시 맥락에서만 인정하는 폭락/급락 (단독 '폭락'은 스포츠 등 오탐 가능)
TIER2_MARKET_CTX = ("주가", "코스피", "코스닥", "증시", "증권", "종목", "시장")

# 2순위: 국제 분쟁
TIER2_WAR_PHRASES: Tuple[str, ...] = (
    "전쟁",
    "테러",
    "충돌",
)

# 2순위: 연예 — 반드시 '이름 후보 + 트리거' 형태로만 인정 (트리거만 있으면 제외)
ENT_TRIGGERS: Tuple[str, ...] = ("이혼", "열애", "폭로", "논란")

# 이름으로 쓰이기 어려운 흔한 단어 (연예 헤드라인에서 제외)
ENT_NAME_STOPWORDS: frozenset[str] = frozenset(
    {
        "배우",
        "가수",
        "아이돌",
        "그룹",
        "걸그룹",
        "보이그룹",
        "소속사",
        "전 소속",
        "소속",
        "매체",
        "보도",
        "관계자",
        "측",
        "소식",
        "확인",
        "입장",
        "논란",  # 트리거 자체
        "이혼",
        "열애",
        "폭로",
        "한",
        "관련",
        "오늘",
        "최근",
        "다시",
        "또",
    }
)

# 3순위: 건강·식품 (구체 구문 우선)
TIER3_PHRASES: Tuple[str, ...] = (
    "발암물질",
    "식품오염",
    "식품 오염",
    "식중독",
    "신종바이러스",
    "신종 바이러스",
)


def load_env_file(env_path: str) -> Dict[str, str]:
    """초보자용 간단 .env 파서(KEY=VALUE)."""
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


def parse_pubdate_to_kst_date(pub_date_str: str) -> Optional[date]:
    """pubDate → KST 날짜."""
    if not pub_date_str:
        return None
    try:
        dt = parsedate_to_datetime(pub_date_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return dt.astimezone(KST).date()
    except Exception:
        return None


def fetch_news_last_n_days(
    client_id: str,
    client_secret: str,
    query: str = DEFAULT_QUERY,
    target_count: int = 300,
    days: int = 3,
    page_size: int = 100,
) -> List[Dict]:
    """최근 days일(KST) 뉴스를 최대 target_count개까지 수집합니다."""
    headers = {
        "X-Naver-Client-Id": client_id,
        "X-Naver-Client-Secret": client_secret,
    }

    today = datetime.now(KST).date()
    from_date = today - timedelta(days=days - 1)
    items: List[Dict] = []

    for day_idx in range(days):
        start = day_idx * page_size + 1
        params = {
            "query": query,
            "display": page_size,
            "start": start,
            "sort": "date",
        }
        resp = requests.get(
            NAVER_NEWS_SEARCH_API_URL,
            headers=headers,
            params=params,
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        page_items = data.get("items", []) or []

        for it in page_items:
            pub_date_str = it.get("pubDate", "")
            pub_date_kst = parse_pubdate_to_kst_date(pub_date_str)
            if pub_date_kst is None:
                continue
            if from_date <= pub_date_kst <= today:
                items.append(it)
                if len(items) >= target_count:
                    return items[:target_count]

    return items[:target_count]


def strip_title_html(title: str) -> str:
    """네이버 뉴스 제목의 <b> 태그 등을 제거합니다."""
    cleaned = re.sub(r"<[^>]+>", "", title or "")
    return html.unescape(cleaned).strip()


def _mask_fire_noise(title: str) -> str:
    """
    '삼성화재' 같은 법인명 속 '화재'가 실제 화재 사건으로 잡히지 않게 가립니다.
    """
    t = title
    for noise in FIRE_NOISE_PHRASES:
        t = t.replace(noise, "\u3000")  # IDEOGRAPHIC SPACE — 길이 유지에 가깝게 유지
    return t


def match_tier1(title: str) -> List[Tuple[str, int]]:
    """1순위 키워드 매칭. (키워드, 가중치) 후보 리스트."""
    out: List[Tuple[str, int]] = []
    for phrase in sorted(TIER1_PHRASES, key=len, reverse=True):
        if phrase == "화재":
            masked = _mask_fire_noise(title)
            if "화재" not in masked:
                continue
            out.append(("화재", WEIGHT_TIER1))
            continue
        if phrase in title:
            out.append((phrase, WEIGHT_TIER1))
    return out


def match_tier2_econ(title: str) -> List[Tuple[str, int]]:
    """2순위 경제 충격."""
    found: List[Tuple[str, int]] = []
    for phrase in sorted(TIER2_ECON_PHRASES, key=len, reverse=True):
        if phrase in title:
            found.append((phrase, WEIGHT_TIER2))
    if ("급락" in title or "폭락" in title) and any(k in title for k in TIER2_MARKET_CTX):
        found.append(("주가급락", WEIGHT_TIER2))
    return found


def match_tier2_war(title: str) -> List[Tuple[str, int]]:
    """2순위 전쟁·테러·충돌."""
    found: List[Tuple[str, int]] = []
    for phrase in sorted(TIER2_WAR_PHRASES, key=len, reverse=True):
        if phrase in title:
            found.append((phrase, WEIGHT_TIER2))
    return found


def extract_entertainment_keyword(title: str) -> Optional[str]:
    """
    연예 2순위: '연예인(이름 후보) + 이혼/열애/폭로/논란' 형태만 인정.
    - 트리거만 있는 제목은 None (일반 논란 기사와 구분이 어려우면 제외)
    """
    for trig in ENT_TRIGGERS:
        if trig not in title:
            continue
        idx = title.index(trig)
        before = title[:idx].strip()
        # 트리거 직전에 등장한 한글 덩어리 후보들
        chunks = re.findall(r"[가-힣·]{2,8}", before)
        for cand in reversed(chunks):
            plain = cand.replace("·", "")
            if len(plain) < 2:
                continue
            if plain in ENT_NAME_STOPWORDS:
                continue
            # 너무 일반적인 한 글자 반복 등 제외
            return f"{plain} {trig}"
    return None


def match_tier2_ent(title: str) -> List[Tuple[str, int]]:
    kw = extract_entertainment_keyword(title)
    if kw:
        return [(kw, WEIGHT_TIER2)]
    return []


def match_tier3(title: str) -> List[Tuple[str, int]]:
    """3순위 건강·식품·바이러스."""
    found: List[Tuple[str, int]] = []
    for phrase in sorted(TIER3_PHRASES, key=len, reverse=True):
        if phrase in title:
            found.append((phrase.replace(" ", ""), WEIGHT_TIER3))

    # '신종' + ('바이러스' 또는 '감염') 조합 (띄어쓰기 다양할 수 있음)
    if "신종" in title and ("바이러스" in title or "감염병" in title or "질병" in title):
        if not any(x[0].startswith("신종") for x in found):
            found.append(("신종바이러스", WEIGHT_TIER3))

    if "발암" in title and not any(x[0] == "발암" or x[0] == "발암물질" for x in found):
        found.append(("발암", WEIGHT_TIER3))

    return found


def classify_title(title: str) -> Optional[Tuple[str, int]]:
    """
    제목 하나에 대해 허용 카테고리 중 '가장 강한' 한 가지만 채택합니다.
    - 한 기사에서 여러 키워드가 있어도 점수는 한 번만 올라갑니다(과대 가산 방지).
    반환: (집계용 키워드, 가중치) 또는 None(카테고리 비해당 → 완전 제외)
    """
    candidates: List[Tuple[str, int]] = []
    candidates.extend(match_tier1(title))
    candidates.extend(match_tier2_econ(title))
    candidates.extend(match_tier2_war(title))
    candidates.extend(match_tier2_ent(title))
    candidates.extend(match_tier3(title))

    if not candidates:
        return None

    # (가중치 큰 것, 키워드 길이 긴 것) 우선 — 같은 티어면 더 구체적인 긴 구문 선호
    best = max(candidates, key=lambda x: (x[1], len(x[0])))
    return best


def aggregate_keywords(
    clean_titles: List[str],
) -> Tuple[Counter[str], Dict[str, List[str]]]:
    """
    카테고리에 해당하는 제목만 반영해 키워드별 가중 점수를 합산합니다.
    반환:
      - scores: 키워드 → 누적 가중 점수
      - keyword_to_titles: 키워드 → 해당 분류로 잡힌 제목들(순서 유지)
    """
    scores: Counter[str] = Counter()
    keyword_to_titles: Dict[str, List[str]] = defaultdict(list)

    for t in clean_titles:
        if not t:
            continue
        hit = classify_title(t)
        if hit is None:
            continue
        kw, w = hit
        scores[kw] += w
        keyword_to_titles[kw].append(t)

    return scores, keyword_to_titles


def pick_top1(scores: Counter[str]) -> Optional[str]:
    """가중 점수 최대인 키워드 1개. 동점이면 키워드 문자열 사전순(결정적)."""
    if not scores:
        return None
    max_score = max(scores.values())
    tops = [k for k, v in scores.items() if v == max_score]
    return sorted(tops)[0]


def pick_related_headlines(
    top_keyword: str,
    keyword_to_titles: Dict[str, List[str]],
    all_clean_titles: List[str],
    limit: int = 3,
) -> List[str]:
    """
    Top1 키워드에 묶였던 제목을 우선 3개,
    부족하면 제목에 키워드 문자열이 포함된 기사로 채웁니다.
    """
    seen = set()
    out: List[str] = []

    for t in keyword_to_titles.get(top_keyword, []):
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
        if len(out) >= limit:
            return out

    # 부족 시: 키워드 부분문자열(연예 'OO 이혼' 등) 매칭
    for t in all_clean_titles:
        if t in seen:
            continue
        if top_keyword in t:
            seen.add(t)
            out.append(t)
            if len(out) >= limit:
                break

    return out[:limit]


# Windows 콘솔 한글 깨짐 완화
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


def main() -> None:
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    env = load_env_file(env_path)

    client_id = env.get("NAVER_CLIENT_ID", "").strip()
    client_secret = env.get("NAVER_CLIENT_SECRET", "").strip()

    if not client_id or not client_secret:
        print("오류: .env에 `NAVER_CLIENT_ID`와 `NAVER_CLIENT_SECRET`을 넣어주세요.")
        return

    news_items = fetch_news_last_n_days(
        client_id=client_id,
        client_secret=client_secret,
        query=DEFAULT_QUERY,
        target_count=300,
        days=3,
        page_size=100,
    )

    if not news_items:
        print("결과: 최근 3일 뉴스 데이터를 가져오지 못했습니다.")
        return

    clean_titles = [strip_title_html(it.get("title", "")) for it in news_items if it.get("title")]

    scores, keyword_to_titles = aggregate_keywords(clean_titles)
    top1 = pick_top1(scores)

    if not top1:
        print(
            "결과: 최근 3일 수집 기사 중, 지정 카테고리(사건·재난·연예 이슈·경제 충격·건강 등)에 "
            "해당하는 제목이 없습니다. (홍보/일반 뉴스는 제외됩니다)"
        )
        sys.exit(1)

    related = pick_related_headlines(top1, keyword_to_titles, clean_titles, limit=3)

    total_score = scores[top1]

    # 사람이 보기 쉬운 요약
    print("=== 카테고리 기반 선정 결과 (최근 3일) ===")
    print(f"선정 키워드: {top1}")
    print(f"가중 점수 합: {total_score}")
    print("")
    print("참고: 상위 키워드 후보(가중 점수 내림차순, 최대 5개)")
    ranked = sorted(scores.items(), key=lambda x: (-x[1], x[0]))
    for i, (kw, sc) in enumerate(ranked[:5], start=1):
        print(f"  {i}. {kw} (가중 점수: {sc})")
    print("")
    print("선정 키워드에 연결된 뉴스 헤드라인(실제 보도 제목, 최대 3개):")
    for i, h in enumerate(related, start=1):
        print(f"  {i}. {h}")
    print("==========================================")
    print("")

    # generate_content.py / Gemini 파싱용 고정 마커 (ASCII)
    print(f"SELECTED_KEYWORD: {top1}")
    for i in range(3):
        line = related[i] if i < len(related) else ""
        print(f"RELATED_HEADLINE_{i + 1}: {line}")

    # 하위 호환: 첫 줄 형식 (generate_content 파서 fallback)
    print(f"1. {top1} (가중 점수: {total_score})")

    # 기존 RELATED_TITLES 블록 (3개만)
    print("RELATED_TITLES:")
    for j, t in enumerate(related[:3], start=1):
        print(f"{j}. {t}")


if __name__ == "__main__":
    main()
