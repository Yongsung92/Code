"""
유럽 상장사 실적: ESEF(유럽 단일 전자공시) 연차보고서의 iXBRL 태그를 filings.xbrl.org가 xBRL-JSON으로
공개한 것을 읽는다. 회사는 LEI(법인식별기호)로 찾는다(GLEIF). IFRS 표준 태그만 쓴다.
ESEF는 연차보고서만 대상이라 분기 열은 없다. 독일 등 일부 국가는 이 저장소에 올라오지 않는다.
"""
import datetime
import json
import os
import time

import requests

import intl_common

BASE = "https://filings.xbrl.org"
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache", "eu")
UA = {"User-Agent": "Mozilla/5.0"}
YEARS = 7
# 코드 -> LEIㆍYahoo 심볼 (companies.csv에는 이름ㆍ시장ㆍ코드만 있으므로)
KNOWN = {
    "BESI": {"lei": "7245007A1YFLI2GNYX06", "yahoo": "BESI.AS"},
    "ATS": {"lei": "529900EVOKN4LCCD9321", "yahoo": "ATS.VI"},
    "TPRO": {"lei": "8156007154CD8334D053", "yahoo": "TPRO.MI"},
    "ASML": {"lei": "724500Y6DUVHQD6OXN27", "yahoo": "ASML.AS"},
    "ASM": {"lei": "7245001I22ND6ZFHX623", "yahoo": "ASM.AS"},
    "IFX": {"lei": "TSI2PJM6EPETEQ4X1U25", "yahoo": "IFX.DE"},
    "SMHN": {"lei": "529900C3KRUTSYDK7N87", "yahoo": "SMHN.DE"},
    "LPK": {"lei": "529900BCQXUJL7J96G45", "yahoo": "LPK.DE"},
    "SU": {"lei": "969500A1YF1XUYYXS284", "yahoo": "SU.PA"},
    "MTRS": {"lei": "549300KYCB37YAVUV523", "yahoo": "MTRS.ST"},
}


def _get(url: str, cache_name: str = None):
    if cache_name:
        os.makedirs(CACHE, exist_ok=True)
        path = os.path.join(CACHE, cache_name)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return json.load(f)
    r = requests.get(url, headers=UA, timeout=60)
    r.raise_for_status()
    d = r.json()
    if cache_name:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f)
    time.sleep(0.3)
    return d


def lei_of(name: str) -> str:
    d = requests.get("https://api.gleif.org/api/v1/fuzzycompletions", params={"field": "entity.legalName", "q": name},
                     headers=UA, timeout=30).json()
    for x in d.get("data", []):
        lei = ((x.get("relationships") or {}).get("lei-records") or {}).get("data") or {}
        if lei.get("id"):
            return lei["id"]
    raise RuntimeError(f"LEI를 찾지 못함: {name}")


class Facts:
    """차원 없는 IFRS 사실만: {(concept, period): value}."""
    def __init__(self, doc: dict):
        self.d = {}
        for f in doc["facts"].values():
            dims = f["dimensions"]
            if set(dims) - {"concept", "entity", "period", "unit"}:
                continue
            c = dims["concept"]
            name = c.split(":")[-1]
            # 감가상각 조정은 회사 자체 태그로만 공시하는 곳이 있어(Schneider, ASM 2025) 접두어를 가리지 않는다
            if not c.startswith("ifrs-full:") and not name.startswith("AdjustmentsForDepreciation"):
                continue
            try:
                v = float(f["value"])
            except (TypeError, ValueError):
                continue
            self.d.setdefault((name, dims["period"]), v)

    def dur(self, start: str, end_excl: str, *concepts):
        p = f"{start}T00:00:00/{end_excl}T00:00:00"
        for c in concepts:
            if (c, p) in self.d:
                return self.d[(c, p)]
        return None

    def inst(self, day_excl: str, *concepts):
        p = f"{day_excl}T00:00:00"
        for c in concepts:
            if (c, p) in self.d:
                return self.d[(c, p)]
        return None

    def isum(self, day_excl, *concepts):
        vals = [self.inst(day_excl, c) for c in concepts]
        return sum(v for v in vals if v is not None)


