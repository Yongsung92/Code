"""
가상 계좌: 주문 접수 -> 다음 거래일 시가 체결 -> 평가. 네트워크를 쓰지 않는 순수 계산만 둔다.

체결 규칙: 주문을 낸 시각 이후 처음 열린 정규장의 시가로 체결한다. 판단할 때 본 가격으로는 살 수 없으므로
미래 정보를 쓰는 일이 없다. 모든 금액은 원화이며 미국 주식은 체결 시점 환율로 환산한다. 배당은 반영하지 않는다.
bars = {종목: [{"ts": 개장시각(초), "date", "open", "close", "volume"}, ...]} (시간순)
"""
import config


def new_account(m: dict, date: str) -> dict:
    return {"id": m["id"], "started": date, "start_cash": config.START_CASH, "cash": float(config.START_CASH),
            "positions": {}, "pending": [], "trades": [], "journal": [], "equity": []}


def fx_at(fx_bars: list, ts: float) -> float:
    """ts 시점까지 알려진 마지막 환율(없으면 가장 오래된 값)."""
    past = [b for b in fx_bars if b["ts"] <= ts]
    return (past[-1] if past else fx_bars[0])["close"]


def apply_splits(acc: dict, splits: dict, now_ts: float) -> None:
    """보유 중 액면분할ㆍ병합 반영. splits = {종목: [(ts, 비율)]}. 시세는 분할 뒤 기준으로 소급 수정돼 온다."""
    for sym, p in acc["positions"].items():
        if sym not in splits:
            continue  # 시세를 못 받은 종목은 다음 실행에서 다시 확인
        for ts, ratio in splits[sym]:
            if p["split_ts"] < ts <= now_ts and ratio > 0:
                p["qty"] *= ratio
                p["avg_price"] /= ratio
                p["last_price"] /= ratio
                print(f"  {p['name']} 주식 분할 반영 x{ratio:g}")
        p["split_ts"] = now_ts


def _record(acc: dict, o: dict, **kw) -> dict:
    t = {"symbol": o["symbol"], "name": o["name"], "market": o["market"], "side": o["side"],
         "ordered": o["date"], "reason": o["reason"], **kw}
    acc["trades"].append(t)
    return t


def fill_orders(acc: dict, bars: dict, fx_bars: list, now_ts: float, today: str) -> list:
    """대기 주문을 체결한다. 체결되거나 취소된 기록을 돌려준다."""
    ready, wait, done = [], [], []
    for o in acc["pending"]:
        bar = next((b for b in bars.get(o["symbol"], [])
                    if b["ts"] > o["ts"] and b["open"] and b["volume"]), None)
        if bar:
            ready.append((bar["ts"], o["side"] != "sell", o, bar))
        elif now_ts - o["ts"] > config.ORDER_EXPIRE_DAYS * 86400:
            done.append(_record(acc, o, date=today, status="취소", note="기간 안에 거래되지 않음"))
        else:
            wait.append(o)
    ready.sort(key=lambda x: x[:2])  # 시간순, 같은 시각이면 매도 먼저
    for ts, _, o, bar in ready:
        sym, mkt, price = o["symbol"], o["market"], bar["open"]
        rate = fx_at(fx_bars, ts) if mkt == "US" else 1.0
        pos = acc["positions"].get(sym)
        if o["side"] == "sell":
            qty = 0 if not pos else pos["qty"] if o["fraction"] >= 1 else int(pos["qty"] * o["fraction"])
            if not qty:
                done.append(_record(acc, o, date=bar["date"], status="취소", note="팔 수량 없음"))
                continue
            gross = qty * price * rate
            cost = gross * (config.FEE[mkt] + config.SELL_TAX[mkt])
            basis = pos["cost_krw"] * qty / pos["qty"]
            acc["cash"] += gross - cost
            pos["qty"] -= qty
            pos["cost_krw"] -= basis
            if pos["qty"] <= 0:
                del acc["positions"][sym]
            done.append(_record(acc, o, date=bar["date"], status="체결", qty=qty, price=price, amount=round(gross),
                                cost=round(cost), pnl=round(gross - cost - basis),
                                pnl_pct=round(((gross - cost) / basis - 1) * 100, 2)))
        else:
            fee = config.FEE[mkt]
            qty = int(min(o["amount"], acc["cash"] / (1 + fee)) / (price * rate))
            if qty < 1:
                done.append(_record(acc, o, date=bar["date"], status="취소", note="현금 부족 또는 1주 가격 미만"))
                continue
            gross = qty * price * rate
            acc["cash"] -= gross * (1 + fee)
            if pos is None:
                pos = acc["positions"][sym] = {"name": o["name"], "market": mkt, "qty": 0, "cost_krw": 0.0,
                                               "avg_price": 0.0, "last_price": price, "opened": bar["date"],
                                               "split_ts": now_ts}
            pos["avg_price"] = (pos["avg_price"] * pos["qty"] + price * qty) / (pos["qty"] + qty)
            pos["qty"] += qty
            pos["cost_krw"] += gross * (1 + fee)
            done.append(_record(acc, o, date=bar["date"], status="체결", qty=qty, price=price, amount=round(gross),
                                cost=round(gross * fee)))
    acc["pending"] = wait
    return done


