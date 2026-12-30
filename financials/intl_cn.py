"""
중국 A주ㆍ홍콩 상장사 실적.
중국(상하이ㆍ선전)과 홍콩 거래소는 재무제표를 PDF로만 공시해 기계가 읽을 수 있는 공식 API가 없다.
그래서 공시를 표준 계정으로 정리해 공개하는 동방재부(Eastmoney) F10 데이터를 읽는다.
  - A주: emweb.securities.eastmoney.com PC_HSF10 손익(lrb)/재무상태(zcfzb)/현금흐름(xjllb), 보고기간별 누적값
  - 홍콩: datacenter.eastmoney.com RPT_HKF10_FN_INCOME/BALANCE/CASHFLOW_PC (항목별 세로 형식), 보고기간별 누적값
손익ㆍ현금흐름은 연초 누적이라 분기 열은 직전 보고기간을 빼서 구한다.
"""
import datetime
import json
import os
import time

import requests

import fetch_financials as ff
import intl_common

CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache", "cn")
UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://emweb.securities.eastmoney.com/"}
YEARS = 6


def _get(url: str, params: dict, cache_name: str, final: bool):
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, cache_name)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    for attempt in range(3):
        try:
            d = requests.get(url, params=params, headers=UA, timeout=30).json()
            break
        except Exception:
            time.sleep(2 + 3 * attempt)
    else:
        raise RuntimeError("Eastmoney 응답 없음")
    if final:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
    time.sleep(0.3)
    return d


def _periods():
    today = datetime.date.today()
    annual = [f"{y}-12-31" for y in range(today.year - YEARS, today.year)]
    interim = [f"{today.year}-{md}" for md in ("03-31", "06-30", "09-30") if datetime.date.fromisoformat(f"{today.year}-{md}") < today]
    return annual, interim


# ---------------------------------------------------------------- A주

def _a_prefix(code: str) -> str:
    return ("SH" if code.startswith(("6", "9")) else "SZ") + code


def _a_row(code: str, kind: str, date: str) -> dict:
    final = date[:4] != str(datetime.date.today().year) or date.endswith("09-30")
    d = _get(f"https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/{kind}",
             {"companyType": "4", "reportDateType": "0", "reportType": "1", "dates": date, "code": _a_prefix(code)},
             f"a_{kind}_{code}_{date}.json", final)
    rows = d.get("data") or []
    return rows[0] if rows else {}


def _n(d, *keys):
    tot, hit = 0.0, False
    for k in keys:
        v = d.get(k)
        if isinstance(v, (int, float)):
            tot += v
            hit = True
    return tot if hit else 0.0


def a_values(code: str, date: str) -> dict:
    i, b, c = _a_row(code, "lrbAjaxNew", date), _a_row(code, "zcfzbAjaxNew", date), _a_row(code, "xjllbAjaxNew", date)
    if not i:
        return {}
    rev, cogs = _n(i, "TOTAL_OPERATE_INCOME"), _n(i, "OPERATE_COST")
    selling, admin, rnd = _n(i, "SALE_EXPENSE"), _n(i, "MANAGE_EXPENSE", "OPERATE_TAX_ADD"), _n(i, "RESEARCH_EXPENSE")
    op = rev - cogs - selling - admin - rnd  # 국내 기준 영업이익(중국 '營業利潤'은 투자수익ㆍ손상 등을 포함)
    fin_in, fin_cost = _n(i, "FE_INTEREST_INCOME"), _n(i, "FE_INTEREST_EXPENSE")
    eq = _n(i, "INVEST_JOINT_INCOME")
    pretax = i.get("TOTAL_PROFIT")
    other = (pretax or 0) - op - fin_in + fin_cost - eq  # 나머지 영업외 손익(투자ㆍ공정가치ㆍ손상ㆍ보조금 등)
    v = {
        "revenue": rev, "cogs": cogs, "selling": selling, "admin": admin, "rnd": rnd, "op_income": op,
        "fin_income": fin_in, "fin_cost": fin_cost, "equity_method": eq,
        "other_income": max(other, 0), "other_expense": max(-other, 0),
        "pretax": pretax, "net_income": i.get("NETPROFIT"), "net_income_owner": i.get("PARENT_NETPROFIT"),
        "nci_income": _n(i, "MINORITY_INTEREST"),
        "cfo": c.get("NETCASH_OPERATE"), "capex_ppe": _n(c, "CONSTRUCT_LONG_ASSET"), "ppe_disposal": _n(c, "DISPOSAL_LONG_ASSET"),
        # 감가상각비는 현금흐름표 보충자료에만 있고 보충자료는 반기ㆍ연간에만 공시 (1Qㆍ3Q는 빈칸)
        "dep_amort": (_n(c, "FA_IR_DEPR") or _n(c, "OILGAS_BIOLOGY_DEPR"))  # 두 칸에 같은 값이 들어온다
                     + _n(c, "IA_AMORTIZE", "LPE_AMORTIZE", "USERIGHT_ASSET_AMORTIZE") or None,
        "interest_expense": fin_cost,
        "interest_paid_fin": fin_cost,  # 현금흐름표는 이자를 배당과 합쳐 공시 -> 손익 이자비용으로 근사
        "borrow_in": _n(c, "RECEIVE_LOAN_CASH", "ISSUE_BOND"), "borrow_out": _n(c, "PAY_DEBT_CASH"),
        "cash": _n(b, "MONETARYFUNDS"),
        "st_financial": [("단기금융자산", _n(b, "TRADE_FINASSET_NOTFVTPL", "TRADE_FINASSET"))],
        "debt": [("단기차입금", _n(b, "SHORT_LOAN")), ("유동성장기부채", _n(b, "NONCURRENT_LIAB_1YEAR")),
                 ("장기차입금", _n(b, "LONG_LOAN")), ("사채", _n(b, "BOND_PAYABLE")), ("리스부채", _n(b, "LEASE_LIAB"))],
        "assets": b.get("TOTAL_ASSETS"), "equity_owner": b.get("TOTAL_PARENT_EQUITY"),
        "wc_receivables": _n(b, "NOTE_ACCOUNTS_RECE", "FINANCE_RECE") or _n(b, "ACCOUNTS_RECE", "NOTE_RECE"),
        "wc_contract_assets": _n(b, "CONTRACT_ASSET"), "wc_inventories": _n(b, "INVENTORY"),
        "wc_other_ca": _n(b, "PREPAYMENT", "OTHER_CURRENT_ASSET"),
        "wc_payables": _n(b, "NOTE_ACCOUNTS_PAYABLE") or _n(b, "ACCOUNTS_PAYABLE", "NOTE_PAYABLE"),
        "wc_contract_liab": _n(b, "CONTRACT_LIAB", "ADVANCE_RECEIVABLES"),
        "wc_other_cl": _n(b, "TOTAL_OTHER_PAYABLE", "STAFF_SALARY_PAYABLE", "OTHER_CURRENT_LIAB"),
        "shares": b.get("SHARE_CAPITAL"),  # 액면 1위안
    }
    return v


