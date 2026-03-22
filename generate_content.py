"""
Gemini API로 인스타그램 정보카드 텍스트 생성

동작:
1) `get_trends.py` 실행 결과에서 Top 1 키워드를 가져옵니다.
2) Gemini(gemini-3-flash-preview)에게 해당 키워드에 대한
   - 제목 (15자 이내)
   - 핵심 내용 3줄 (각 관점별, 30자 이내)
   - 해시태그 5개
   를 TITLE/SUBTITLE/CONTENT1-3/HASHTAGS 형식의 일반 텍스트로 요청합니다.
3) 파싱 후 콘솔에 지정 형식대로 출력합니다.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime
import time
from typing import Any, Dict, List, Tuple

import requests


GEMINI_API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GEMINI_MODEL = "gemini-3-flash-preview"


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


def reconfigure_stdout_utf8() -> None:
    """Windows 콘솔에서 한글 깨짐을 줄이기 위한 처리."""
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass


def parse_selected_keyword_from_output(text: str) -> str:
    """
    get_trends.py가 출력하는 `SELECTED_KEYWORD:` 줄에서 키워드를 가져옵니다.
    (카테고리 선정 로직 변경 후 권장 경로)
    """
    m = re.search(r"^SELECTED_KEYWORD:\s*(.+?)\s*$", text, flags=re.MULTILINE)
    return (m.group(1) or "").strip() if m else ""


def parse_related_headlines_from_markers(text: str) -> List[str]:
    """
    RELATED_HEADLINE_1 ~ 3 마커에서 헤드라인을 순서대로 수집합니다.
    """
    heads: List[str] = []
    for i in range(1, 4):
        m = re.search(
            rf"^RELATED_HEADLINE_{i}:\s*(.*)\s*$",
            text,
            flags=re.MULTILINE,
        )
        if not m:
            continue
        line = (m.group(1) or "").strip()
        if line:
            heads.append(line)
    return heads


def parse_top1_from_get_trends_stdout(text: str) -> str:
    """
    get_trends.py 출력에서 Top 1 키워드를 추출합니다.

    예:
      1. BTS (등장 횟수: 7)
      1. 화재 (가중 점수: 15)
    """
    m = re.search(
        r"^\s*1\.\s*(.+?)\s*\((?:등장 횟수|가중 점수)",
        text,
        flags=re.MULTILINE,
    )
    if not m:
        # 출력 형식이 약간 바뀐 경우를 대비해서 fallback
        m2 = re.search(r"^\s*1\.\s*(.+?)\s*$", text, flags=re.MULTILINE)
        if m2:
            return m2.group(1).strip()
        raise RuntimeError("get_trends.py 출력에서 Top 1 키워드를 찾지 못했습니다.")
    return m.group(1).strip()


def get_top1_keyword(get_trends_script_path: str) -> str:
    """
    Top 1 키워드를 가져옵니다.

    - 기본: `python get_trends.py`를 실행하고 stdout에서 파싱
    - 예외: TOP_KEYWORD 환경변수를 주면 get_trends.py를 실행하지 않습니다.
    """
    env_kw = os.environ.get("TOP_KEYWORD", "").strip()
    if env_kw:
        return env_kw

    cmd = [sys.executable, get_trends_script_path]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8-sig",
        errors="replace",
        check=False,
        cwd=os.path.dirname(get_trends_script_path) or None,
    )

    output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if proc.returncode != 0:
        raise RuntimeError(f"get_trends.py 실행 실패 (exit={proc.returncode}). 출력:\n{output}")

    return parse_top1_from_get_trends_stdout(proc.stdout or "")


def parse_related_titles_from_output(output: str, limit: int = 3) -> List[str]:
    """
    get_trends.py 출력에서 RELATED_TITLES: 블록의
    숫자 불릿(예: 1. 제목)을 파싱합니다.
    """
    # get_trends.py에서 출력하는 ASCII 마커를 기준으로 파싱합니다.
    marker = "RELATED_TITLES:"
    lines = (output or "").splitlines()
    idx = None
    for i, line in enumerate(lines):
        if line.strip() == marker:
            idx = i
            break
    if idx is None:
        return []

    titles: List[str] = []
    for line in lines[idx + 1 :]:
        m = re.match(r"^\s*\d+\.\s*(.+?)\s*$", line)
        if m:
            titles.append(m.group(1).strip())
            if len(titles) >= limit:
                break
        # 다음 섹션을 만나면 종료(숫자형 불릿이 아닐 때)
        if titles and not m:
            break
    return titles


def get_top1_keyword_and_related_titles(get_trends_script_path: str) -> Tuple[str, List[str]]:
    """
    get_trends.py를 실행하고,
    Top1 키워드 + 관련 기사 제목 리스트를 함께 가져옵니다.
    """
    env_kw = os.environ.get("TOP_KEYWORD", "").strip()
    if env_kw:
        return env_kw, []

    cmd = [sys.executable, get_trends_script_path]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8-sig",
        errors="replace",
        check=False,
        cwd=os.path.dirname(get_trends_script_path) or None,
    )

    output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if proc.returncode != 0:
        raise RuntimeError(
            f"get_trends.py 실행 실패 (exit={proc.returncode}). 출력:\n{output}"
        )

    # 1) SELECTED_KEYWORD / RELATED_HEADLINE_* (신규, 실제 헤드라인 3개 전달)
    keyword = parse_selected_keyword_from_output(output)
    related_titles = parse_related_headlines_from_markers(output)

    # 2) fallback: 구형 출력 형식
    if not keyword:
        keyword = parse_top1_from_get_trends_stdout(proc.stdout or "")
    if len(related_titles) < 1:
        related_titles = parse_related_titles_from_output(output, limit=3)

    return keyword, related_titles[:3]


def truncate_by_chars(text: str, max_chars: int) -> str:
    """문자 개수 기준으로 잘라냅니다(한글 1글자=1자라고 가정)."""
    text = (text or "").strip()
    return text[:max_chars]


def normalize_hashtags(tags: List[str]) -> List[str]:
    """
    해시태그 5개로 정리합니다.
    - '#' 없으면 붙임
    - 비어있는 것 제거
    - 중복 제거(순서 유지)
    """
    out: List[str] = []
    seen = set()
    for t in tags:
        t = (t or "").strip()
        if not t:
            continue
        if not t.startswith("#"):
            t = "#" + t
        # 공백 포함 시 정리
        t = t.replace(" ", "")
        if len(t) < 2:
            continue
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
        if len(out) >= 5:
            break
    return out


def parse_plain_format(text: str) -> Dict[str, Any]:
    """
    Gemini 일반 텍스트 응답을 파싱하여 기존 JSON 형식 dict로 변환합니다.

    형식:
      TITLE: 제목
      SUBTITLE: 소제목
      CONTENT1: 내용1
      CONTENT2: 내용2
      CONTENT3: 내용3
      HASHTAGS: #태그1 #태그2 #태그3 ...
    """
    text = (text or "").strip()
    result: Dict[str, Any] = {
        "title": "",
        "subtitle": "",
        "contents": [],
        "hashtags": [],
    }

    def _extract(prefix: str) -> str:
        m = re.search(rf"^{re.escape(prefix)}\s*:\s*(.*)$", text, flags=re.MULTILINE | re.IGNORECASE)
        if m:
            return (m.group(1) or "").strip()
        return ""

    result["title"] = _extract("TITLE")
    result["subtitle"] = _extract("SUBTITLE")
    result["contents"] = [_extract("CONTENT1"), _extract("CONTENT2"), _extract("CONTENT3")]

    hashtags_raw = _extract("HASHTAGS")
    if hashtags_raw:
        # 공백으로 구분된 해시태그 추출 (# 포함)
        result["hashtags"] = [
            t.strip()
            for t in re.split(r"\s+", hashtags_raw)
            if t.strip()
        ]

    return result


def call_gemini_generate_card(
    keyword: str,
    api_key: str,
    related_titles: List[str],
) -> Tuple[str, Dict[str, Any]]:
    """
    Gemini에게 카드 내용을 요청하고 TITLE/SUBTITLE/CONTENT1-3/HASHTAGS 형식의
    일반 텍스트를 받습니다.
    """
    prompt = f"""