def mark(acc: dict, prices: dict, fx: float, date: str) -> float:
    """최근 종가로 평가하고 그날의 평가액을 남긴다. 시세가 없는 종목은 직전 가격을 쓴다."""
    total = acc["cash"]
    for sym, p in acc["positions"].items():
        p["last_price"] = prices.get(sym) or p["last_price"]
        p["value_krw"] = round(p["qty"] * p["last_price"] * (fx if p["market"] == "US" else 1.0))
        p["pnl_pct"] = round((p["value_krw"] / p["cost_krw"] - 1) * 100, 2)
        total += p["value_krw"]
    for p in acc["positions"].values():
        p["weight"] = round(p["value_krw"] / total * 100, 2)
    acc["equity"] = [e for e in acc["equity"] if e[0] != date] + [[date, round(total)]]
    return total


def place_orders(acc: dict, m: dict, raw: list, stocks: dict, equity: float, ts: float, date: str) -> list:
    """판단 결과를 한도(종목 수ㆍ비중ㆍ주문 수ㆍ현금)에 맞게 걸러 대기 주문으로 넣는다.
    raw = [{"side": "buy"|"sell", "symbol", "weight"(매수, 총자산 대비 0~1) 또는 "fraction"(매도, 0~1), "reason"}]"""
    placed, busy = [], {o["symbol"] for o in acc["pending"]}
    slots = m["max_positions"] - len(set(acc["positions"]) | {o["symbol"] for o in acc["pending"] if o["side"] == "buy"})
    # 매도 대금은 체결 전이라 아직 없는 돈으로 본다
    cash = acc["cash"] - sum(o["amount"] for o in acc["pending"] if o["side"] == "buy")
    for r in sorted(raw, key=lambda x: x["side"] != "sell"):
        sym = r["symbol"]
        held = acc["positions"].get(sym)
        if len(placed) >= m["max_orders"] or sym in busy or (sym not in stocks and not held):
            continue
        base = {"symbol": sym, "name": (held or stocks.get(sym))["name"], "market": (held or stocks.get(sym))["market"],
                "side": r["side"], "ts": ts, "date": date, "reason": r["reason"]}
        if r["side"] == "sell":
            if not held:
                continue
            base["fraction"] = min(1.0, r["fraction"])
        else:
            room = m["max_weight"] * equity - (held["value_krw"] if held else 0)
            amount = min(r["weight"] * equity, room, cash)
            if amount < equity * 0.01 or (not held and slots <= 0):
                continue
            cash -= amount
            slots -= 0 if held else 1
            base["amount"] = round(amount)
        busy.add(sym)
        placed.append(base)
    acc["pending"].extend(placed)
    return placed
