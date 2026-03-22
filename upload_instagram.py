"""
4단계: Zernio REST API로 인스타그램에 카드뉴스 캐러셀 자동 업로드

requests 라이브러리로 직접 API 호출 (SDK 미사용)

필요 .env 변수:
- ZERNIO_API_KEY: Zernio API 키 (필수)
- ZERNIO_ACCOUNT_ID: 인스타그램 계정 ID (필수)

API 문서: https://docs.zernio.com
"""

from __future__ import annotations

import os
import sys
import time
from typing import Dict, List

import requests


BASE_URL = "https://zernio.com/api/v1"


def load_env(env_path: str) -> Dict[str, str]:
    """.env 파일 파싱 (KEY=VALUE)."""
    values: Dict[str, str] = {}
    if not os.path.exists(env_path):
        return values
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def _card_paths(base_dir: str) -> List[str]:
    """card_1.png ~ card_N.png 경로를 순서대로 수집."""
    paths: List[str] = []
    for sub in [base_dir, os.path.join(base_dir, "output")]:
        n = 1
        while True:
            p = os.path.join(sub, f"card_{n}.png")
            if not os.path.isfile(p):
                break
            paths.append(p)
            n += 1
        if paths:
            return paths
    return []


def read_caption(dir_path: str) -> str:
    """caption.txt에서 캡션 읽기."""
    p = os.path.join(dir_path, "caption.txt")
    if not os.path.isfile(p):
        return ""
    with open(p, "r", encoding="utf-8") as f:
        return (f.read() or "").strip()


def upload_image(path: str, headers: Dict[str, str]) -> str:
    """
    이미지를 Zernio에 multipart/form-data로 업로드하고 publicUrl 반환.
    POST /v1/media (파일 4MB 이하) 또는 presign+PUT (5GB 이하)
    """
    file_name = os.path.basename(path)
    file_size = os.path.getsize(path)
    direct_max = 4 * 1024 * 1024  # 4MB

    if file_size <= direct_max:
        # 1. multipart/form-data로 직접 업로드 (POST /media)
        with open(path, "rb") as f:
            resp = requests.post(
                f"{BASE_URL}/media",
                headers=headers,
                files={"files": (file_name, f, "image/png")},
                timeout=120,
            )
        resp.raise_for_status()
        data = resp.json()
        # 응답: files[0].url 또는 publicUrl
        public_url = data.get("publicUrl") or data.get("public_url")
        if not public_url:
            files = data.get("files", [])
            if files:
                f0 = files[0] if isinstance(files[0], dict) else getattr(files[0], "url", None)
                public_url = f0.get("url") if isinstance(f0, dict) else f0
        if not public_url:
            raise RuntimeError(f"업로드 응답에 URL 없음: {data}")
        return str(public_url)

    # 2. 큰 파일: presign + PUT
    presign_resp = requests.post(
        f"{BASE_URL}/media/presign",
        headers={**headers, "Content-Type": "application/json"},
        json={"fileName": file_name, "fileType": "image/png"},
        timeout=30,
    )
    presign_resp.raise_for_status()
    presign_data = presign_resp.json()
    upload_url = presign_data.get("uploadUrl") or presign_data.get("upload_url")
    public_url = presign_data.get("publicUrl") or presign_data.get("public_url")
    if not upload_url or not public_url:
        raise RuntimeError(f"presign 응답에 URL 없음: {presign_data}")
    with open(path, "rb") as f:
        raw = f.read()
    requests.put(upload_url, data=raw, headers={"Content-Type": "image/png"}, timeout=120).raise_for_status()
    return str(public_url)


def main() -> None:
    # Windows 콘솔 한글 깨짐 방지
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    base_dir = os.path.dirname(os.path.abspath(__file__))
    env = load_env(os.path.join(base_dir, ".env"))

    ZERNIO_API_KEY = env.get("ZERNIO_API_KEY", "").strip()
    if not ZERNIO_API_KEY:
        print("오류: .env에 ZERNIO_API_KEY를 설정해 주세요.")
        sys.exit(1)

    ZERNIO_ACCOUNT_ID = env.get("ZERNIO_ACCOUNT_ID", "").strip()
    if not ZERNIO_ACCOUNT_ID:
        print("오류: .env에 ZERNIO_ACCOUNT_ID를 설정해 주세요.")
        sys.exit(1)

    headers = {"Authorization": f"Bearer {ZERNIO_API_KEY}"}

    # 카드 이미지 경로 수집
    card_paths = _card_paths(base_dir)
    if not card_paths:
        print("오류: card_1.png 이상의 카드 이미지를 찾지 못했습니다.")
        sys.exit(1)

    # 캡션 읽기
    caption_dir = os.path.dirname(card_paths[0])
    caption = read_caption(caption_dir) or read_caption(base_dir)

    # 1. 각 이미지 업로드 → publicUrl 수집
    media_urls: List[str] = []
    for i, path in enumerate(card_paths, start=1):
        try:
            public_url = upload_image(path, headers)
            media_urls.append(public_url)
            print(f"  card_{i}.png 업로드 완료")
        except requests.exceptions.RequestException as e:
            print(f"오류: card_{i}.png 업로드 실패 - {e}")
            sys.exit(1)

    # 2. 캐러셀 포스트 발행 (타임아웃 120초, 실패 시 30초 대기 후 1회 재시도)
    body = {
        "content": caption,
        "mediaItems": [{"type": "image", "url": url} for url in media_urls],
        "platforms": [
            {"platform": "instagram", "accountId": ZERNIO_ACCOUNT_ID}
        ],
        "publishNow": True,
    }

    result = None
    for attempt in range(2):
        try:
            resp = requests.post(
                f"{BASE_URL}/posts",
                headers={**headers, "Content-Type": "application/json"},
                json=body,
                timeout=120,
            )
            resp.raise_for_status()
            result = resp.json()
            break
        except requests.exceptions.RequestException as e:
            is_timeout = isinstance(e, requests.exceptions.Timeout)
            print(f"오류: 캐러셀 발행 실패 - {e}")
            if hasattr(e, "response") and e.response is not None:
                try:
                    err_body = e.response.json()
                    print(f"  응답: {err_body}")
                except Exception:
                    print(f"  본문: {e.response.text[:500]}")
            if attempt == 0 and is_timeout:
                print("  30초 후 재시도합니다...")
                time.sleep(30)
            else:
                sys.exit(1)
    if result is None:
        sys.exit(1)

    # 3. 성공/실패 출력
    post = result.get("post", result)
    post_id = post.get("_id", post.get("id", "N/A"))
    platform_url = None
    for p in post.get("platforms", []):
        if p.get("platform") == "instagram":
            platform_url = p.get("platformPostUrl")
            break

    print("인스타그램 캐러셀 업로드 완료 (즉시 발행)")
    print(f"  포스트 ID: {post_id}")
    if platform_url:
        print(f"  게시 URL: {platform_url}")


if __name__ == "__main__":
    main()