def _dep_amort(D):
    """감가상각비 + 무형자산상각비: 합계 태그, 없으면 따로 공시한 값의 합. 없으면 None."""
    total = D("AdjustmentsForDepreciationAndAmortisationExpense",
              "AdjustmentsForDepreciationAndAmortisationExpenseAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss",
              "DepreciationAndAmortisationExpense",
              "AdjustmentsForDepreciationAndAmortisationExpenseAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLossExcludingOtherInvestments")
    if total:
        return abs(total)
    parts = [D("AdjustmentsForDepreciationExpense", "DepreciationExpense", "DepreciationPropertyPlantAndEquipment",
               "AdjustmentsForDepreciationOfPropertyPlantAndEquipment"),
             D("AdjustmentsForAmortisationExpense", "AmortisationExpense", "AmortisationIntangibleAssetsOtherThanGoodwill",
               "AdjustmentsForDepreciationOfIntangibleAssetsOtherThanGoodwill")]
    return sum(abs(x) for x in parts if x) or None


def values(F: Facts, start: str, end_excl: str) -> dict:
    D = lambda *c: F.dur(start, end_excl, *c)
    I = lambda *c: F.inst(end_excl, *c)
    S = lambda *c: F.isum(end_excl, *c)
    v = {
        "revenue": D("Revenue", "RevenueFromContractsWithCustomers"),
        "cogs": D("CostOfSales"),
        "gross_profit": D("GrossProfit"),
        "selling": D("SellingGeneralAndAdministrativeExpense", "SellingExpense", "DistributionCosts") or 0,
        "admin": D("AdministrativeExpense") or 0,
        "rnd": D("ResearchAndDevelopmentExpense") or 0,
        "op_income": D("ProfitLossFromOperatingActivities"),
        "fin_income": D("FinanceIncome") or 0,
        "fin_cost": abs(D("FinanceCosts") or 0),
        "equity_method": D("ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod") or 0,
        "pretax": D("ProfitLossBeforeTax"),
        "net_income": D("ProfitLoss"),
        "net_income_owner": D("ProfitLossAttributableToOwnersOfParent"),
        "nci_income": D("ProfitLossAttributableToNoncontrollingInterests") or 0,
        "cfo": D("CashFlowsFromUsedInOperatingActivities"),
        "capex_ppe": D("PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
                       "PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets"),
        "capex_intangible": D("PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities"),
        "ppe_disposal": D("ProceedsFromSalesOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"),
        "dep_amort": _dep_amort(D), "interest_expense": D("InterestExpense", "InterestExpenseOnBorrowings")
                            # 이자비용도 이자지급액도 공시하지 않으면(Schneider, Munters) 금융비용으로 대신
                            or (None if D("InterestPaidClassifiedAsOperatingActivities", "InterestPaidClassifiedAsFinancingActivities")
                                else D("FinanceCosts")),
        "interest_paid_op": D("InterestPaidClassifiedAsOperatingActivities"),
        "interest_paid_fin": D("InterestPaidClassifiedAsFinancingActivities"),
        "interest_recv_op": D("InterestReceivedClassifiedAsOperatingActivities"),
        "interest_recv_inv": D("InterestReceivedClassifiedAsInvestingActivities"),
        "borrow_in": (D("ProceedsFromBorrowingsClassifiedAsFinancingActivities") or 0)
                     + (D("ProceedsFromIssueOfBondsNotesAndDebentures") or 0) + (D("ProceedsFromNoncurrentBorrowings") or 0)
                     + (D("ProceedsFromCurrentBorrowings") or 0),
        "borrow_out": abs(D("RepaymentsOfBorrowingsClassifiedAsFinancingActivities") or 0)
                      + abs(D("RepaymentsOfBondsNotesAndDebentures") or 0) + abs(D("RepaymentsOfNoncurrentBorrowings") or 0)
                      + abs(D("RepaymentsOfCurrentBorrowings") or 0),
        "lease_repay": D("PaymentsOfLeaseLiabilitiesClassifiedAsFinancingActivities"),
        "cash": I("CashAndCashEquivalents") or 0,
        "st_financial": [("단기금융자산", S("ShorttermDepositsNotClassifiedAsCashEquivalents", "CurrentInvestments",
                                         "OtherCurrentFinancialAssets"))],
        "debt": [("단기차입금", S("ShorttermBorrowings")), ("유동성장기차입금", S("CurrentPortionOfLongtermBorrowings")),
                 ("장기차입금", S("LongtermBorrowings", "NoncurrentPortionOfNoncurrentBorrowings")),
                 ("사채", S("BondsIssued", "NoncurrentPortionOfNoncurrentBondsIssued", "CurrentPortionOfNoncurrentBondsIssued")),
                 ("차입금(구분 없음)", S("Borrowings") if not S("ShorttermBorrowings", "LongtermBorrowings",
                                                         "CurrentPortionOfLongtermBorrowings") else 0),
                 ("리스부채", S("CurrentLeaseLiabilities", "NoncurrentLeaseLiabilities") or S("LeaseLiabilities"))],
        "assets": I("Assets"),
        "equity_owner": I("EquityAttributableToOwnersOfParent", "Equity"),
        "wc_receivables": I("TradeAndOtherCurrentReceivables", "CurrentTradeReceivables") or 0,
        "wc_contract_assets": I("CurrentContractAssets") or 0,
        "wc_inventories": I("Inventories") or 0,
        "wc_other_ca": S("CurrentPrepayments", "OtherCurrentNonfinancialAssets"),
        "wc_payables": I("TradeAndOtherCurrentPayablesToTradeSuppliers", "TradeAndOtherCurrentPayables", "CurrentTradePayables") or 0,
        "wc_contract_liab": I("CurrentContractLiabilities",
                              "CurrentAccrualsAndCurrentDeferredIncomeIncludingCurrentContractLiabilities") or 0,
        "wc_other_cl": S("OtherCurrentPayables", "OtherCurrentLiabilities", "OtherCurrentNonfinancialLiabilities"),
        "shares": I("NumberOfSharesOutstanding") or D("WeightedAverageShares"),
    }
    if v["dep_amort"] and v["dep_amort"] < (v["revenue"] or 0) * 5e-4:
        v["dep_amort"] = None  # 단위를 천 배 작게 적은 태그 (AT&S 2020: 2.2억 유로를 22만 유로로)
    return v


