#!/usr/bin/env python3
"""Send the dashboard morning digest to Telegram."""

from __future__ import annotations

import csv
import io
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / "telegram.env"
STATE_PATH = ROOT / "morning_digest_state.json"
DASHBOARD = "http://54.117.165.207"
PAGE = f"{DASHBOARD}/dashboard.html"
SEND_HOUR = 7
RETRY_UNTIL_HOUR = 12
TRADE_MIN_PCT = 2
ETFS = [
    ("KoAct 코스닥액티브", "etf/koact_holdings_timeseries.csv"),
    ("TIME 코스닥액티브", "etf/time_holdings_timeseries.csv"),
    ("ACE 라이프자산주주가치액티브", "etf/ace_life_holdings_timeseries.csv"),
    ("TIME 글로벌AI인공지능액티브", "etf/time_ai_holdings_timeseries.csv"),
    ("KoAct 글로벌친환경전력인프라액티브", "etf/koact_power_holdings_timeseries.csv"),
]
KIND_ORDER = {"편입": 0, "매수": 1, "매도": 2, "편출": 3}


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
        return {}
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def save_state(state: dict) -> None:
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def fetch(path: str) -> str:
    req = urllib.request.Request(
        f"{DASHBOARD}/{path.lstrip('/')}",
        headers={"User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache"},
    )
    with urllib.request.urlopen(req, timeout=30) as res:
        return res.read().decode("utf-8-sig", "replace")


