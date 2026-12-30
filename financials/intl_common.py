"""
미국 외 해외기업(대만 MOPS, 일본 EDINET, 유럽 ESEF 등) 공통 조립부.

나라별 어댑터는 기간마다 '평평한 값 사전'(통화 원단위)만 만들어 넘기고, 여기서
국내(DART)ㆍ미국(EDGAR) 실적 탭과 같은 figs 구조로 바꾼 뒤 fetch_financials의
valuation_table / build_tables로 같은 모양의 표를 만든다.

평평한 값 키 (없으면 None/0):
  손익: revenue cogs gross_profit selling admin rnd sga op_income fin_income fin_cost
        other_income other_expense equity_method pretax tax net_income net_income_owner nci_income
        interest_expense(이자비용만. 없으면 이자지급액으로 대신)
  현금흐름(기간 누적이면 cum=True로 넘기고 분기 차분은 여기서 한다):
        cfo capex_ppe capex_intangible ppe_disposal interest_paid_op interest_paid_fin
        interest_recv_op interest_recv_inv borrow_in borrow_out lease_repay
        dep_amort(감가상각비+무형자산상각비, 못 찾으면 None)
  재무상태(기말 잔액): cash st_financial(list[(이름, 금액)]) debt(list[(이름, 금액)]) assets equity_owner shares
        wc_receivables wc_contract_assets wc_inventories wc_other_ca wc_payables wc_contract_liab wc_other_cl
"""
import datetime

import edgar
import fetch_financials as ff

CF_KEYS = ("cfo", "capex_ppe", "capex_intangible", "ppe_disposal", "interest_paid_op", "interest_paid_fin",
           "interest_recv_op", "interest_recv_inv", "borrow_in", "borrow_out", "lease_repay", "dep_amort")


def _z(x):
    return x or 0


def to_figs(v: dict) -> dict:
    """평평한 값 -> fetch_financials가 쓰는 figs 한 기간."""
    f = {k: v.get(k) for k in ("revenue", "cogs", "gross_profit", "op_income", "pretax", "net_income")}
    if f["net_income"] is None and v.get("net_income_owner") is not None:  # 당기순이익 태그가 빠진 보고서 (ASM 2025)
        f["net_income"] = v["net_income_owner"] + _z(v.get("nci_income"))
    f["cogs"] = abs(_z(f["cogs"]))
    if f["gross_profit"] is None and f["revenue"] is not None:
        f["gross_profit"] = f["revenue"] - f["cogs"]
    for k in ("selling", "admin", "rnd"):
        f[k] = abs(_z(v.get(k)))
    f["sga"] = v.get("sga")
    if f["sga"] is None:
        s = f["selling"] + f["admin"] + f["rnd"]
        f["sga"] = s if s else (f["gross_profit"] - f["op_income"] if f["gross_profit"] is not None and f["op_income"] is not None else None)
    f["op_other_income"] = f["op_other_expense"] = 0
    for k in ("fin_income", "fin_cost", "other_income", "other_expense", "equity_method", "nci_income"):
        f[k] = _z(v.get(k))
    f["discontinued"] = _z(v.get("discontinued"))
    f["net_income_owner"] = v.get("net_income_owner") if v.get("net_income_owner") is not None else f["net_income"]
    tax = v.get("tax")
    if f["pretax"] is not None and f["net_income"] is not None:
        tax = f["pretax"] + f["discontinued"] - f["net_income"]
    f["tax"] = tax
    rate = tax / f["pretax"] if f["pretax"] and f["pretax"] > 0 and tax is not None else None
    ok = rate is not None and 0 <= rate <= 0.5
    f["tax_rate"], f["tax_rate_is_default"] = (rate if ok else ff.DEFAULT_TAX_RATE), not ok
    for k in CF_KEYS:
        f[k] = abs(_z(v.get(k))) if k != "cfo" else v.get("cfo")
    f["dep_amort"] = abs(v["dep_amort"]) if v.get("dep_amort") else None
    f["interest_expense"] = v.get("interest_expense")
    f["capex_combined"] = False
    f["bs_missing"] = v.get("assets") is None
    f["cash"] = _z(v.get("cash"))
    f["st_financial"] = [(n, a) for n, a in (v.get("st_financial") or []) if a]
    f["debt"] = [(n, a) for n, a in (v.get("debt") or []) if a]
    f["debt_src"] = {n: [n] for n, _ in f["debt"]}
    f["other_fin_liab"] = None
    f["wc"] = {
        "매출채권및기타채권": _z(v.get("wc_receivables")), "계약자산 (미청구공사)": _z(v.get("wc_contract_assets")),
        "재고자산": _z(v.get("wc_inventories")), "기타유동자산 (선급금 등)": _z(v.get("wc_other_ca")),
        "매입채무및기타채무": _z(v.get("wc_payables")), "계약부채 (초과청구공사·선수금)": _z(v.get("wc_contract_liab")),
        "기타유동부채": _z(v.get("wc_other_cl")),
    }
    f["equity_owner"] = v.get("equity_owner")
    f["shares"] = v.get("shares")
    return f


