"""
서버 credentials.json에 OpenRouter API 키를 안전하게 추가한다.

사용:
  venv/bin/python llm/set_openrouter_key.py

SSH 원격 실행 시에는 TTY를 할당해야 입력이 화면에 보이지 않는다:
  ssh -t ... "venv/bin/python llm/set_openrouter_key.py"

키는 화면에 표시하지 않고, 파일은 임시 파일 -> 원자적 교체로 저장하며 권한을 600으로 맞춘다.
키 값을 stdout이나 로그에 출력하지 않는다. 형식이 잘못되면 저장하지 않고 최대 3번 다시 입력받는다.
"""
import getpass
import json
import os
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CRED = BASE_DIR / "credentials.json"


def clean_key(raw: str) -> str:
    """붙여넣기 제어문자/주변 텍스트가 있으면 OpenRouter 키 부분만 추출한다."""
    raw = (raw or "").strip()
    match = re.search(r"sk-or-[A-Za-z0-9_-]{20,250}", raw)
    return match.group(0) if match else raw


def validate_key(key: str) -> str:
    """정상 OpenRouter 키 형식이면 빈 문자열, 아니면 사유를 돌려준다."""
    if not key:
        return "키가 비어 있습니다."
    if not key.isprintable():
        return "비인쇄 문자(줄바꿈·제어문자)가 포함되어 있습니다."
    if any(ch.isspace() for ch in key):
        return "공백이나 줄바꿈이 포함되어 있습니다."
    if not all(ord(ch) < 128 for ch in key):
        return "ASCII 문자가 아닌 값이 포함되어 있습니다."
    if not key.startswith("sk-or-"):
        return "OpenRouter 키는 보통 'sk-or-'로 시작합니다."
    if not 20 <= len(key) <= 120:
        return f"길이가 비정상입니다({len(key)}자). 보통 70자 안팎의 한 줄입니다."
    return ""


def main() -> int:
    path = Path(os.environ.get("AGENT_CREDENTIALS_PATH") or DEFAULT_CRED)
    if not path.exists():
        print(f"[오류] 자격증명 파일이 없습니다: {path}")
        return 1
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        print(f"[오류] credentials.json을 읽지 못했습니다: {exc}")
        return 1
    if not isinstance(data, dict):
        print("[오류] credentials.json 형식이 올바르지 않습니다.")
        return 1

    print("OpenRouter 키를 붙여넣으세요. 'sk-or-v1-...' 한 줄(약 70자)만 입력하고 Enter.")
    key = ""
    for attempt in range(3):
        entered = getpass.getpass("OpenRouter API key: ").strip()
        cleaned = clean_key(entered)
        if cleaned != entered:
            print("[안내] 붙여넣은 내용에서 OpenRouter 키 부분만 추출했습니다.")
        reason = validate_key(cleaned)
        if not reason:
            key = cleaned
            break
        print(f"[오류] {reason} (입력 길이 {len(cleaned)}자)")
        if attempt < 2:
            print("키 문자열만 다시 복사해 붙여넣어 주세요.")
    if not key:
        print("[오류] 올바른 키를 입력하지 못해 저장하지 않았습니다. 기존 값은 그대로 둡니다.")
        return 1

    data["OPENROUTER_API_KEY"] = key
    tmp = path.with_name(path.name + ".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        print(f"[오류] 저장 실패: {exc}")
        return 1

    print("OPENROUTER_API_KEY=SET")
    print("키 값은 출력하지 않았습니다. 파일 권한을 600으로 맞췄습니다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