def build_eu(company: dict) -> dict:
    lei = company.get("lei") or lei_of(company.get("legal_name") or company["name"])
    lst = _get(f"{BASE}/api/entities/{lei}/filings?page%5Bsize%5D=50")
    by_end = {}
    for f in lst.get("data", []):
        a = f["attributes"]
        if a.get("json_url"):
            by_end[a["period_end"]] = a  # 같은 기말 여러 건이면 마지막(정정본) 사용
    if not by_end:
        raise RuntimeError("filings.xbrl.org에 ESEF 보고서 없음")
    annual = []
    for end in sorted(by_end)[-YEARS:]:
        a = by_end[end]
        doc = _get(BASE + a["json_url"], f"{lei}_{end}.json")
        F = Facts(doc)
        e = datetime.date.fromisoformat(end)
        end_excl = (e + datetime.timedelta(days=1)).isoformat()
        start = e.replace(year=e.year - 1) + datetime.timedelta(days=1)
        prior_end_excl = start.isoformat()
        prior_start = (start.replace(year=start.year - 1)).isoformat()
        v = values(F, start.isoformat(), end_excl)
        pv = values(F, prior_start, prior_end_excl)
        ccy = next((f["dimensions"].get("unit", "").split(":")[-1] for f in doc["facts"].values()
                    if f["dimensions"].get("unit", "").startswith("iso4217:")), "EUR")
        label = str(e.year if e.month >= 7 else e.year - 1) if e.month != 12 else str(e.year)
        annual.append({"label": label, "end": end, "source": BASE + (a.get("viewer_url") or a["json_url"]),
                       "values": v, "prior_values": pv, "ccy": ccy})
        print(f"  {label} ({end}) 매출 {v['revenue'] or 0:,.0f}  영업이익 {v['op_income'] or 0:,.0f}  순이익 {v['net_income'] or 0:,.0f} {ccy}")
    ccy = annual[-1]["ccy"]
    return intl_common.assemble(
        company, market="EU", source="ESEF(filings.xbrl.org)", currency=ccy, unit=1_000_000,
        unit_label=f"백만 {'유로' if ccy == 'EUR' else ccy}", decimals=1, annual=annual, quarters=[],
        yahoo_symbol=company.get("yahoo"),
        notes=["출처: ESEF 연차보고서 iXBRL(IFRS 표준 태그, filings.xbrl.org). ESEF는 연차보고서만 공시 대상이라 분기 열 없음. "
               "발행주식수는 보고서의 발행주식수(없으면 가중평균주식수) 기준."])