def assemble(company: dict, *, market: str, source: str, currency: str, unit: int, unit_label: str, decimals: int,
             annual: list, quarters: list, yahoo_symbol: str = None, segments: dict = None,
             segment_note: str = None, notes: list = None) -> dict:
    """annual / quarters: [{"label", "end"(YYYY-MM-DD), "source"(url), "values"(평평한 값), "cum"(현금흐름 누적 여부)}]
    지난 연도 분기를 함께 보이려면 annual 항목에 "quarters"(분기 목록)와 "ytd"(마지막 분기까지 누적 손익 값),
    나머지 기간 이름 "rest"("4Q25" 등)를 넣는다. 나머지 기간은 연간 - 누적으로 여기서 만든다.
    annual은 오래된 순. 각 annual 항목의 values에 직전 기말 잔액이 필요하면 "prior_values"를 넣는다(첫 해 재무지표용)."""
    keys, figs, columns = [], {}, []
    prev, qkeys, past = None, [], {}

    def add_column(label, source_url, parent):
        keys.append(label)
        qkeys.append(label)
        columns.append({"label": label, "basis": "연결", "source": source_url, "kind": "quarter",
                        **({"parent": parent} if parent else {})})
        if parent:
            past[label] = parent

    def add_quarters(items, parent=None):
        """한 회계연도의 분기 열을 붙이고 마지막 분기까지의 현금흐름 누적을 돌려준다."""
        prev_cum = None
        for q in items:
            f = to_figs(q["values"])
            if q.get("cum"):  # 연초 누적 현금흐름 -> 3개월 값
                cum = {k: f[k] for k in CF_KEYS}
                if prev_cum is not None:
                    for k in CF_KEYS:
                        f[k] = ff.quarter_value(k, cum, prev_cum) if cum[k] is not None else None
                prev_cum = cum
            f["_end"] = q["end"]
            figs[q["label"]] = f
            add_column(q["label"], q.get("source", ""), parent)
        return prev_cum

    for a in annual:
        f = to_figs(a["values"])
        pv = a.get("prior_values") or (prev and prev["values"]) or {}
        f["prior_equity"] = pv.get("equity_owner")
        f["prior_wc"] = to_figs(pv)["wc"] if pv.get("assets") is not None else None
        f["prior_revenue"] = pv.get("revenue") if pv.get("revenue") is not None else a["values"].get("prior_revenue")
        f["prior_net_income_owner"] = next((x for x in (pv.get("net_income_owner"), pv.get("net_income"),
                                                         a["values"].get("prior_net_income_owner")) if x is not None), None)
        f["prior_shares"] = pv.get("shares")
        f["_end"] = a["end"]
        figs[a["label"]] = f
        keys.append(a["label"])
        columns.append({"label": a["label"], "basis": "연결", "source": a.get("source", ""), "kind": "annual"})
        prev = a
        if a.get("quarters"):
            cum = add_quarters(a["quarters"], a["label"])
            k = a["rest"]
            figs[k] = ff.fourth_quarter(f, to_figs(a["ytd"]), cum)
            figs[k]["_end"] = a["end"]
            add_column(k, a.get("source", ""), a["label"])
    add_quarters(quarters)

    # 직전연도 말 주가ㆍ시가총액 (Yahoo 일봉, 현지 통화)
    market_cap, price_unit = None, currency
    if yahoo_symbol:
        try:
            first = datetime.date.fromisoformat(figs[keys[0]]["_end"])
            prices, pccy = edgar.yahoo_daily(yahoo_symbol, first.year - 1)
            price_unit = pccy or currency
            if not any(figs[k].get("shares") for k in keys):  # 보고서에 발행주식수가 없으면 현재 주식수로 근사
                yshares = edgar.yahoo_shares(yahoo_symbol)
                if yshares:
                    for k in keys:
                        figs[k]["shares"] = yshares
                        if k not in qkeys:
                            figs[k]["prior_shares"] = figs[k].get("prior_shares") or yshares
                    print(f"  발행주식수 공시 없음 -> Yahoo 현재 주식수 {yshares:,.0f}주로 근사")
            fx = None  # 주가 통화 != 보고 통화(홍콩 상장 중국 기업 등) -> 그날 환율로 환산
            if price_unit != currency:
                fx, _ = edgar.yahoo_daily(f"{price_unit}{currency}=X", first.year - 1)
            def conv(day, value):
                if fx is None:
                    return value
                _, rate = edgar._on_or_before(fx, day)
                return value * rate if rate else None
            for y in keys:
                if y in qkeys:
                    continue
                f = figs[y]
                fy_end = datetime.date.fromisoformat(f["_end"])
                prior_end = fy_end.replace(year=fy_end.year - 1)
                day, px = edgar._on_or_before(prices, prior_end)
                if day and f.get("prior_shares"):
                    f["prior_close"] = round(px, 4)
                    f["prior_close_date"] = day.isoformat()
                    f["prior_mcap"] = conv(day, px * f["prior_shares"])
            today = datetime.date.today()
            last_day = max((d for d in prices if d < today), default=None)
            shares_now = next((figs[k]["shares"] for k in reversed(keys) if figs[k].get("shares")), None)
            if last_day and shares_now:
                market_cap = {"value": conv(last_day, prices[last_day] * shares_now), "value_local": prices[last_day] * shares_now,
                              "currency": price_unit, "date": last_day.isoformat(),
                              "price": round(prices[last_day], 4), "shares": shares_now}
                print(f"  시가총액 {price_unit} {market_cap['value']:,.0f} ({last_day} 종가 {prices[last_day]} × {shares_now:,.0f}주)")
        except Exception as e:
            print(f"  주가 조회 실패 (시가총액 비움): {e}")

    tables = [ff.valuation_table(keys, figs, tuple(qkeys), price_unit)] + ff.build_tables(
        keys, figs, {}, tuple(qkeys), segments or {}, segment_note, past)
    tables = [t for t in tables if not t["title"].startswith("비용의 성격별")]
    for t in tables:
        for r in t["rows"]:
            r["values"] = [float(x) if isinstance(x, (int, float)) else x for x in r["values"]]
    base_notes = [
        f"금액 단위: {unit_label} ({currency}). 각 연도는 그 해 연차 재무제표의 당기 금액.",
        "분기 열은 3개월 값, 순현금ㆍ운전자본은 분기말 잔액. 분기 현금흐름은 누적 공시값에서 직전 분기 누적을 빼서 구함.",
        *([ff.PAST_QUARTER_NOTE] if past else []),
        "재무지표: 시가총액 = 직전연도 마지막 거래일 종가(Yahoo Finance) × 직전연도 말 발행주식수.",
        "운전자본 = (매출채권 + 계약자산 + 재고자산 + 기타유동자산) − (매입채무 + 계약부채 + 기타유동부채), 기말 잔액 기준.",
        *ff.FCF_NOTES,
        "비용의 성격별 분류(고정비/변동비) 표는 이 출처에서 만들지 않음.",
    ]
    return {
        "name": company["name"], "code": company["code"], "market": market, "source": source,
        "unit": unit, "unit_label": unit_label, "decimals": decimals, "currency": currency,
        "updated_at": datetime.date.today().isoformat(),
        "market_cap": market_cap, "columns": columns, "tables": tables, "notes": (notes or []) + base_notes,
    }