반드시 아래 형식으로만 응답하세요. 다른 설명 없이 이 형식만 출력하세요.

예시:
TITLE: 이란 전쟁 위기
SUBTITLE: 나토 지지와 미국 내 여론
CONTENT1: 미국인 62% 전쟁 반대
CONTENT2: 금·비트코인 동반 하락
CONTENT3: 기업용 AI 경쟁 격화
HASHTAGS: #이란 #전쟁 #금융시장 #주식 #원유

너는 인스타그램용 정보카드 카피라이터야. 아래 키워드에 대해 한국어로 카드 내용을 만들어줘.

요청사항:
- TITLE: 15자 이내. 짧고 임팩트 있게. 자유롭게 작성. **"~입니다", "~합니다" 절대 금지.**
- SUBTITLE: 20자 이내. 자유롭게 작성. **"~입니다", "~합니다" 절대 금지.**
- (명사형 규칙은 CONTENT1~3에만 적용)
- 작성 방식: 반드시 중립적이고 객관적인 팩트 중심으로 작성해줘.
  - 특정 정당/정치인/인물에 유리하거나 불리하게 보이도록 유도하는 표현(칭찬/비난/선동/지지 요청) 금지.
  - 뉴스 기사처럼 '무엇이 발표/보도되었는지'의 사실만 전달하고, 확정되지 않은 추측/희망/요청 금지.
