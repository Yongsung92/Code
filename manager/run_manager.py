"""
가상 주식 매니저 배치: 실제 돈이나 증권 계좌 없이 가상 자금으로 매매하고 그 행동을 기록한다.

매일 한 번: 시세 수집 -> 어제 낸 주문을 그 뒤 처음 열린 장의 시가로 체결 -> 평가 -> 오늘의 판단과 주문.
매니저 구성ㆍ자금ㆍ판단 방식은 config.py에서 바꾼다. DECIDER가 "ai"일 때만 LLM을 호출한다(비용 발생).

출력: manager/manager.json (계좌 원장이자 대시보드 데이터. 직전 상태는 manager.json.bak)

사용법:
  python run_manager.py                  # 하루치 실행(같은 날 다시 돌리면 평가만 갱신하고 판단은 건너뜀)
  python run_manager.py --dry-run        # 저장하지 않고 결과만 출력
  python run_manager.py --print-prompt   # LLM 호출 없이 AI 판단에 보낼 프롬프트만 출력
"""
import argparse
import datetime
import json
import os
import shutil
import sys

import account
import config
import deciders
import market_data

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_PATH = os.path.join(BASE_DIR, "manager.json")
KST = datetime.timezone(datetime.timedelta(hours=9))
BENCHMARKS = [("kospi", "코스피", "%5EKS11", False), ("sp500", "S&P 500(원화 환산)", "%5EGSPC", True)]


def load_state() -> dict:
    if not os.path.exists(OUT_PATH):
        return {"managers": [], "retired": [], "benchmarks": {}}
    with open(OUT_PATH, encoding="utf-8") as f:
        return json.load(f)  # 깨진 파일이면 여기서 멈춘다(새 계좌로 덮어써 기록을 잃지 않게)


def save_state(state: dict) -> None:
    if os.path.exists(OUT_PATH):
        shutil.copy2(OUT_PATH, OUT_PATH + ".bak")
    tmp = OUT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, OUT_PATH)


def sync_accounts(state: dict, today: str) -> None:
    """config.MANAGERS와 계좌 목록을 맞춘다. 빠진 매니저의 기록은 retired로 옮긴다."""
    accs = {a["id"]: a for a in state["managers"] + state["retired"]}
    ids = [m["id"] for m in config.MANAGERS]
    state["managers"] = [accs.get(i) or account.new_account(m, today) for i, m in zip(ids, config.MANAGERS)]
    state["retired"] = [a for i, a in accs.items() if i not in ids]
    for a, m in zip(state["managers"], config.MANAGERS):
        a.update(name=m["name"], desc=m["desc"])


def run(now: datetime.datetime, dry_run: bool = False, print_prompt: bool = False) -> int:
    today, ts = now.strftime("%Y-%m-%d"), now.timestamp()
    state = load_state()
    sync_accounts(state, today)

    stocks = market_data.universe(config.MARKETS)
    for a in state["managers"]:  # 후보 목록에서 빠졌어도 보유ㆍ주문 중인 종목은 시세를 받는다
        for sym, p in [*a["positions"].items(), *((o["symbol"], o) for o in a["pending"])]:
            stocks.setdefault(sym, {"name": p["name"], "market": p["market"], "segment": "-", "fin_code": sym})
    fx_bars, _ = market_data.fetch_chart("USDKRW=X")
    fx = fx_bars[-1]["close"]
    bars, splits, failed = market_data.fetch_all(stocks)
    print(f"시세 {len(bars)}/{len(stocks)}종목, 환율 {fx:,.1f}원")
    if len(bars) < len(stocks) * 0.5:
        print("시세를 절반도 받지 못해 오늘은 매매하지 않습니다(실패).")
        return 1
    info = {}
    for sym, b in bars.items():
        info[sym] = {**stocks[sym], **market_data.features(b), **market_data.earnings(stocks[sym]["fin_code"])}
    # 오래 거래가 없는 종목은 새로 판단하지 않는다
    fresh = (now - datetime.timedelta(days=10)).strftime("%Y-%m-%d")
    active = {s: v for s, v in info.items() if v["date"] >= fresh}
    prices = {s: v["price"] for s, v in info.items()}
    news = market_data.news_text(stocks, today) if print_prompt or config.DECIDER == "ai" else ""

    for m, a in zip(config.MANAGERS, state["managers"]):
        account.apply_splits(a, splits, ts)
        for t in account.fill_orders(a, bars, fx_bars, ts, today):
            print(f"  [{m['name']}] {t['status']} {t['side']} {t['name']} {t.get('qty', '')}")
        equity = account.mark(a, prices, fx, today)
        if print_prompt:
            text = deciders.build_prompt(m, a, active, equity, news, today)
            print(f"--- {m['name']} 프롬프트 ({len(text):,}자) ---\n{text}")
            continue
        if any(j["date"] == today for j in a["journal"]):
            print(f"  [{m['name']}] 오늘 판단은 이미 끝나 평가만 갱신")
        else:
            decide = deciders.decide_ai if config.DECIDER == "ai" else deciders.decide_rule
            try:
                d = decide(m, a, active, equity=equity, news=news, date=today)
            except Exception as e:  # 한 명이 실패해도 나머지는 계속. 판단을 기록하지 않아 재실행하면 다시 시도한다
                print(f"  [{m['name']}] 판단 실패(보유 유지): {e}")
                continue
            placed = account.place_orders(a, m, d["orders"], active, equity, ts, today)
            a["journal"].append({"date": today, "comment": d["comment"], "by": d["by"], "orders": len(placed)})
        print(f"  [{m['name']}] 평가 {equity:,.0f}원 ({(equity / a['start_cash'] - 1) * 100:+.2f}%), "
              f"보유 {len(a['positions'])}종목, 대기 주문 {len(a['pending'])}건")
    if print_prompt:
        return 0

    for key, label, symbol, in_krw in BENCHMARKS:
        try:
            level = market_data.fetch_chart(symbol, 15)[0][-1]["close"] * (fx if in_krw else 1)
        except Exception as e:
            print(f"  {label} 지수 조회 실패: {e}")
            continue
        b = state["benchmarks"].setdefault(key, {"rows": []})
        b["label"] = label
        b["rows"] = [r for r in b["rows"] if r[0] != today] + [[today, round(level, 2)]]
    state.update(updated_at=now.strftime("%Y-%m-%d %H:%M"), fx=round(fx, 2), decider=config.DECIDER)
    if dry_run:
        print("저장하지 않음(--dry-run)")
        return 0
    save_state(state)
    print(f"가상 매니저 {len(state['managers'])}명 -> {OUT_PATH}")
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="저장하지 않고 결과만 출력")
    parser.add_argument("--print-prompt", action="store_true", help="LLM 호출 없이 AI용 프롬프트만 출력")
    args = parser.parse_args()
    return run(datetime.datetime.now(KST), args.dry_run, args.print_prompt)


if __name__ == "__main__":
    raise SystemExit(main())
