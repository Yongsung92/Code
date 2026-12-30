"""
대만 상장사 실적: 공개정보관측소(MOPS, mops.twse.com.tw) JSON API.
  t164sb04 손익계산서 / t164sb03 재무상태표 / t164sb05 현금흐름표 (연결, 단위 천 대만달러)
연간 = 각 연도 4분기(年度) 보고서, 분기 = 올해와 2025년 이후 지난 연도의 1~3분기 보고서.
손익계산서 분기 보고서의 첫 열은 그 분기 3개월 값, 현금흐름표는 연초 누적이다.
"""
import datetime
import json
import os
import re
import time

import requests

import fetch_financials as ff
import intl_common

API = "https://mops.twse.com.tw/mops/api/"
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache", "tw")
YEARS = 6
UNIT = 1000  # 천 대만달러


def _api(name: str, co: str, year: int, season: int) -> dict:
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, f"{name}_{co}_{year}_{season}.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    roc = year - 1911
    for attempt in range(5):  # 요청이 몰리면 JSON 대신 안내 페이지를 준다 -> 쉬었다 다시
        try:
            r = requests.post(API + name, json={"companyId": co, "dataType": "2", "year": str(roc),
                                                "season": str(season), "subsidiaryCompanyId": ""},
                              headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
            d = r.json()
            break
        except Exception:
            time.sleep(3 + attempt * 5)
    else:
        raise RuntimeError(f"MOPS {name} 응답 없음")
    res = d.get("result") if d.get("code") == 200 else None
    if res and res.get("reportList"):
        done = year < datetime.date.today().year or season < 4
        if done:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False)
    time.sleep(0.4)
    return res or {}


def _rows(res: dict, col: int = 1) -> dict:
    """{계정명(공백 제거): 금액(원)} — col은 금액 열 위치(1=첫 기간)."""
    out = {}
    for r in res.get("reportList") or []:
        name = re.sub(r"[\s　]", "", r[0])
        if len(r) > col:
            s = r[col].replace(",", "").strip()
            if re.fullmatch(r"-?\d+(\.\d+)?", s):
                out.setdefault(name, float(s) * UNIT)
    return out


def _pick(d: dict, *patterns, default=None):
    for p in patterns:
        for k, v in d.items():
            if re.fullmatch(p, k):
                return v
    return default


def _sum(d: dict, *patterns):
    tot, hit = 0, False
    for k, v in d.items():
        if any(re.fullmatch(p, k) for p in patterns):
            tot += v
            hit = True
    return tot if hit else 0


def income(d: dict) -> dict:
    v = {
        "revenue": _pick(d, r"營業收入合計", r"營業收入淨額", r"收入合計"),
        "cogs": _pick(d, r"營業成本合計", r"營業成本"),
        "gross_profit": _pick(d, r"營業毛利（毛損）淨額", r"營業毛利（毛損）"),
        "selling": _pick(d, r"推銷費用", default=0),
        "admin": _sum(d, r"管理費用", r"預期信用減損損失（利益）", r"預期信用減損（損失）利益"),
        "rnd": _pick(d, r"研究發展費用", default=0),
        "sga": _pick(d, r"營業費用合計"),
        "op_income": _pick(d, r"營業利益（損失）"),
        "fin_income": _pick(d, r"利息收入", default=0),
        "fin_cost": abs(_pick(d, r"財務成本淨額", r"財務成本", default=0)),
        "interest_expense": abs(_pick(d, r"財務成本淨額", r"財務成本", default=0)),
        "other_income": _sum(d, r"其他收入", r"其他利益及損失淨額"),
        "equity_method": _pick(d, r"採用權益法認列之關聯企業及合資損益之份額淨額", r"採用權益法認列之關聯企業及合資損益之份額", default=0),
        "pretax": _pick(d, r"稅前淨利（淨損）", r"繼續營業單位稅前淨利（淨損）"),
        "net_income": _pick(d, r"本期淨利（淨損）"),
        "net_income_owner": _pick(d, r"母公司業主（淨利∕損）", r"母公司業主（淨利/損）"),
        "nci_income": _pick(d, r"非控制權益（淨利∕損）", r"非控制權益（淨利/損）", default=0),
    }
    if v["other_income"] < 0:  # 기타손익이 순손실이면 비용으로 옮긴다
        v["other_expense"], v["other_income"] = -v["other_income"], 0
    return v