- 문장 톤: 홍보/응원/비판 느낌이 나지 않게, 정보 전달에 집중해줘.
- 반드시 최근 3일 내 실제로 보도/발표된 내용만 근거로 작성해 주세요.
  - '이 키워드가 왜 지금 화제인지'에 대한 구체적인 이유와 배경을 포함해 주세요.
  - '오늘 이 뉴스가 왜 중요한가'를 핵심으로 작성해 주세요.
  - 일반 상식 수준의 설명만 반복하지 말고, 최근 3일 내 발생한 구체 사건/수치/이름을
    가능한 한 1개 이상 포함해 주세요.
  - 아래 '참고 기사 제목'에 없는 정보는 추측/창작하지 마세요.
- CONTENT1, CONTENT2, CONTENT3: **반드시 각 20자 이내(공백 포함)**. 절대 초과 금지. 짧을수록 잘림 없이 안정적으로 출력됩니다.
  **반드시 명사로 끝낼 것.** "~합니다", "~됩니다", "~입니다" 금지. 구어체 문장이 아닌 짧은 명사형 구문으로만 작성.
  서로 다른 관점으로: 1) 팩트·사건 요지 2) 피해·현재상황 3) 전망·향후.
  좋은 예: "미국인 62% 전쟁 반대", "금·비트코인 동반 하락", "기업용 AI 경쟁 격화"
  나쁜 예: "미국인이 전쟁에 반대합니다", "금 가격이 하락 중입니다"
- HASHTAGS: 해시태그 5개를 공백으로 구분. # 포함.
- 이모지(⚡,🔥 등) 넣지 마.

참고 기사 제목(최근 3일, 실제 뉴스 헤드라인 — 반드시 이 문장들에 근거해 작성):
{chr(10).join([f"- {t}" for t in related_titles]) if related_titles else "- (관련 기사 제목을 찾지 못했습니다)"}