def telegram_send(token: str, chat_id: str, text: str) -> None:
    data = urllib.parse.urlencode(
        {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": "true",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=20) as res:
        body = json.loads(res.read().decode("utf-8"))
    if not body.get("ok"):
        raise RuntimeError(body.get("description") or "텔레그램 전송에 실패했습니다.")


def split_message(text: str, limit: int = 3500) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        if current and len(current) + len(line) > limit:
            chunks.append(current.rstrip())
            current = line
        else:
            current += line
    if current.strip():
        chunks.append(current.rstrip())
    return chunks


def to_num(value) -> float | None:
    text = str(value or "").replace(",", "").strip()
    if text in {"", "-"}:
        return None
    return float(text)


def is_cash(row: dict) -> bool:
    code = str(row.get("COMPST_ISU_CD") or "")
    name = row.get("COMPST_ISU_NM") or ""
    return code.startswith("KRD") or code.startswith("CASH") or "현금" in name or "예금" in name


def share_of(row: dict | None) -> float | None:
    if not row:
        return None
    text = str(row.get("COMPST_ISU_CU1_SHRS") or "").strip()
    if text in {"", "-"}:
        return None
    return to_num(text)


def unit_price(rows: list[dict | None]) -> float | None:
    for row in rows:
        shares = share_of(row)
        if not row or not shares:
            continue
        amount = to_num(row.get("VALU_AMT")) or to_num(row.get("COMPST_AMT"))
        if amount:
            return amount / shares
    return None


def fmt_date(raw: str) -> str:
    return f"{raw[:4]}.{raw[4:6]}.{raw[6:]}"


def load_etf(path: str) -> tuple[dict[str, dict[str, dict]], list[str]]:
    by_date: dict[str, dict[str, dict]] = {}
    for row in csv.DictReader(io.StringIO(fetch(path))):
        by_date.setdefault(row["date"], {})[row["COMPST_ISU_NM"]] = row
    dates = []
    for date, rows in by_date.items():
        if any((not is_cash(row)) and share_of(row) is not None for row in rows.values()):
            dates.append(date)
    dates.sort()
    return by_date, dates


def trades_for(by_date: dict[str, dict[str, dict]], dates: list[str]) -> tuple[str, str, list[dict]]:
    prev_date, cur_date = dates[-2], dates[-1]
    prev, cur = by_date[prev_date], by_date[cur_date]
    trades = []
    for name in set(prev) | set(cur):
        before, after = prev.get(name), cur.get(name)
        if (before and is_cash(before)) or (after and is_cash(after)):
            continue
        if (before and share_of(before) is None) or (after and share_of(after) is None):
            continue
        s0 = share_of(before) or 0
        s1 = share_of(after) or 0
        if s0 == s1:
            continue
        pct = ((s1 - s0) / s0 * 100) if s0 else None
        if s0 and s1 and (abs(pct) < TRADE_MIN_PCT or abs(s1 - s0) <= 1):
            continue
        kind = "편입" if not s0 else "편출" if not s1 else "매수" if s1 > s0 else "매도"
        price = unit_price([after, before])
        trades.append(
            {
                "kind": kind,
                "name": name,
                "diff": s1 - s0,
                "amt": (s1 - s0) * price if price else None,
                "pct": pct,
            }
        )
    trades.sort(
        key=lambda item: (
            KIND_ORDER[item["kind"]],
            -abs(item["amt"] or 0),
            -abs(item["pct"] or 0),
        )
    )
    return prev_date, cur_date, trades


def news_message(news_date: str) -> str:
    summary = fetch(f"news/summary/daily_{news_date}.txt").strip()
    if not summary:
        raise RuntimeError(f"{news_date} 뉴스 요약이 비어 있습니다.")
    pretty = datetime.strptime(news_date, "%Y-%m-%d").strftime("%Y.%m.%d")
    return f"전날 산업 뉴스 요약 · {pretty}\n\n{summary}\n\n{PAGE}"


def etf_message() -> tuple[str, str]:
    blocks = []
    pair = ""
    traded = 0
    for name, path in ETFS:
        by_date, dates = load_etf(path)
        if len(dates) < 2:
            continue
        prev_date, cur_date, trades = trades_for(by_date, dates)
        pair = f"{fmt_date(prev_date)} → {fmt_date(cur_date)}"
        if not trades:
            continue
        traded += 1
        lines = [name]
        for trade in trades:
            if trade["kind"] == "편입" or trade["pct"] is None:
                rate = "신규"
            else:
                rate = f"{trade['pct']:+.1f}%"
            lines.append(f"{trade['kind']} {trade['name']} {rate}")
        blocks.append("\n".join(lines))
    if not blocks:
        text = f"ETF 전날 매매\n비교: {pair or '자료 없음'}\n전날 매매한 종목이 없습니다.\n\n{PAGE}"
    else:
        text = (
            f"ETF 전날 매매\n"
            f"비교: {pair}\n"
            f"PDF 구성은 전 거래일 매매 결과입니다.\n\n"
            + "\n\n".join(blocks)
            + f"\n\n{PAGE}"
        )
    return text, pair


def send_digest(force: bool = False) -> bool:
    env = load_env()
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = env.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        raise RuntimeError("telegram.env 에 봇 토큰과 채팅 ID가 필요합니다.")

    today = datetime.now().date()
    state = load_state()
    if not force and state.get("last_sent_date") == today.isoformat():
        log("오늘 아침 브리핑은 이미 보냈습니다.")
        return False

    news_date = (today - timedelta(days=1)).isoformat()
    news = news_message(news_date)
    etf, pair = etf_message()
    for chunk in split_message(news) + split_message(etf):
        telegram_send(token, chat_id, chunk)
    save_state(
        {
            "last_sent_date": today.isoformat(),
            "news_date": news_date,
            "etf_pair": pair,
            "sent_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
    )
    log(f"아침 브리핑 전송: 뉴스 {news_date}, ETF {pair}")
    return True


def should_send_now(now: datetime, state: dict) -> bool:
    if state.get("last_sent_date") == now.date().isoformat():
        return False
    return now.hour >= SEND_HOUR


def main() -> int:
    once = "--now" in sys.argv
    if once:
        send_digest(force=True)
        return 0

    log(f"아침 브리핑 대기 중. 매일 {SEND_HOUR:02d}:00 이후 전날 뉴스와 ETF 매매를 보냅니다.")
    while True:
        try:
            now = datetime.now()
            state = load_state()
            if should_send_now(now, state):
                try:
                    send_digest()
                except urllib.error.HTTPError as exc:
                    if exc.code == 404 and now.hour < RETRY_UNTIL_HOUR:
                        log("전날 뉴스 요약이 아직 없어 다시 기다립니다.")
                    else:
                        raise
        except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError, ValueError) as exc:
            log(f"아침 브리핑 실패: {exc}")
        time.sleep(60)


if __name__ == "__main__":
    raise SystemExit(main())