DEBT = [("단기차입금", (r"短期借款", r"應付短期票券")),
        ("유동성장기부채", (r"一年或一營業週期內到期長期負債", r"一年或一營業週期內到期長期借款", r"一年或一營業週期內到期應付公司債")),
        ("장기차입금", (r"長期借款",)), ("사채", (r"應付公司債",)),
        ("리스부채", (r"租賃負債－流動", r"租賃負債－非流動"))]


def balance(d: dict) -> dict:
    v = {
        "cash": _pick(d, r"現金及約當現金", default=0),
        "st_financial": [("단기금융자산", _sum(d, r"透過損益按公允價值衡量之金融資產－流動",
                                         r"透過其他綜合損益按公允價值衡量之金融資產－流動", r"按攤銷後成本衡量之金融資產－流動"))],
        "debt": [(n, _sum(d, *ps)) for n, ps in DEBT],
        "assets": _pick(d, r"資產總額", r"資產總計"),
        "equity_owner": _pick(d, r"歸屬於母公司業主之權益合計", r"權益總額"),
        "wc_receivables": _sum(d, r"應收票據淨額", r"應收帳款淨額", r"應收帳款－關係人淨額", r"應收票據－關係人淨額"),
        "wc_contract_assets": _pick(d, r"合約資產－流動", default=0),
        "wc_inventories": _pick(d, r"存貨", default=0),
        "wc_other_ca": _sum(d, r"其他流動資產", r"預付款項"),
        "wc_payables": _sum(d, r"應付票據", r"應付票據－關係人", r"應付帳款", r"應付帳款－關係人"),
        "wc_contract_liab": _pick(d, r"合約負債－流動", default=0),
        "wc_other_cl": _sum(d, r"其他應付款", r"其他應付款－關係人", r"其他流動負債"),
    }
    cap = _pick(d, r"普通股股本", r"股本合計")
    v["shares"] = cap / 10 if cap else None  # 액면 10 대만달러
    return v


def cashflow(res: dict) -> dict:
    """현금흐름표: 이자 지급/수취가 어느 활동 구간에 있는지로 영업/재무/투자를 나눈다."""
    v = {k: 0 for k in intl_common.CF_KEYS}
    v["cfo"] = None
    section = "op"
    for r in res.get("reportList") or []:
        name = re.sub(r"[\s　]", "", r[0])
        s = r[1].replace(",", "").strip() if len(r) > 1 else ""
        if name.startswith("投資活動之現金流量"):
            section = "inv"
        elif name.startswith("籌資活動之現金流量"):
            section = "fin"
        if not re.fullmatch(r"-?\d+(\.\d+)?", s):
            continue
        a = float(s) * UNIT
        if re.fullmatch(r"營業活動之淨現金流入（流出）", name):
            v["cfo"] = a
        elif name == "取得不動產、廠房及設備":
            v["capex_ppe"] += abs(a)
        elif section == "op" and re.fullmatch(r"(折舊|攤銷|折舊及攤銷|各項攤提)(費用)?", name):
            v["dep_amort"] += abs(a)
        elif name == "取得無形資產":
            v["capex_intangible"] += abs(a)
        elif name == "處分不動產、廠房及設備":
            v["ppe_disposal"] += abs(a)
        elif name == "支付之利息":
            v["interest_paid_fin" if section == "fin" else "interest_paid_op"] += abs(a)
        elif name == "收取之利息":
            v["interest_recv_inv" if section == "inv" else "interest_recv_op"] += abs(a)
        elif section == "fin" and re.search(r"租賃(本金)?償還|租賃負債本金償還", name):
            v["lease_repay"] += abs(a)
        elif section == "fin" and re.search(r"借款|公司債|短期票券", name):
            if re.search(r"減少|償還|贖回", name):
                v["borrow_out"] += abs(a)
            elif re.search(r"增加|舉借|發行", name):
                v["borrow_in"] += abs(a)
    return v


