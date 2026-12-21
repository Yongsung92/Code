"""
배치에 필요한 자격증명을 Windows 자격 증명 관리자에 저장한다 (최초 1회, 바뀌었을 때만).
평문 파일이 아니라 OS 자격 증명 관리자에 암호화되어 저장된다.

  python save_credentials.py krx    # KRX 아이디/비밀번호 (etf 배치)
  python save_credentials.py dart   # DART Open API 인증키 (dart 배치)
  python save_credentials.py edinet # 일본 EDINET API 키 (financials 배치, 일본 기업)
  python save_credentials.py openrouter # OpenRouter API 키 (로컬 LLM 요약)
"""
import getpass
import sys

import keyring


def save_krx() -> None:
    mbr_id = input("KRX 아이디: ").strip()
    pw = getpass.getpass("KRX 비밀번호 (화면에 표시되지 않습니다): ")
    if not mbr_id or not pw:
        print("비어 있어 저장하지 않았습니다.")
        return
    keyring.set_password("etf_krx", "krx_id", mbr_id)
    keyring.set_password("etf_krx", "krx_pw", pw)
    print("KRX 자격증명 저장 완료.")


def save_dart() -> None:
    api_key = getpass.getpass("DART API 인증키 (화면에 표시되지 않습니다): ").strip()
    if not api_key:
        print("비어 있어 저장하지 않았습니다.")
        return
    keyring.set_password("dart_api", "api_key", api_key)
    print("DART 인증키 저장 완료.")


def save_edinet() -> None:
    api_key = getpass.getpass("EDINET API 키 (화면에 표시되지 않습니다): ").strip()
    if not api_key:
        print("비어 있어 저장하지 않았습니다.")
        return
    keyring.set_password("edinet_api", "api_key", api_key)
    print("EDINET API 키 저장 완료.")


def save_openrouter() -> None:
    api_key = getpass.getpass("OpenRouter API 키 (화면에 표시되지 않습니다): ").strip()
    if not api_key:
        print("비어 있어 저장하지 않았습니다.")
        return
    keyring.set_password("openrouter", "api_key", api_key)
    print("OpenRouter 키 저장 완료.")


if __name__ == "__main__":
    targets = {"krx": save_krx, "dart": save_dart, "edinet": save_edinet,
               "openrouter": save_openrouter}
    if len(sys.argv) != 2 or sys.argv[1] not in targets:
        sys.exit(__doc__)
    targets[sys.argv[1]]()