# ---------------------------------------------------------------- 홍콩

def _hk_items(code: str, kind: str, date: str) -> dict:
    final = date[:4] != str(datetime.date.today().year) or date.endswith("09-30")
    sec = f"{int(code):05d}.HK"
    d = _get("https://datacenter.eastmoney.com/securities/api/data/v1/get",
             {"reportName": f"RPT_HKF10_FN_{kind}_PC", "columns": "ALL",
              "filter": f'(SECUCODE="{sec}")(REPORT_DATE=\'{date}\')', "pageSize": "500"},
             f"hk_{kind}_{code}_{date}.json", final)
    rows = ((d.get("result") or {}).get("data")) or []
    return {r["STD_ITEM_NAME"]: r["AMOUNT"] for r in rows if r.get("AMOUNT") is not None}


def _h(d, *names):
    vals = [d[n] for n in names if n in d]
    return sum(vals) if vals else 0.0


def hk_values(code: str, date: str) -> dict:
    i, b, c = _hk_items(code, "INCOME", date), _hk_items(code, "BALANCE", date), _hk_items(code, "CASHFLOW", date)
    if not i:
        return {}
    rev = i.get("营业额") or i.get("营运收入")
    v = {
        "revenue": rev, "cogs": _h(i, "销售成本", "营运支出"), "gross_profit": i.get("毛利"),
        "selling": _h(i, "销售及分销费用"), "admin": _h(i, "行政开支"), "rnd": _h(i, "研发费用"),
        "op_income": i.get("经营溢利"), "fin_income": _h(i, "利息收入"), "fin_cost": abs(_h(i, "融资成本")),
        "equity_method": _h(i, "应占联营公司溢利", "应占合营公司溢利"),
        "pretax": i.get("除税前溢利"), "net_income": i.get("除税后溢利"), "net_income_owner": i.get("股东应占溢利"),
        "nci_income": _h(i, "少数股东损益"),
        "cfo": c.get("经营业务现金净额"), "capex_ppe": _h(c, "购建固定资产"), "capex_intangible": _h(c, "购建无形资产及其他资产"),
        "ppe_disposal": _h(c, "处置固定资产"),
        "dep_amort": _h(c, "折旧及摊销", "加:折旧及摊销") or None, "interest_expense": abs(_h(i, "融资成本")),
        "interest_paid_op": _h(c, "已付利息(经营)"), "interest_paid_fin": _h(c, "已付利息(融资)"),
        "interest_recv_op": _h(c, "已收利息(经营)"), "interest_recv_inv": _h(c, "已收利息(投资)"),
        "borrow_in": _h(c, "新增借款", "发行债券"), "borrow_out": _h(c, "偿还借款", "赎回债券"),
        "lease_repay": _h(c, "偿还融资租赁", "租赁付款"),
        "cash": _h(b, "现金及等价物"),
        "st_financial": [("단기금융자산", _h(b, "短期存款", "指定以公允价值记账之金融资产(流动)"))],
        "debt": [("단기차입금", _h(b, "短期贷款")), ("장기차입금", _h(b, "长期贷款")),
                 ("사채(Notes)", _h(b, "应付票据", "应付票据(非流动)")),
                 ("리스부채", _h(b, "融资租赁负债(流动)", "融资租赁负债(非流动)", "租赁负债(流动)", "租赁负债(非流动)"))],
        "assets": b.get("总资产"), "equity_owner": b.get("股东权益"),
        "wc_receivables": _h(b, "应收帐款"), "wc_inventories": _h(b, "存货"),
        "wc_other_ca": _h(b, "预付款按金及其他应收款"),
        "wc_payables": _h(b, "应付帐款"), "wc_contract_liab": _h(b, "递延收入(流动)", "合同负债(流动)", "合同负债"),
        "wc_other_cl": _h(b, "其他应付款及应计费用"),
    }
    if v["revenue"] is None:
        return {}
    return v


