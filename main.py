"""
인스타그램 자동 포스팅 파이프라인 메인 스크립트
순서: 트렌드 조회 → 이미지 생성(create_image.py 내부에서 generate_content.py 호출) → 인스타그램 업로드
"""

import subprocess
import sys


def run_script(script_name: str, step_num: int) -> bool:
    """
    Python 스크립트를 실행하고 성공 여부를 반환
    실패 시 오류 출력 후 False 반환
    """
    print(f"\n[{step_num}] {script_name} 시작...")
    try:
        result = subprocess.run([sys.executable, script_name])
        if result.returncode != 0:
            print(f"❌ 오류 발생: {script_name} (종료 코드: {result.returncode})")
            return False
        print(f"✅ {script_name} 완료")
        return True
    except Exception as e:
        print(f"❌ 실행 실패: {script_name}")
        print(f"예외: {e}")
        return False


def main():
    """전체 파이프라인 실행"""
    print("=" * 50)
    print("인스타그램 자동 포스팅 파이프라인 시작")
    print("=" * 50)

    # 실행할 스크립트 목록 (순서대로)
    # generate_content.py는 create_image.py에서만 호출됨 (중복 실행 방지)
    scripts = [
        "get_trends.py",
        "create_image.py",
        "upload_instagram.py",
    ]

    for i, script in enumerate(scripts, start=1):
        if not run_script(script, i):
            print(f"\n⚠️ 파이프라인 중단: {script} 실패")
            sys.exit(1)

    print("\n" + "=" * 50)
    print("✅ 전체 파이프라인 완료")
    print("=" * 50)


if __name__ == "__main__":
    main()