def _quarters(co: str, y: int) -> tuple:
    """(y년 1~3분기 목록, 3분기 누적 손익). 아직 공시 전인 분기에서 멈춘다."""
    quarters, ytd = [], {}
    for s in (1, 2, 3):
        is_, bs, cf = _api("t164sb04", co, y, s), _api("t164sb03", co, y, s), _api("t164sb05", co, y, s)
        if not is_.get("reportList"):
            break
        v = {**income(_rows(is_, 1)), **balance(_rows(bs, 1)), **cashflow(cf)}
        ytd = income(_rows(is_, 5))  # 2ㆍ3분기 보고서 열: 당기 3개월 | 전년 3개월 | 당기 누적 | 전년 누적 (금액ㆍ비율 두 칸씩)
        end = {1: "03-31", 2: "06-30", 3: "09-30"}[s]
        url = next((u["url"] for u in is_.get("urlList") or [] if "t164sb01" in u["url"]), "")
        quarters.append({"label": f"{s}Q{y % 100:02d}", "end": f"{y}-{end}", "source": url, "values": v, "cum": True})
        print(f"  {s}Q{y % 100:02d} 매출 {v['revenue'] or 0:,.0f}  영업이익 {v['op_income'] or 0:,.0f}")
    return quarters, ytd


def build_tw(company: dict) -> dict:
    co = company["code"]
    today = datetime.date.today()
    annual = []
    for y in range(today.year - YEARS, today.year):
        is_, bs, cf = _api("t164sb04", co, y, 4), _api("t164sb03", co, y, 4), _api("t164sb05", co, y, 4)
        if not is_.get("reportList"):
            continue
        v = {**income(_rows(is_, 1)), **balance(_rows(bs, 1)), **cashflow(cf)}
        prior_is, prior_bs = income(_rows(is_, 3)), balance(_rows(bs, 3))  # 같은 보고서의 전기 비교 수치
        url = next((u["url"] for u in is_.get("urlList") or [] if "t164sb01" in u["url"]), "")
        annual.append({"label": str(y), "end": f"{y}-12-31", "source": url, "values": v,
                       "prior_values": {**prior_is, **prior_bs}})
        if y >= ff.PAST_QUARTER_FROM:
            past_quarters, ytd = _quarters(co, y)
            if len(past_quarters) == 3:
                annual[-1].update(quarters=past_quarters, ytd=ytd, rest=f"4Q{y % 100:02d}")
        print(f"  {y} 매출 {v['revenue']:,.0f}  영업이익 {v['op_income'] or 0:,.0f}  순이익 {v['net_income'] or 0:,.0f}")
    quarters, _ = _quarters(co, today.year)
    if not annual:
        raise RuntimeError("MOPS 연간 재무제표 없음")
    suffix = co + ".TW"  # 장외(TPEx) 종목은 .TWO
    try:
        import edgar
        edgar.yahoo_daily(suffix, today.year)
    except Exception:
        suffix = co + ".TWO"
    return intl_common.assemble(
        company, market="TW", source="MOPS(대만 공개정보관측소)", currency="TWD", unit=100_000_000,
        unit_label="억 대만달러", decimals=1, annual=annual, quarters=quarters, yahoo_symbol=suffix,
        notes=["출처: 대만 공개정보관측소(MOPS) 연결 재무제표 (손익ㆍ재무상태ㆍ현금흐름). 기타손익(其他利益及損失)은 순액으로 표시."])
