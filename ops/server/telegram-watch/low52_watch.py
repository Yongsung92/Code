#!/usr/bin/env python3
"""Notify Telegram when value-chain stocks enter or leave the 52-week low zone."""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / "telegram.env"
STATE_PATH = ROOT / "low52_state.json"
DATA_URL = "http://54.117.165.207/valuechain/valuechain.json"
PAGE = "http://54.117.165.207/dashboard.html"
CHECK_HOUR = 7
RETRY_UNTIL_HOUR = 12
LOW_GAP_PCT = 20


def log(message: str) -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def load_env() -> dict[str, str]:
    values: dict[str, str] = {}
    if not ENV_PATH.exists():
        return values
    for raw in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_state() -> dict:
    if not STATE_PATH.exists():
        return {"seeded": False, "lows": {}}
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def save_state(state: dict) -> None:
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def fetch_valuechain() -> dict:
    req = urllib.request.Request(
        DATA_URL,
        headers={"User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache"},
    )
    with urllib.request.urlopen(req, timeout=30) as res:
        return json.loads(res.read().decode("utf-8"))


def in_low_zone(company: dict) -> bool:
    gap = company.get("low52_gap_pct")
    return bool(company.get("at_low52") or (gap is not None and gap < LOW_GAP_PCT))


def snapshot(data: dict) -> dict[str, dict]:
    lows = {}
    for company in data.get("companies") or []:
        ticker = str(company.get("ticker") or "").strip()
        if not ticker or not in_low_zone(company):
            continue
        lows[ticker] = {
            "name": company.get("name") or ticker,
            "gap": company.get("low52_gap_pct"),
            "chain": company.get("chain") or "",
        }
    return lows


def fmt_gap(gap) -> str:
    if gap is None:
        return ""
    return f" · 최저 대비 +{float(gap):.1f}%"


def build_message(entered: list[dict], exited: list[dict], updated_at: str) -> str:
    lines = [f"밸류체인 52주 신저가 · {updated_at}"]
    if entered:
        lines.append("")
        lines.append("새로 진입")
        for item in entered:
            lines.append(f"- {item['name']} ({item['ticker']}){fmt_gap(item.get('gap'))}")
    if exited:
        lines.append("")
        lines.append("신저가 벗어남")
        for item in exited:
            lines.append(f"- {item['name']} ({item['ticker']}){fmt_gap(item.get('gap'))}")
    lines.append("")
    lines.append(PAGE)
    return "\n".join(lines)


def telegram_send(token: str, chat_id: str, text: str) -> None:
    payload = urllib.parse.urlencode(
        {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": "true",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=20) as res:
        body = json.loads(res.read().decode("utf-8"))
    if not body.get("ok"):
        raise RuntimeError(body.get("description") or "텔레그램 전송에 실패했습니다.")


def data_ready(updated_at: str, now: datetime) -> bool:
    return str(updated_at).startswith(now.date().isoformat())


def check_once() -> None:
    now = datetime.now()
    data = fetch_valuechain()
    current = snapshot(data)
    updated_at = data.get("updated_at") or now.strftime("%Y-%m-%d %H:%M")
    state = load_state()
    previous = state.get("lows") or {}

    if not state.get("seeded"):
        save_state(
            {
                "seeded": True,
                "updated_at": updated_at,
                "last_checked_date": now.date().isoformat(),
                "lows": current,
            }
        )
        log(f"현재 신저가 {len(current)}개를 기록했습니다. 이후 진입과 이탈만 알립니다.")
        return

    if not data_ready(updated_at, now):
        if now.hour < RETRY_UNTIL_HOUR:
            log(f"대시보드 배치가 아직 반영되지 않았습니다. 현재 자료 시각: {updated_at}")
            return
        log(f"오늘 배치 자료가 없어 마지막 자료로 확인합니다. 현재 자료 시각: {updated_at}")

    entered = []
    exited = []
    for ticker, info in current.items():
        if ticker not in previous:
            entered.append({"ticker": ticker, **info})
    for ticker, info in previous.items():
        if ticker not in current:
            # Use the latest company row if it still exists, otherwise the last saved gap.
            latest = next(
                (c for c in data.get("companies") or [] if str(c.get("ticker") or "") == ticker),
                None,
            )
            exited.append(
                {
                    "ticker": ticker,
                    "name": (latest or info).get("name") or ticker,
                    "gap": (latest or {}).get("low52_gap_pct", info.get("gap")),
                }
            )

    entered.sort(key=lambda item: item["name"])
    exited.sort(key=lambda item: item["name"])

    checked = {
        "seeded": True,
        "updated_at": updated_at,
        "last_checked_date": now.date().isoformat(),
        "lows": current,
    }

    if not entered and not exited:
        save_state(checked)
        log(f"신저가 변동 없음. 현재 {len(current)}개.")
        return

    env = load_env()
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = env.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        raise RuntimeError("telegram.env 에 봇 토큰과 채팅 ID가 필요합니다.")

    telegram_send(token, chat_id, build_message(entered, exited, updated_at))
    save_state(checked)
    log(f"신저가 알림 전송: 진입 {len(entered)}개, 이탈 {len(exited)}개")


def should_check_now(now: datetime, state: dict) -> bool:
    if state.get("last_checked_date") == now.date().isoformat():
        return False
    return now.hour >= CHECK_HOUR


def main() -> int:
    once = "--once" in sys.argv
    log(f"밸류체인 52주 신저가 감시 대기 중. 매일 {CHECK_HOUR:02d}:00 이후 확인합니다.")
    while True:
        try:
            now = datetime.now()
            state = load_state()
            if once or should_check_now(now, state):
                check_once()
        except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError, ValueError) as exc:
            log(f"확인 실패: {exc}")
        if once:
            return 0
        time.sleep(60)


if __name__ == "__main__":
    raise SystemExit(main())