# ---------------------------------------------------------------- 공통

IS_FLOW = ("revenue", "cogs", "gross_profit", "selling", "admin", "rnd", "op_income", "fin_income", "fin_cost",
           "equity_method", "other_income", "other_expense", "pretax", "net_income", "net_income_owner", "nci_income")


def _interim(get, code: str, dates: list) -> tuple:
    """(분기 목록, 마지막 보고기간까지 누적 값, 그 개월 수). 손익은 누적 -> 직전 보고기간을 빼서 그 기간 값으로."""
    quarters, prev, prev_m = [], None, 0
    for d in dates:
        v = get(code, d)
        if not v:
            continue
        m = int(d[5:7])
        cum = dict(v)
        if prev is not None:
            for k in IS_FLOW:
                if isinstance(v.get(k), (int, float)) and isinstance(prev.get(k), (int, float)):
                    v[k] = v[k] - prev[k]
            v["interest_expense"] = (v.get("interest_expense") or 0) - (prev.get("interest_expense") or 0)
        gap = m - prev_m
        label = (f"{m // 3}Q" if gap == 3 else f"{prev_m // 3 + 1}-{m // 3}Q" if prev is not None else "1H" if m == 6 else f"{m // 3}Q")
        quarters.append({"label": f"{label}{d[2:4]}", "end": d, "source": "", "values": v, "cum": True})
        prev, prev_m = cum, m
    return quarters, prev, prev_m


def build_cn(company: dict, hk: bool = False) -> dict:
    code = company["code"]
    get = hk_values if hk else a_values
    ann_dates, int_dates = _periods()
    annual = []
    first_prior = get(code, f"{int(ann_dates[0][:4]) - 1}-12-31")  # 첫 해 재무지표(직전 자본ㆍ매출)용
    for d in ann_dates:
        v = get(code, d)
        if not v:
            continue
        annual.append({"label": d[:4], "end": d, "source": "", "values": v,
                       **({"prior_values": first_prior} if not annual and first_prior else {})})
        if int(d[:4]) >= ff.PAST_QUARTER_FROM:
            past_quarters, ytd, m = _interim(get, code, [f"{d[:4]}-{md}" for md in ("03-31", "06-30", "09-30")])
            if m in (6, 9):  # 반기만 공시하면 1H + 2H
                rest = "4Q" if m == 9 else "2H" if len(past_quarters) == 1 else "3-4Q"
                annual[-1].update(quarters=past_quarters, ytd=ytd, rest=rest + d[2:4])
        print(f"  {d[:4]} 매출 {v['revenue'] or 0:,.0f}  영업이익 {v['op_income'] or 0:,.0f}  순이익 {v['net_income'] or 0:,.0f}")
    quarters, _, _ = _interim(get, code, int_dates)
    if not annual:
        raise RuntimeError("Eastmoney 연간 재무제표 없음")
    if hk:
        ysym, ccy = f"{int(code):04d}.HK", "CNY" if code in ("0700", "3690") else "HKD"
    else:
        ysym, ccy = f"{code}.{'SS' if code.startswith(('6', '9')) else 'SZ'}", "CNY"
    ccy_name = {"CNY": "위안", "HKD": "홍콩달러"}[ccy]
    src = "Eastmoney F10 (홍콩거래소 공시 정리)" if hk else "Eastmoney F10 (상하이ㆍ선전거래소 공시 정리)"
    note = ("출처: 동방재부(Eastmoney) F10 표준 재무제표 — 거래소 공시(PDF)를 표준 계정으로 정리한 데이터. "
            + ("A주 영업이익은 국내 기준(매출 − 매출원가 − 판관비ㆍ연구개발비ㆍ세금과공과)으로 다시 계산했고, 투자수익ㆍ공정가치ㆍ손상ㆍ보조금은 기타손익으로 분류. "
               "현금흐름표에 이자 지급이 배당과 합산돼 있어 이자지급액은 손익계산서 이자비용으로 근사. "
               if not hk else "")
            + "분기 열은 연초 누적 공시값에서 직전 보고기간을 뺀 값(반기만 공시하는 회사는 1H 열).")
    return intl_common.assemble(
        company, market="HK" if hk else "CN", source=src, currency=ccy, unit=100_000_000,
        unit_label=f"억 {ccy_name}", decimals=1, annual=annual, quarters=quarters, yahoo_symbol=ysym, notes=[note])
