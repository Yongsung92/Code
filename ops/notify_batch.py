"""
매일 배치 결과를 텔레그램으로 알린다.

run.py가 남긴 batch_status.json(실패 배치ㆍ부분 실패ㆍ요약 대기ㆍ오래된 데이터 파일)과
run_daily.sh가 넘기는 단계별 종료 코드(--step 이름=코드)를 합쳐 한 메시지로 보낸다.
기본은 문제가 있을 때만 보내고, --always를 주면 정상일 때도 한 줄 보낸다.

봇 토큰ㆍ채팅 ID는 환경변수 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 또는 --env 파일에서 읽는다.
(--env 파일은 KEY=VALUE 줄 형식. 토큰 이름은 TELEGRAM_BOT_TOKEN, BOT_TOKEN, TOKEN 중 있는 것,
 채팅 ID는 TELEGRAM_CHAT_ID, CHAT_ID 중 있는 것을 쓴다.) 토큰 값은 출력하지 않는다.

사용법(run_daily.sh 끝에):
  venv/bin/python ops/notify_batch.py --env /home/ubuntu/telegram-watch/telegram.env \\
      --step 뉴스요약=$NEWS_RC --step 배포=$PUBLISH_RC
  python ops/notify_batch.py --dry-run --always     # 보내지 않고 메시지만 출력
"""
import argparse
import json
import os
import sys

import requests

CODE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATUS_PATH = os.path.join(CODE_DIR, "batch_status.json")
TOKEN_KEYS = ("TELEGRAM_BOT_TOKEN", "BOT_TOKEN", "TOKEN")
CHAT_KEYS = ("TELEGRAM_CHAT_ID", "CHAT_ID")


def read_env(path: str) -> dict:
    out = {}
    if not path:
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip().removeprefix("export ").strip()] = v.strip().strip('"').strip("'")
    return out


def pick(env: dict, keys: tuple) -> str:
    for k in keys:
        v = os.environ.get(k) or env.get(k)
        if v:
            return v
    return ""


def build_message(status: dict, steps: dict) -> tuple:
    """(메시지, 문제 있음 여부)"""
    lines, problem = [], False
    if not status:
        lines.append("배치 결과 파일(batch_status.json)이 없습니다. run.py가 끝까지 돌지 않았을 수 있습니다.")
        problem = True
    else:
        if status.get("failed"):
            problem = True
            lines.append("실패한 배치: " + ", ".join(status["failed"]))
        for script, p in (status.get("partial") or {}).items():
            problem = True
            lines.append(f"부분 실패 {script}: {p['count']}건")
            lines += [f"  {x}" for x in p.get("lines", [])[:3]]
        stale = status.get("stale_files") or []
        if stale:
            problem = True
            lines.append(f"3일 넘게 안 바뀐 데이터 {len(stale)}개: " +
                         ", ".join(f"{s['file']}({s['days']:.0f}일)" for s in stale[:5]))
        pend = status.get("pending_summaries") or []
        if pend:
            lines.append(f"실적 요약 대기 {len(pend)}곳: " + ", ".join(pend[:10]))
    bad = {k: v for k, v in steps.items() if v != "0"}
    if bad:
        problem = True
        lines.append("실패한 단계: " + ", ".join(f"{k}(exit {v})" for k, v in bad.items()))
    when = (status or {}).get("finished_at", "")
    head = f"[대시보드 배치 {when}] " + ("확인 필요" if problem else "정상")
    return "\n".join([head] + lines), problem


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", help="텔레그램 토큰ㆍ채팅 ID가 든 KEY=VALUE 파일")
    parser.add_argument("--step", action="append", default=[], metavar="이름=종료코드",
                        help="run_daily.sh 단계별 종료 코드 (여러 번 줄 수 있음)")
    parser.add_argument("--always", action="store_true", help="정상일 때도 보냄")
    parser.add_argument("--dry-run", action="store_true", help="보내지 않고 출력만")
    args = parser.parse_args()

    status = {}
    if os.path.exists(STATUS_PATH):
        with open(STATUS_PATH, encoding="utf-8") as f:
            status = json.load(f)
    steps = dict(s.split("=", 1) for s in args.step if "=" in s)
    text, problem = build_message(status, steps)
    print(text)
    if not (problem or args.always):
        print("문제 없음 -> 알림 생략")
        return 0
    if args.dry_run:
        return 0

    env = read_env(args.env)
    token, chat = pick(env, TOKEN_KEYS), pick(env, CHAT_KEYS)
    if not token or not chat:
        print("텔레그램 토큰 또는 채팅 ID를 찾지 못했습니다.")
        return 1
    try:
        resp = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                             data={"chat_id": chat, "text": text[:4000]}, timeout=30)
        if not resp.ok:
            print(f"텔레그램 전송 실패: HTTP {resp.status_code}")
            return 1
    except requests.RequestException as e:
        print(f"텔레그램 전송 실패: {type(e).__name__}")
        return 1
    print("텔레그램 전송 완료")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