키워드: {keyword}
"""

    url = GEMINI_API_URL.format(model=GEMINI_MODEL)
    params = {"key": api_key}
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [{"text": prompt}],
            }
        ],
        # 안전하게 파싱하려고 길이를 조금 제한(필요 시 조정)
        "generationConfig": {
            # 너무 길어지지 않게 온도를 낮추고, 출력이 잘리지 않도록 토큰 상한을 충분히 둡니다.
            "temperature": 0.3,
            "maxOutputTokens": 2048,
        },
    }

    headers = {"Content-Type": "application/json; charset=utf-8"}
    # 429(요청 한도 초과) 등이 나올 수 있어서 간단 재시도 로직을 둡니다.
    last_err: Exception | None = None
    for attempt in range(1, 4):
        try:
            resp = requests.post(
                url, params=params, headers=headers, json=payload, timeout=60
            )
            resp.raise_for_status()
            return _parse_gemini_response(resp)
        except requests.exceptions.HTTPError as e:
            last_err = e
            status = getattr(e.response, "status_code", None)
            if status in (429, 500, 502, 503, 504):
                # 지수 백오프 대기
                sleep_s = 2 ** attempt
                print(f"경고: Gemini 요청이 실패했습니다(HTTP {status}). {sleep_s}초 후 재시도({attempt}/3)")
                time.sleep(sleep_s)
                continue
            raise
        except Exception as e:
            last_err = e
            break

    if last_err:
        raise RuntimeError(f"Gemini 요청이 반복 실패했습니다. 상세: {last_err}")
    raise RuntimeError("Gemini 요청이 반복 실패했습니다.")


def _parse_gemini_response(resp: requests.Response) -> Tuple[str, Dict[str, Any]]:
    """
    Gemini 응답에서 "생성 텍스트"만 추출합니다.
    - JSON 파싱은 하지 않습니다. (디버깅용)
    - 반환: (생성 텍스트, 원본 응답 JSON)
    """
    data = resp.json()

    # response 구조: candidates[0].content.parts[...] 형태로 여러 조각이 올 수 있어요.
    # parts[0]만 쓰면 JSON이 잘릴 수 있어서 전부 이어붙입니다.
    parts = (
        data.get("candidates", [{}])[0]
        .get("content", {})
        .get("parts", [])
    )
    text = "".join((p or {}).get("text", "") for p in parts)
    if not text:
        raise RuntimeError(f"Gemini 응답에서 생성 텍스트를 찾지 못했습니다. 응답: {data}")

    return text, data


def validate_and_format(
    result: Dict[str, Any],
) -> Tuple[str, str, List[str], List[str]]:
    title = str(result.get("title", "") or "").strip()
    subtitle = str(result.get("subtitle", "") or "").strip()
    contents = result.get("contents", []) or []
    hashtags = result.get("hashtags", []) or []

    # 핵심 3줄만 (1:팩트 2:피해·현황 3:전망)
    contents_str = [str(x).strip() for x in contents if str(x).strip()]
    while len(contents_str) < 3:
        contents_str.append("")
    contents_str = contents_str[:3]

    # 길이 제한 강제
    title = truncate_by_chars(title, 15)
    subtitle = truncate_by_chars(subtitle, 20)
    contents_str = [truncate_by_chars(x, 20) for x in contents_str]

    hashtags_norm = normalize_hashtags([str(x) for x in hashtags if x])
    while len(hashtags_norm) < 5:
        hashtags_norm.append("#뉴스")
        if len(hashtags_norm) >= 5:
            break

    return title, subtitle, contents_str, hashtags_norm[:5]


def main() -> None:
    reconfigure_stdout_utf8()

    # .env에서 GEMINI_API_KEY 읽기
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    env = load_env_file(env_path)

    gemini_api_key = env.get("GEMINI_API_KEY", "").strip()
    if not gemini_api_key:
        print("오류: .env에 `GEMINI_API_KEY`를 넣어주세요.")
        return

    get_trends_script_path = os.path.join(os.path.dirname(__file__), "get_trends.py")
    if not os.path.exists(get_trends_script_path):
        print("오류: `get_trends.py` 파일을 찾지 못했습니다.")
        return

    # 1) Top 1 키워드 + 관련 기사 제목 가져오기
    keyword, related_titles = get_top1_keyword_and_related_titles(
        get_trends_script_path=get_trends_script_path
    )

    # 2) Gemini로 카드 생성
    gemini_text, gemini_raw = call_gemini_generate_card(
        keyword=keyword, api_key=gemini_api_key, related_titles=related_titles
    )

    # 3) Gemini 생성 텍스트(TITLE/SUBTITLE/CONTENT1-3/HASHTAGS) 파싱 -> 길이/형식 검증 -> 최종 출력
    # 파싱 실패 시 원본 응답을 출력하고, 재시도 1회 추가합니다.
    def parse_with_retry(
        gemini_text_1: str,
        gemini_raw_1: Dict[str, Any],
        retry_call: bool,
    ) -> Dict[str, Any]:
        try:
            return parse_plain_format(gemini_text_1)
        except Exception as e:
            print("응답 파싱 실패:")
            print(str(e))
            print("\n--- Gemini 원본 응답(생성 텍스트) ---")
            print(gemini_text_1)
            if not retry_call:
                raise

        # 재시도 1회: Gemini를 한 번 더 호출합니다.
        gemini_text_2, gemini_raw_2 = call_gemini_generate_card(
            keyword=keyword,
            api_key=gemini_api_key,
            related_titles=related_titles,
        )
        try:
            return parse_plain_format(gemini_text_2)
        except Exception as e2:
            print("\n--- 응답 파싱 재시도 실패 ---")
            print(str(e2))
            print("\n--- Gemini 원본 응답(두 번째 생성 텍스트) ---")
            print(gemini_text_2)
            raise

    # parse (1회 실패 시 재시도 1회)
    result = parse_with_retry(gemini_text, gemini_raw, retry_call=True)

    title, subtitle, contents, hashtags = validate_and_format(result)

    print("=== 오늘의 인스타 콘텐츠 ===")
    print(f"키워드: {keyword}")
    print(f"제목: {title}")
    print(f"소제목: {subtitle}")
    print("핵심내용:")
    for i, line in enumerate(contents, start=1):
        print(f"  {i}. {line}")
    print("해시태그: " + " ".join(hashtags))
    print("===========================")


if __name__ == "__main__":
    main()

