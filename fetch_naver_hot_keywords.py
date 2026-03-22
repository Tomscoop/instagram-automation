import os
import re
import html
import urllib.parse

import requests
import feedparser


def load_env_file(env_path: str) -> dict:
    """
    간단한 .env 파서:
    - 한 줄당 KEY=VALUE 형태만 지원(초보자용으로 단순화)
    - 주석(#)과 빈 줄은 무시
    """
    values = {}
    if not os.path.exists(env_path):
        return values

    with open(env_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def fetch_rss_entries(rss_url: str):
    """
    RSS URL을 다운로드해서 feedparser로 파싱한 결과를 반환합니다.
    """
    headers = {
        # 일부 사이트는 User-Agent 없으면 막거나 다른 응답을 줄 수 있어요.
        "User-Agent": "Mozilla/5.0 (compatible; HotKeywordBot/1.0; +https://example.com/bot)",
    }

    response = requests.get(rss_url, headers=headers, timeout=20, allow_redirects=True)

    # RSS가 죽어있으면(404 등) 예외로 종료하지 말고 None을 반환해 대체 로직으로 넘깁니다.
    if response.status_code != 200:
        return None, {
            "status_code": response.status_code,
            "final_url": response.url,
        }

    # feedparser는 bytes/str 모두 받을 수 있어요.
    return feedparser.parse(response.content), None


def fetch_google_trends_top_keywords_fallback_html(limit: int = 5):
    """
    Google Trends RSS가 404 등으로 실패했을 때의 대체 로직입니다.

    Google Trends '일간 급상승 검색어' 페이지 HTML에서
    `/trends/explore?q=<키워드>` 링크의 `q` 값을 뽑아 Top 5를 만듭니다.
    """
    page_url = "https://trends.google.com/trends/trendingsearches/daily?geo=KR&hl=ko"

    headers = {
        # Google은 브라우저형 User-Agent를 선호하는 편이라서 넣어둡니다.
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0 Safari/537.36",
    }

    response = requests.get(page_url, headers=headers, timeout=20, allow_redirects=True)
    if response.status_code != 200:
        return []

    page = response.text

    # 예: href="/trends/explore?q=아이폰&geo=KR&hl=ko"
    pattern = re.compile(r'href="(?:https://trends\.google\.com)?/trends/explore\?q=([^&"]+)"')

    results = []
    seen = set()

    for raw_kw in pattern.findall(page):
        kw = html.unescape(raw_kw).strip()
        if not kw:
            continue

        # url 인코딩이 섞여있을 수 있어서 unquote 시도
        try:
            kw = urllib.parse.unquote(kw)
        except Exception:
            pass

        # 너무 짧으면 제외
        if len(kw) < 2:
            continue
        if kw in seen:
            continue
        seen.add(kw)
        results.append(kw)
        if len(results) >= limit:
            break

    return results


def extract_top_keywords_from_rss_feed(feed, limit: int = 5):
    """
    Google Trends RSS 항목에서 키워드를 추출합니다.
    보통 `<title>`에 키워드가 들어있어서 title을 우선으로 뽑습니다.
    """
    results = []
    seen = set()

    for entry in feed.entries:
        # feedparser entry는 dict 비슷하게 동작합니다.
        title = (entry.get("title", "") or "").strip()
        if not title:
            # title이 없으면 description/summary에서 첫 줄을 시도합니다.
            desc = (entry.get("description", "") or entry.get("summary", "") or "").strip()
            title = desc.splitlines()[0].strip() if desc else ""

        if not title:
            continue

        # 같은 제목이 반복되면 중복 제거
        if title in seen:
            continue
        seen.add(title)

        results.append(title)
        if len(results) >= limit:
            break

    return results


def main():
    # 1) .env > 환경변수 > 기본값 순서로 RSS URL을 결정합니다.
    default_rss_url = "https://trends.google.com/trends/trendingsearches/daily/rss?geo=KR"

    # 현재 파일과 같은 폴더에 있다고 가정합니다.
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    env_values = load_env_file(env_path)

    rss_url = (
        os.environ.get("GOOGLE_TRENDS_RSS_URL", "").strip()
        or env_values.get("GOOGLE_TRENDS_RSS_URL", "").strip()
        or default_rss_url
    )

    feed, rss_error = fetch_rss_entries(rss_url)

    top_keywords = []

    if feed is not None:
        # feedparser는 feed.bozo 플래그로 파싱이 이상했는지 알려줄 때가 있어요.
        if getattr(feed, "bozo", 0):
            print("경고: RSS 파싱 중 문제가 있었을 수 있어요(대체 경로로 진행할 수 있습니다).")

        # RSS에서 Top N 추출
        top_keywords = extract_top_keywords_from_rss_feed(feed, limit=5)

    if not top_keywords:
        # RSS가 죽거나(404 등) 또는 구조가 달라 RSS에서 키워드를 못 뽑는 경우 대체 로직 실행
        print("경고: Google Trends RSS에서 키워드를 가져오지 못했습니다. (대체 경로로 진행)")
        if rss_error:
            print(f"- RSS 상태코드: {rss_error.get('status_code')}")
            print(f"- 최종 URL: {rss_error.get('final_url')}")
        top_keywords = fetch_google_trends_top_keywords_fallback_html(limit=5)

    print("Google Trends 한국 일간 급상승 키워드 Top 5")
    if not top_keywords:
        print("추출된 키워드가 없어요. (RSS/HTML 구조가 변경되었을 수 있어요)")
        return

    for i, kw in enumerate(top_keywords, start=1):
        print(f"{i}. {kw}")


if __name__ == "__main__":
    main()

