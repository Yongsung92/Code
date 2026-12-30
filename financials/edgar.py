"""
"해외기업 실적" 탭: SEC EDGAR 공시로 국내기업 실적과 같은 표를 만든다 (fetch_financials.py가 호출).

  - 연간 수치: 각 연차보고서(20-F / 10-K)의 XBRL 인스턴스. 그 해 보고서의 당기 금액(as-reported)을 쓰고,
    가장 오래된 보고서 이전 연도는 그 보고서의 비교 수치로 채운다(재무상태표가 없는 해는 비움).
  - 비용의 성격별 분류: IFRS 기능별 비용 주석(매출원가/판매비/관리비/연구개발비의 Details 표)을 합친다.
  - 차입금: XBRL BorrowingsByNameAxis(차입처별) 값. 워런트·파생·주식인도 의무 같은 금융부채는 차입금이 아니라 참고 행으로 둔다.
  - 중간기(반기) 열: 분기 XBRL이 없는 외국 발행사(20-F 제출사)는 최신 6-K 실적 보도자료의 표를 읽는다.
  - 시가총액: Yahoo Finance 전일종가 × 발행주식수, 재무제표 통화로 환산.

지금은 IFRS 20-F 제출사(Schmid Group)로 검증했다. 미국 GAAP 10-K 기업을 추가하면 태그 매핑을 같이 확인할 것.
SEC 요청에는 개인정보가 아닌 일반 User-Agent를 쓴다.
"""
import datetime
import json
import os
import re
import time

import requests
from bs4 import BeautifulSoup
from lxml import etree

import fetch_financials as ff
import press_6k

SEC_HEADERS = {"User-Agent": "personal-dashboard research@example.com"}
YAHOO_HEADERS = {"User-Agent": "Mozilla/5.0"}
ANNUAL_FORMS = ("20-F", "10-K", "20-F/A", "10-K/A")
NS = {"x": "http://www.xbrl.org/2003/instance", "xbrldi": "http://xbrl.org/2006/xbrldi"}


# ---------------------------------------------------------------- SEC 호출 / 캐시

import threading
_sec_lock = threading.Lock()
_sec_last = [0.0]


def _sec_throttle():
    """여러 스레드가 동시에 불러도 SEC 요청은 전체 합쳐 초당 8회 이하로."""
    with _sec_lock:
        wait = _sec_last[0] + 0.125 - time.time()
        if wait > 0:
            time.sleep(wait)
        _sec_last[0] = time.time()


def sec_get(url: str, cache_name: str = None, binary=False):
    path = ff._cache_path(cache_name) if cache_name else None
    if path and os.path.exists(path):
        with open(path, "rb") as f:
            raw = f.read()
    else:
        for attempt in range(4):
            _sec_throttle()  # SEC 초당 10회 제한
            resp = requests.get(url, headers=SEC_HEADERS, timeout=120)
            if resp.status_code == 200:
                break
            if attempt == 3:
                resp.raise_for_status()
            time.sleep(2 ** attempt)
        raw = resp.content
        if path:
            with open(path, "wb") as f:
                f.write(raw)
    return raw if binary else raw.decode("utf-8", errors="replace")


_tickers = {}


def cik_of(ticker: str) -> int:
    if "d" not in _tickers:  # 1MB 남짓한 목록이라 실행마다 한 번만 받는다
        _tickers["d"] = json.loads(sec_get("https://www.sec.gov/files/company_tickers.json"))
    data = _tickers["d"]
    for v in data.values():
        if v["ticker"].upper() == ticker.upper():
            return int(v["cik_str"])
    raise RuntimeError(f"EDGAR에서 티커 {ticker}를 찾을 수 없습니다.")


def submissions(cik: int, since: str = None) -> list:
    """[{form, date, report_date, accession, primary, xbrl}] 최신순 (제출 목록은 매번 새로 받음).
    SEC는 최근 약 1,000건만 본 목록에 두고 나머지는 별도 파일로 나눈다. 임원 거래 신고가 많은 회사(MetaㆍAlphabet 등)는
    본 목록이 몇 년치뿐이라, since('YYYY-MM-DD')를 주면 그 날짜 이후가 다 나올 때까지 옛 목록도 읽는다."""
    s = json.loads(sec_get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json"))
    pages = [s["filings"]["recent"]]
    if since:
        pages += [json.loads(sec_get("https://data.sec.gov/submissions/" + p["name"]))
                  for p in s["filings"].get("files", []) if p["filingTo"] >= since]
    return [{"form": r["form"][i], "date": r["filingDate"][i], "report_date": r["reportDate"][i],
             "accession": r["accessionNumber"][i], "primary": r["primaryDocument"][i], "xbrl": r["isXBRL"][i]}
            for r in pages for i in range(len(r["form"]))]


def filing_index(cik: int, accession: str) -> list:
    n = accession.replace("-", "")
    data = json.loads(sec_get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{n}/index.json", f"edgar_{n}_index.json"))
    return [i["name"] for i in data["directory"]["item"]]


def filing_url(cik: int, accession: str, name: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{name}"


# ---------------------------------------------------------------- XBRL 인스턴스

class Filing:
    """연차보고서 하나의 XBRL 사실값. 기간 키: 시점 'YYYY-MM-DD', 기간 ('시작', '끝')."""

    def __init__(self, cik: int, f: dict):
        self.cik, self.accession, self.form = cik, f["accession"], f["form"]
        self.period_end = f["report_date"]
        self.url = filing_url(cik, f["accession"], f["primary"])
        names = filing_index(cik, f["accession"])
        inst = next((n for n in names if n.endswith("_htm.xml")), None) or next(
            n for n in names if n.endswith(".xml") and not re.search(r"_(cal|def|lab|pre)\.xml$|FilingSummary", n))
        acc = f["accession"].replace("-", "")
        root = etree.fromstring(sec_get(filing_url(cik, f["accession"], inst), f"edgar_{acc}_instance.xml", binary=True))
        ctx = {}
        for c in root.findall("x:context", NS):
            p = c.find("x:period", NS)
            inst_el = p.find("x:instant", NS)
            per = inst_el.text.strip() if inst_el is not None else (p.find("x:startDate", NS).text.strip(),
                                                                     p.find("x:endDate", NS).text.strip())
            dims = tuple((d.get("dimension").split(":")[-1], d.text.split(":")[-1])
                         for d in c.findall(".//xbrldi:explicitMember", NS))
            ctx[c.get("id")] = (per, dims)
        units = {}
        for u in root.findall("x:unit", NS):
            m = u.find(".//x:measure", NS)
            units[u.get("id")] = m.text.split(":")[-1] if m is not None else ""
        self.facts, self.dim_facts, self.currency = {}, {}, None
        # 20-F 일부(중국ㆍ대만 기업)는 같은 계정을 보고통화와 미국달러 편의환산으로 두 번 공시한다
        # -> 통화 단위가 가장 많이 쓰인 것(보고통화)만 남긴다
        from collections import Counter
        ccy_count = Counter(units.get(el.get("unitRef")) for el in root
                            if isinstance(el.tag, str) and el.get("unitRef") and re.fullmatch(r"[A-Z]{3}", units.get(el.get("unitRef")) or ""))
        main_ccy = ccy_count.most_common(1)[0][0] if ccy_count else None
        for el in root:
            if not isinstance(el.tag, str) or el.get("contextRef") is None:
                continue
            u = units.get(el.get("unitRef"), "")
            if main_ccy and re.fullmatch(r"[A-Z]{3}", u or "") and u != main_ccy:
                continue
            try:
                v = float(el.text)
            except (TypeError, ValueError):
                continue
            name = etree.QName(el).localname
            per, dims = ctx[el.get("contextRef")]
            if dims:
                self.dim_facts.setdefault(name, {}).setdefault(per, {})[dims] = v
            else:
                self.facts.setdefault(name, {})[per] = v
                if name in REVENUE_TAGS and not self.currency:
                    self.currency = units.get(el.get("unitRef"))
        self.reports = self._reports(names)

    def _reports(self, names) -> dict:
        """FilingSummary의 R페이지 {제목: 파일명}."""
        if "FilingSummary.xml" not in names:
            return {}
        acc = self.accession.replace("-", "")
        s = sec_get(filing_url(self.cik, self.accession, "FilingSummary.xml"), f"edgar_{acc}_summary.xml")
        return {m.group(2): m.group(1) for m in re.finditer(
            r"<HtmlFileName>(R\d+\.htm)</HtmlFileName>\s*<LongName>([^<]*)</LongName>", s)}

    def report_html(self, name: str) -> str:
        acc = self.accession.replace("-", "")
        return sec_get(filing_url(self.cik, self.accession, name), f"edgar_{acc}_{name}")


PERIOD_DAYS = {3: (80, 100), 6: (170, 195), 9: (260, 285), 12: (350, 380)}


def _period(per, end: str, months: int = 12) -> bool:
    """per가 end로 끝나는 months개월 기간인지."""
    if not isinstance(per, tuple) or per[1] != end:
        return False
    days = (datetime.date.fromisoformat(per[1]) - datetime.date.fromisoformat(per[0])).days
    lo, hi = PERIOD_DAYS[months]
    return lo <= days <= hi


def _annual_period(per, end: str) -> bool:
    return _period(per, end, 12)


class Facts:
    """한 회계연도(기말 end)의 값을 찾는다: 그 해 보고서 -> 이후 보고서 -> 이전 보고서 순.
    한 개념은 같은 보고서에서 처음 찾은 태그로 읽어(태그 우선순위는 보고서 안에서) 기준이 섞이지 않게 한다."""

    def __init__(self, filings: list, end: str, months: int = 12):
        self.months = months
        own = [f for f in filings if f.period_end == end]
        later = [f for f in filings if f.period_end > end]
        earlier = [f for f in filings if f.period_end < end][::-1]
        self.order, self.end = own + sorted(later, key=lambda f: f.period_end) + earlier, end

    def _lookup(self, tags, instant: bool, end: str = None, pattern=False):
        end = end or self.end
        for f in self.order:
            for tag in tags:
                names = [n for n in f.facts if re.match(tag, n)] if pattern else [tag]
                for n in names:
                    for per, v in f.facts.get(n, {}).items():
                        if (per == end) if instant else _period(per, end, self.months):
                            return v
        return None

    def dur(self, *tags, pattern=False):
        return self._lookup(tags, False, pattern=pattern)

    def inst(self, *tags, end=None):
        return self._lookup(tags, True, end)

    def prior_end(self) -> str:
        """직전 회계연도 말. 52/53주 회계연도(브로드컴·마벨 등)는 날짜가 해마다 달라서,
        이 해 1년 매출 기간의 시작일 전날로 잡는다."""
        for f in self.order:
            for tag in REVENUE_TAGS:
                for per in f.facts.get(tag, {}):
                    if _period(per, self.end, 12):
                        return (datetime.date.fromisoformat(per[0]) - datetime.timedelta(days=1)).isoformat()
        d = datetime.date.fromisoformat(self.end)
        try:
            return d.replace(year=d.year - 1).isoformat()
        except ValueError:  # 2/29
            return (d.replace(day=28, year=d.year - 1)).isoformat()

    def dims(self, tag: str, axis: str, end=None):
        """{멤버: 값} 첫 번째로 그 축 값이 있는 보고서 기준."""
        end = end or self.end
        for f in self.order:
            vals = f.dim_facts.get(tag, {}).get(end)
            if vals:
                out = {}
                for dims, v in vals.items():
                    if len(dims) == 1 and dims[0][0] == axis:
                        out[dims[0][1]] = v
                if out:
                    return out
        return {}


# ---------------------------------------------------------------- 비용의 성격별 분류 (기능별 주석 합산)

FUNCTION_NOTES = [  # (R페이지 제목 패턴, 기능, 손익계산서 태그)
    (r"cost of sales \(details\)|cost of (revenue|goods sold) \(details\)", "매출원가", ("CostOfSales", "CostOfRevenue")),
    (r"- selling( expenses)? \(details\)", "판매비", ("SellingExpense", "SellingAndMarketingExpense")),
    (r"- general administrati\w*( expenses)? \(details\)", "관리비", ("GeneralAndAdministrativeExpense",)),
    (r"- research and development( expenses)? \(details\)", "연구개발비", ("ResearchAndDevelopmentExpense",)),
]

# 영문 비용 항목 -> 한글 라벨 (fetch_financials.COST_RULES로 고정비/변동비가 갈리도록 키워드를 맞춘다)
NATURE_LABELS = [
    (r"material|raw|consumabl", "원재료·소모품비 (Material)"),
    (r"personnel|employee|wages|salar", "종업원급여 (Personnel)"),
    (r"depreciation|amorti", "감가상각비 (D&A)"),
    (r"commission", "판매수수료 (Sales commission)"),
    (r"freight|shipping|transport", "운반비 (Freight)"),
    (r"legal|consult", "지급수수료 – 법률·컨설팅 (Legal & consulting)"),
    (r"external administ|r&d related external|distribution related", "외부 용역비 (External administration)"),
    (r"advertis|marketing", "광고선전비 (Advertising)"),
    (r".", "기타비용 (Other)"),
]


def _nature_label(en: str) -> str:
    for pattern, label in NATURE_LABELS:
        if re.search(pattern, en, re.I):
            return label


def _amount(text: str):
    t = text.replace("€", "").replace("$", "").replace(",", "").strip()
    m = re.fullmatch(r"\(?\s*(-?\d+(?:\.\d+)?)\s*\)?", t)
    if not m:
        return None
    v = float(m.group(1))
    return -v if t.startswith("(") else v


def parse_function_note(html: str) -> dict:
    """R페이지 Details 표 -> {기말일: [(영문 항목, 금액)]}. 'Total ...' 행까지만 읽는다."""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", class_="report")
    if not table:
        return {}
    head = table.find("tr").get_text(" ", strip=True)
    scale = 1000 if "Thousand" in head else 1_000_000 if "Million" in head else 1
    dates = []
    for th in table.find_all("th"):
        m = re.search(r"([A-Z][a-z]{2})\.? (\d{1,2}), (\d{4})", th.get_text(" ", strip=True))
        if m:
            dates.append(datetime.datetime.strptime(" ".join(m.groups()), "%b %d %Y").date().isoformat())
    out = {d: [] for d in dates}
    for tr in table.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
        if len(cells) < 2 or not cells[0]:
            continue
        values = [_amount(c) for c in cells[1:1 + len(dates)]]
        if cells[0].lower().startswith("total"):
            break
        for d, v in zip(dates, values):
            if v is not None:
                out[d].append((cells[0], abs(v) * scale))
    return out


def expense_by_nature(filings: list, end: str):
    """[(한글 항목, 금액)] 또는 None. 기능별 주석(매출원가/판매비/관리비/연구개발비)을 합친다.
    기능마다 그 해 보고서부터 찾되, 주석 합계가 손익계산서 금액과 다르면(예: 자본화 전 총 연구개발비) 다음 보고서의 비교 수치를 쓴다."""
    F = Facts(filings, end)
    total, found = {}, 0
    for pattern, _, tags in FUNCTION_NOTES:
        expected = F.dur(*tags)
        chosen = None
        for f in F.order:
            page = next((r for title, r in f.reports.items() if re.search(pattern, title, re.I)), None)
            items = parse_function_note(f.report_html(page)).get(end) if page else None
            if not items:
                continue
            if chosen is None:
                chosen = items
            if expected is not None and abs(sum(v for _, v in items) - abs(expected)) <= 2000:
                chosen = items
                break
        if chosen:
            found += 1
            for en, v in chosen:
                label = _nature_label(en)
                total[label] = total.get(label, 0) + v
    return list(total.items()) if found else None


# ---------------------------------------------------------------- 연도별 수치

def _sum(*values):
    vals = [v for v in values if v is not None]
    return sum(vals) if vals else None


DEBT_NAMES = [  # BorrowingsByNameAxis 멤버 -> 한글
    (r"Bank", "은행 차입금"),
    (r"DebtFund", "부채펀드 차입금"),
    (r"Shareholder", "주주 차입금"),
    (r"RelatedPart", "기타 특수관계자 차입금"),
    (r"ThirdPart", "기타 제3자 차입금"),
    (r"Convertible|Note", "전환사채·노트"),
    (r"XjHarbour", "XJ Harbour 주식매입 부채"),
    (r"BlackForest", "Black Forest 텀론"),
]


def _debt_name(member: str) -> str:
    for pattern, label in DEBT_NAMES:
        if re.search(pattern, member):
            return label
    words = re.sub(r"Member$", "", member)
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", words)


CURRENT_DEBT = ("CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings",)  # IFRS (US-GAAP은 _us_debt)
NONCURRENT_DEBT = ("LongtermBorrowings", "NoncurrentPortionOfNoncurrentBorrowings")


# US-GAAP 차입 계정: (묶음, [합계 태그 우선 -> 없으면 세부 태그 합산])
US_DEBT = [
    ("단기차입금", [("ShortTermBorrowings",), ("CommercialPaper",), ("LinesOfCreditCurrent",)]),
    ("유동성장기차입금·사채", [("LongTermDebtCurrent", "DebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"),
                       ("ConvertibleNotesPayableCurrent", "ConvertibleDebtCurrent"), ("SeniorNotesCurrent",)]),
    ("장기차입금·사채", [("LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"), ("ConvertibleDebtNoncurrent", "ConvertibleNotesPayable",
                                                   "ConvertibleLongTermNotesPayable"),
                    ("SeniorLongTermNotes", "SeniorNotesNoncurrent", "LongTermNotesPayable"), ("LongTermLineOfCredit",)]),
]


def _us_debt(F: Facts):
    """US-GAAP 차입금. 한 보고서 안에서만 읽는다. LongTermDebtNoncurrent가 있으면 그 안에 전환사채·노트가 포함된 것으로 본다."""
    for f in F.order:
        def get(t):
            return f.facts.get(t, {}).get(F.end)
        items, src = [], {}
        for group, alternatives in US_DEBT:
            amt, used = 0, []
            for alt in alternatives:
                if group == "장기차입금·사채" and used and used[0] in ("LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"):
                    break  # 합계 계정이 있으면 세부 계정은 중복
                tag = next((t for t in alt if get(t) is not None), None)
                if tag:
                    amt += get(tag)
                    used.append(tag)
            if group == "장기차입금·사채" and not used and get("LongTermDebt") is not None:
                # 비유동 계정이 회사 고유 태그인 경우: LongTermDebt(유동분 포함 정의) − 유동성장기차입금
                cur = next((a for g, a in items if g == "유동성장기차입금·사채"), 0) if get("LongTermDebtCurrent") is not None else 0
                amt, used = get("LongTermDebt") - cur, ["LongTermDebt (− 유동분)"]
            if group == "유동성장기차입금·사채" and "DebtCurrent" in used:
                items = [(g, a) for g, a in items if g != "단기차입금"]  # DebtCurrent는 단기차입금 포함
                src.pop("단기차입금", None)
            if used:
                items.append((group, amt))
                src[group] = used
        if items:
            return items, src, sum(a for _, a in items)
    return None


def debt_items(F: Facts):
    """(차입 항목 [(이름, 금액)], 공시 계정 {이름: [설명]}, 차입금 합계). 리스부채 제외.
    한 보고서 안에서 차입처별(BorrowingsByNameAxis) 합계가 유동+비유동 차입금과 맞으면 차입처별로,
    아니면 유동/비유동 합계로 보여준다."""
    fallback = None
    for f in F.order:
        def total(tags):
            return next((f.facts[t][F.end] for t in tags if F.end in f.facts.get(t, {})), None)
        cur, nonc = total(CURRENT_DEBT), total(NONCURRENT_DEBT)
        if cur is None and nonc is None:
            continue
        tot = (cur or 0) + (nonc or 0)
        by_name = {}
        for tag in CURRENT_DEBT + NONCURRENT_DEBT:
            for dims, amt in f.dim_facts.get(tag, {}).get(F.end, {}).items():
                if len(dims) == 1 and dims[0][0] == "BorrowingsByNameAxis":
                    label = _debt_name(dims[0][1])
                    by_name[label] = by_name.get(label, 0) + amt
        if by_name and abs(sum(by_name.values()) - tot) <= max(abs(tot) * 0.001, 5000):  # 천 단위 반올림 차이 허용
            return list(by_name.items()), {k: ["XBRL 차입처별 공시"] for k in by_name}, tot
        if fallback is None:
            fallback = ([("단기차입금", cur or 0), ("장기차입금", nonc or 0)],
                        {"단기차입금": ["유동 차입금 (유동성장기차입금 포함)"], "장기차입금": ["비유동 차입금"]}, tot)
    if fallback:
        return fallback
    us = _us_debt(F)
    if us:
        return us
    # 차입금 태그가 없는 보고서: 금융부채 합계 (워런트가 따로 있으면 뺀다)
    cur, nonc = F.inst("CurrentFinancialLiabilities"), F.inst("NoncurrentFinancialLiabilities")
    nonc = (nonc or 0) - (F.inst("NoncurrentWarrantLiability") or 0)
    return ([("단기차입금", cur or 0), ("장기차입금", nonc)],
            {"단기차입금": ["유동 금융부채"], "장기차입금": ["비유동 금융부채"]}, (cur or 0) + nonc)


INTEREST_TAGS = ("InterestExpenseNonoperating", "InterestExpense", "InterestExpenseDebt")


def dep_amort(F: Facts):
    """감가상각비 + 무형자산상각비. 없으면 None. 합계 태그를 쓰되, 합계 태그에 유형자산 감가상각(또는 상각)만 넣은 회사
    (Nordson: DepreciationDepletionAndAmortization = 무형자산상각만)는 따로 공시한 둘의 합이 10% 넘게 크므로 그 합을 쓴다."""
    def largest(*tags):
        return max((abs(x) for x in map(F.dur, tags) if x), default=0)
    total = largest("DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet", "DepreciationAndAmortization",
                    "DepreciationAmortizationAndOther", "DepreciationAmortizationAndImpairment",  # MicrosoftㆍTesla
                    "AdjustmentsForDepreciationAndAmortisationExpense", "DepreciationAndAmortisationExpense")
    dep = largest("Depreciation", "AdjustmentsForDepreciationExpense", "DepreciationExpense")
    amort = largest("AmortizationOfIntangibleAssets", "AdjustmentForAmortization", "AdjustmentsForAmortisationExpense",
                    "AmortizationAndImpairmentOfIntangibleAssets", "Amortizationofintangibleandrightofuseassets")  # Broadcom 자체 태그
    # OtherDepreciationAndAmortization: 무형자산상각보다 크면 합계(AMD 2022~2023), 작으면 인수 무형자산상각을 뺀 나머지(AMD 2024~, Marvell)
    other = largest("OtherDepreciationAndAmortization")
    if other > amort:
        total = max(total, other)
    else:
        dep = max(dep, other)
    parts = dep + amort
    return (parts if parts > total * 1.1 else total) or None


PRESS_OPTIONAL = ("fin_income", "fin_cost", "equity_method", "nci_income")


def press_fourth_quarter(f: dict, annual: dict, ytd: dict) -> None:
    """보도자료와 연차보고서의 줄 구분이 달라 생기는 4분기 차분 오류를 고친다."""
    for key in ("fin_income", "fin_cost", "equity_method"):  # 보도자료에 없는 줄 -> 1년치가 4분기에 몰리지 않게 '기타'로
        if not ytd.get(key):
            f[key] = 0
    if min(f["fin_income"], f["fin_cost"]) < 0:  # Spotify: 연차보고서는 금융수익ㆍ비용을 상계해 적음
        f["fin_income"] = f["fin_cost"] = 0
    if ytd.get("sga_combined") and annual.get("selling") is not None and annual.get("admin") is not None:
        f["sga_combined"] = annual["selling"] + annual["admin"] - ytd["sga_combined"]  # Camtek


def _cost_by_product(F: Facts):
    """매출원가 합계 없이 제품ㆍ서비스별로만 공시한 회사: 한 보고서 안의 항목 합."""
    for f in F.order:
        for tag in ("CostOfRevenue", "CostOfGoodsAndServicesSold"):
            for per, vals in f.dim_facts.get(tag, {}).items():
                items = [v for dims, v in vals.items() if len(dims) == 1 and dims[0][0] == "ProductOrServiceAxis"]
                if len(items) >= 2 and _period(per, F.end, F.months):
                    return sum(items)
    return None


def year_figures(filings: list, end: str, months: int = 12) -> dict:
    F = Facts(filings, end, months)
    v = {}
    v["revenue"] = F.dur(*REVENUE_TAGS)
    if not v["revenue"]:  # 옛 매출 태그만 쓴 보고서 (Eaton 2016: Revenues는 0, 실제 매출은 SalesRevenueNet)
        v["revenue"] = F.dur("SalesRevenueNet") or v["revenue"]
    v["cogs"] = F.dur("CostOfSales", "CostOfRevenue", "CostOfGoodsAndServicesSold")
    if v["cogs"] is None:  # 감가상각을 뺀 매출원가만 공시(UberㆍDoorDashㆍCohu)하거나 제품/서비스로 나눠서만 공시(RevvityㆍNatera)
        v["cogs"] = F.dur("CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization")
    if v["cogs"] is None:
        v["cogs"] = _cost_by_product(F)
    v["gross_profit"] = F.dur("GrossProfit")
    if v["gross_profit"] is None and v["revenue"] is not None and v["cogs"] is not None:
        v["gross_profit"] = v["revenue"] - v["cogs"]
    v["op_income"] = F.dur("ProfitLossFromOperatingActivities", "OperatingIncomeLoss")
    v["net_income"] = F.dur("ProfitLoss", "NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic")
    v["net_income_owner"] = F.dur("ProfitLossAttributableToOwnersOfParent", "NetIncomeLoss",
                                  "NetIncomeLossAvailableToCommonStockholdersBasic")
    v["nci_income"] = F.dur("ProfitLossAttributableToNoncontrollingInterests",
                            "NetIncomeLossAttributableToNoncontrollingInterest") or 0
    if v["net_income"] is None and v["net_income_owner"] is not None:  # 지배주주순이익만 태그한 보고서 (Celestica 20-F)
        v["net_income"] = v["net_income_owner"] + v["nci_income"]
    if v["net_income_owner"] is None:
        v["net_income_owner"] = v["net_income"]
    v["selling"] = F.dur("SellingExpense", "SellingAndMarketingExpense", "SalesAndMarketingExpense")
    v["admin"] = F.dur("GeneralAndAdministrativeExpense")
    v["rnd"] = F.dur("ResearchAndDevelopmentExpense")
    sga = F.dur("SellingGeneralAndAdministrativeExpense")
    v["sga"] = _sum(v["selling"], v["admin"], v["rnd"]) if sga is None else _sum(sga, v["rnd"])
    if v["op_income"] is None and v["gross_profit"] is not None and v["sga"] is not None:
        # OperatingIncomeLoss 태그가 없는 회사(ETNㆍCOHRㆍKLAC 등)는 매출총이익 − 판관비ㆍR&D로 계산
        v["op_income"] = v["gross_profit"] - v["sga"]
    # US-GAAP 손익계산서는 판매비와 관리비를 한 줄(SG&A)로 공시하는 경우가 많다
    v["sga_combined"] = sga if sga is not None and v["selling"] is None and v["admin"] is None else None
    # 영업이익 안에 있는 기타 영업손익 (IFRS 기능별 손익계산서): 기타수익/기타비용/나머지
    v["op_other_income"] = F.dur("OtherIncome", "OtherOperatingIncome") or 0
    v["op_other_expense"] = F.dur("OtherExpenseByNature", "OtherOperatingExpense", "OtherExpense") or 0

    pretax = F.dur("ProfitLossBeforeTax",
                   "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                   "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
                   "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic")
    v["discontinued"] = F.dur("ProfitLossFromDiscontinuedOperations", "IncomeLossFromDiscontinuedOperationsNetOfTax") or 0
    if pretax is None and v["net_income"] is not None:  # 세전이익 태그가 없으면 순이익 + 법인세비용
        tax_exp = F.dur("IncomeTaxExpenseBenefit", "IncomeTaxExpenseContinuingOperations")
        if tax_exp is not None:
            pretax = v["net_income"] - v["discontinued"] + tax_exp
    tax = pretax + v["discontinued"] - v["net_income"] if pretax is not None and v["net_income"] is not None else None
    v["pretax"], v["tax"] = pretax, tax
    v["fin_income"] = F.dur("FinanceIncome", "InvestmentIncomeInterest", "InvestmentIncomeInterestAndDividend",
                            "InterestIncomeOther", "InterestAndOtherIncome") or 0
    v["fin_cost"] = abs(F.dur("FinanceCosts", "InterestExpenseNonoperating", "InterestExpense", "InterestExpenseDebt") or 0)
    v["other_income"] = v["other_expense"] = 0  # 영업 밖 기타손익은 브리지의 '기타'(세전이익과 차이)로 잡힌다
    v["equity_method"] = F.dur("ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod",
                               "ShareOfProfitLossOfJointVenturesAccountedForUsingEquityMethod",
                               "IncomeLossFromEquityMethodInvestments") or 0
    statutory = F.dur("ApplicableTaxRate")
    v["default_tax_rate"] = statutory if statutory and 0 < statutory < 0.5 else 0.21
    rate = tax / pretax if pretax and tax is not None and pretax > 0 else None
    ok = rate is not None and 0 <= rate <= 0.5
    v["tax_rate"], v["tax_rate_is_default"] = (rate if ok else v["default_tax_rate"]), not ok

    # 현금흐름표
    v["cfo"] = F.dur("CashFlowsFromUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivities",
                     "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations")
    # Amazon은 'PaymentsToAcquireProductiveAssets'(유형자산·내부사용 소프트웨어 취득)로 공시
    ppe = F.dur("PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", "PaymentsToAcquirePropertyPlantAndEquipment",
                "PaymentsToAcquireProductiveAssets", "PaymentsToAcquireLandUseRightsPropertyAndEquipment")  # 알리바바: 토지사용권 포함
    intangible = F.dur("PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities", "PaymentsToAcquireIntangibleAssets")
    combined = F.dur("PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets")
    v["capex_combined"] = ppe is None and intangible is None and combined is not None
    v["capex_ppe"] = abs(combined if v["capex_combined"] else ppe or 0)
    v["capex_intangible"] = abs(intangible or 0)
    v["ppe_disposal"] = abs(F.dur(r"ProceedsFrom(Sales?|Disposals?)Of(PropertyPlantAndEquipment)", pattern=True)
                            or F.dur("ProceedsFromPropertyPlantAndEquipmentSalesAndIncentives") or 0)  # Amazon: 매각·인센티브
    paid = F.dur("InterestPaidClassifiedAsOperatingActivities", "InterestPaidNet", "InterestPaid", "InterestPaidCapitalized")
    if paid is None:  # Amazon: 이자지급을 장기부채·금융리스·금융채무로 나눠 공시 (US-GAAP에선 모두 영업CF)
        paid = _sum(F.dur("InterestPaidOnLongTermDebt"), F.dur("FinanceLeaseInterestPaymentOnLiability"),
                    F.dur("InterestPaidFinancingObligations"))
    v["interest_paid_op"] = abs(paid or 0)
    v["interest_paid_fin"] = abs(F.dur("InterestPaidClassifiedAsFinancingActivities") or 0)
    v["interest_recv_op"] = abs(F.dur("InterestReceivedClassifiedAsOperatingActivities") or 0)
    v["interest_recv_inv"] = abs(F.dur("InterestReceivedClassifiedAsInvestingActivities") or 0)
    v["borrow_in"] = abs(_sum(F.dur("ProceedsFromBorrowingsClassifiedAsFinancingActivities", "ProceedsFromIssuanceOfLongTermDebt",
                                    "ProceedsFromIssuanceOfDebt", "ProceedsFromConvertibleDebt", "ProceedsFromIssuanceOfSeniorLongTermDebt"),
                             F.dur("ProceedsFromShortTermDebt", "ProceedsFromBankDebt", "ProceedsFromLinesOfCredit")) or 0)
    v["borrow_out"] = abs(_sum(F.dur("RepaymentsOfBorrowingsClassifiedAsFinancingActivities", "RepaymentsOfLongTermDebt",
                                     "RepaymentsOfDebt", "RepaymentsOfConvertibleDebt", "RepaymentsOfSeniorDebt"),
                              F.dur("RepaymentsOfShortTermDebt", "RepaymentsOfBankDebt", "RepaymentsOfLinesOfCredit")) or 0)
    v["lease_repay"] = abs(F.dur("PaymentsOfLeaseLiabilitiesClassifiedAsFinancingActivities", "FinanceLeasePrincipalPayments",
                                 "RepaymentsOfLongTermCapitalLeaseObligations") or 0)

    v["dep_amort"] = dep_amort(F)
    v["interest_expense"] = v["fin_cost"] if F.dur("FinanceCosts") is None else F.dur(*INTEREST_TAGS)  # IFRS 금융비용엔 환차손 등이 섞임

    # 재무상태표 (그 해 기말 잔액이 없으면 운전자본·순현금 열을 비운다)
    v["bs_missing"] = F.inst("Assets") is None
    v["cash"] = F.inst("CashAndCashEquivalents", "CashAndCashEquivalentsAtCarryingValue",
                       "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "Cash") or 0
    st = F.inst("ShortTermInvestments", "CurrentInvestments", "MarketableSecuritiesCurrent",
                "ShorttermDepositsNotClassifiedAsCashEquivalents", "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
                "ShortTermBankDepositsAtCarryingValue", "OtherShortTermInvestments")
    v["st_financial"] = [("단기금융자산", st)] if st else []

    v["debt"], v["debt_src"], debt_total = debt_items(F)
    lease = F.inst("LeaseLiabilities")
    if lease is None:
        lease = _sum(F.inst("CurrentLeaseLiabilities"), F.inst("NoncurrentLeaseLiabilities"))
    if lease is None:  # US-GAAP: 운용리스 + 금융리스 부채
        lease = _sum(F.inst("OperatingLeaseLiabilityCurrent"), F.inst("OperatingLeaseLiabilityNoncurrent"),
                     F.inst("FinanceLeaseLiabilityCurrent"), F.inst("FinanceLeaseLiabilityNoncurrent"))
        if lease is None:
            lease = _sum(F.inst("OperatingLeaseLiability"), F.inst("FinanceLeaseLiability"))
    if lease:
        v["debt"].append(("리스부채", lease))
        v["debt_src"]["리스부채"] = ["유동·비유동 리스부채"]
    fin_liab = _sum(F.inst("CurrentFinancialLiabilities"), F.inst("NoncurrentFinancialLiabilities"))
    v["other_fin_liab"] = max(fin_liab - debt_total, 0) if fin_liab is not None else None

    receivables = F.inst("TradeAndOtherCurrentReceivables", "AccountsReceivableNetCurrent") or 0
    # 주주 대여금 같은 기타채권은 영업자산이 아니므로 뺀다
    receivables -= (F.inst("OtherCurrentReceivables") or 0) + (F.inst("CurrentReceivablesDueFromShareholder") or 0)
    v["wc"] = {
        "매출채권및기타채권": receivables,
        "계약자산 (미청구공사)": F.inst("CurrentContractAssets", "ContractWithCustomerAssetNetCurrent") or 0,
        "재고자산": F.inst("Inventories", "InventoryNet") or 0,
        "기타유동자산 (선급금 등)": F.inst("OtherCurrentNonfinancialAssets", "OtherCurrentAssets", "PrepaidExpenseAndOtherAssetsCurrent",
                                       "PrepaidExpenseCurrent", "OtherAssetsCurrent") or 0,
        "매입채무및기타채무": F.inst("TradeAndOtherCurrentPayables", "AccountsPayableCurrent", "AccountsPayableTradeCurrent",
                                 "AccountsPayableAndAccruedLiabilitiesCurrent") or 0,
        "계약부채 (초과청구공사·선수금)": F.inst("CurrentContractLiabilities", "ContractWithCustomerLiabilityCurrent") or 0,
        "기타유동부채": (F.inst("OtherCurrentLiabilities", "OtherCurrentNonfinancialLiabilities", "AccruedLiabilitiesCurrent",
                             "OtherLiabilitiesCurrent") or 0) if F.inst("AccountsPayableAndAccruedLiabilitiesCurrent") is None
                     else (F.inst("OtherLiabilitiesCurrent", "OtherCurrentLiabilities") or 0),
    }

    # 재무지표용 직전연도 값 (그 해 보고서의 비교 수치)
    P = Facts(filings, end)
    pe = P.prior_end()
    v["prior_equity"] = P.inst("EquityAttributableToOwnersOfParent", "StockholdersEquity",
                                 "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", end=pe)
    prior = Facts([f for f in filings if f.period_end >= end] or filings, pe)
    v["prior_revenue"] = prior.dur(*REVENUE_TAGS)
    v["prior_net_income_owner"] = prior.dur("ProfitLossAttributableToOwnersOfParent", "NetIncomeLoss")
    # 발행주식수는 그 시점 보고서(직전연도 연차보고서) 기준: 이후 보고서는 액면분할을 소급해 바꿔 적기 때문에
    # 수정 전 실제 주가와 곱하면 시가총액이 틀어진다 (브로드컴 2024년 10:1 분할)
    S = Facts(filings, pe)
    v["prior_shares"] = S.inst("NumberOfSharesOutstanding", "CommonStockSharesOutstanding", end=pe)
    if v["prior_shares"] is None:  # 보통주가 클래스(A/B)별로만 공시된 경우 합산
        by_class = S.dims("CommonStockSharesOutstanding", "StatementClassOfStockAxis", end=pe)
        v["prior_shares"] = sum(by_class.values()) if by_class else S.inst("EntityCommonStockSharesOutstanding", end=pe)
    return v


# ---------------------------------------------------------------- 중간기 (6-K 실적 보도자료)

INTERIM_LABELS = {  # 키: 정규식 (보도자료 표의 영문 행 이름)
    "revenue": r"^revenues?$", "cogs": r"^cost of (sales|revenue)", "gross_profit": r"^gross profit",
    "selling": r"^selling", "admin": r"^general admin", "rnd": r"^research and dev",
    "op_other_income": r"^other (operating )?income", "op_other_expense": r"^other (operating )?expenses?",
    "op_income": r"^operating (profit|income|result)", "fin_result": r"^financial result", "pretax": r"^income .*before income tax",
    "net_income": r"^net income", "tax_line": r"^income tax",
    "inventories": r"^inventories", "receivables": r"^trade receivables", "other_ca": r"^other current assets",
    "cash": r"^cash and cash equivalents$", "equity_owner": r"^equity attributable to owners",
    "fin_liab_nc": r"^non-current financial liabilities", "fin_liab_c": r"^current financial liabilities",
    "lease_nc": r"^non-current lease", "lease_c": r"^current lease", "contract_liab": r"^current contract liabilities",
    "payables": r"^trade payables", "other_cl": r"^other current liabilities", "assets": r"^total assets",
    "cfo": r"^cash (provided by )?\(?used in\)? ?(provided by )?operating|^cash provided by \(used in\) operating",
    "capex": r"^purchases? of intangible assets and property|^purchases? of property", "borrow_in": r"^proceeds from debt",
    "borrow_out": r"^payments? for debt|^repayments? of", "lease_repay": r"^payments? of lease", "interest_paid": r"^interest paid",
    "interest_recv": r"^interest received", "dep_amort": r"^depreciation",
}


def _interim_tables(html: str):
    """보도자료의 표에서 (행 이름 -> 첫 번째 숫자 = 당기 값). 기간 문구도 함께 돌려준다."""
    soup = BeautifulSoup(html, "html.parser")
    values, scale = {}, 1000
    for tb in soup.find_all("table"):
        text = tb.get_text(" ", strip=True)
        if "in € thousand" not in text and "in $ thousand" not in text and "in thousand" not in text.lower():
            continue
        for tr in tb.find_all("tr"):
            cells = [c.get_text(" ", strip=True).replace("​", "") for c in tr.find_all(["td", "th"])]
            cells = [c for c in cells if c and c not in ("€", "$", ")", "%")]
            if len(cells) < 2:
                continue
            label = re.sub(r"\s+\d$", "", cells[0]).strip().lower()  # 각주 번호 제거
            num = _amount(cells[1]) if cells[1] != "-" else 0.0
            if num is None:
                continue
            for key, pattern in INTERIM_LABELS.items():
                if key not in values and re.search(pattern, label):
                    values[key] = num * scale
                    break
    return values


def latest_interim(cik: int, subs: list, last_annual_end: str):
    """마지막 연차보고서 이후 6-K 실적 보도자료 중 가장 최근의 반기/9개월 실적. 없으면 None."""
    after = datetime.date.fromisoformat(last_annual_end)
    for f in subs:  # 최신순
        if f["form"] != "6-K" or f["date"] <= last_annual_end:
            continue
        for name in filing_index(cik, f["accession"]):
            if not re.search(r"ex-?99", name, re.I) or not name.endswith(".htm"):
                continue
            acc = f["accession"].replace("-", "")
            html = sec_get(filing_url(cik, f["accession"], name), f"edgar_{acc}_{name}")
            text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
            m = re.search(r"(six|nine) months ended (\w+ \d{1,2}, \d{4})", text)
            if not m:
                continue
            end = datetime.datetime.strptime(m.group(2), "%B %d, %Y").date()
            if end <= after:
                continue
            vals = _interim_tables(html)
            if "revenue" in vals and "cfo" in vals:
                half = "1H" if m.group(1) == "six" else "9M"
                return {"label": f"{half}{end.year % 100:02d}", "end": end.isoformat(), "values": vals,
                        "url": filing_url(cik, f["accession"], name), "months": 6 if half == "1H" else 9}
    return None


# ---------------------------------------------------------------- 사업부문별 매출 (XBRL 부문 축)

REVENUE_TAGS = ("Revenue", "Revenues", "RevenueFromContractsWithCustomers", "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax")
SEGMENT_AXES = ("SegmentsAxis", "StatementBusinessSegmentsAxis")
PRODUCT_AXES = ("ProductsAndServicesAxis", "ProductOrServiceAxis")
CONSOLIDATION_AXES = ("SegmentConsolidationItemsAxis", "ConsolidationItemsAxis")  # IFRS / US-GAAP(srt)
RECONCILING = "부문 외 매출·조정"


def _member_label(member: str) -> str:
    """'TechnicalEquipmentAndProcessesMember' -> 'Technical Equipment & Processes'."""
    words = re.findall(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|\d+", re.sub(r"Member$", "", member))
    label = " ".join(words)
    label = re.sub(r"^Revenue From (Sales Of )?", "", label)
    return re.sub(r" And ", " & ", label)


def _axis_values(f, tag: str, end: str, axes: tuple, months: int = 12):
    """한 보고서·태그에서 축(axes) 멤버별 1년 값. 부문 합계 축(OperatingSegments)은 같이 붙어 있어도 된다."""
    out, recon = {}, None
    for per, vals in f.dim_facts.get(tag, {}).items():
        if not _period(per, end, months):
            continue
        for dims, v in vals.items():
            d = dict(dims)
            axis = next((a for a in axes if a in d), None)
            rest = {k: m for k, m in d.items() if k != axis}
            if axis and (not rest or (len(rest) == 1 and list(rest.items())[0] in
                                     [(a, "OperatingSegmentsMember") for a in CONSOLIDATION_AXES])):
                out[d[axis]] = v
            elif not axis and len(d) == 1 and list(d.items())[0] in [(a, "MaterialReconcilingItemsMember") for a in CONSOLIDATION_AXES]:
                recon = v
    return out, recon


def _best_partition(vals: dict, target: float, tol: float):
    """멤버 값 중 합이 target과 맞는 조합. 한 축에 서로 다른 구분(제품/서비스, 최종시장, 소계 등)이
    섞여 있는 경우가 있어서, 맞는 조합 중 항목이 가장 많은 것을 고른다 (같으면 공시 순서가 앞선 것)."""
    names = list(vals)[:18]
    best = None
    for mask in range(1, 1 << len(names)):
        pick = [names[i] for i in range(len(names)) if mask >> i & 1]
        if len(pick) >= 2 and abs(sum(vals[n] for n in pick) - target) <= tol and (best is None or len(pick) > len(best)):
            best = pick
    return best


def segment_revenue(filings: list, end: str, revenue, months: int = 12):
    """[(None, 부문명, 금액)] — 사업부문 축, 없으면 제품·서비스 축. 합이 매출액과 맞는 첫 보고서 기준.
    부문 밖 조정(MaterialReconcilingItems)이 공시되면 '부문 외 매출·조정' 행으로 붙인다."""
    if revenue is None:
        return None
    F = Facts(filings, end, months)
    tol = max(abs(revenue) * 0.001, 5000)
    for axes in (SEGMENT_AXES, PRODUCT_AXES):
        for f in F.order:
            for tag in REVENUE_TAGS:
                vals, recon = _axis_values(f, tag, end, axes, months)
                if len(vals) < 2:
                    continue
                pick = _best_partition(vals, revenue, tol)
                if pick is None and recon is not None:
                    pick = _best_partition(vals, revenue - recon, tol)
                    if pick:
                        return [(None, _member_label(m), vals[m]) for m in pick] + [(None, RECONCILING, recon)]
                if pick:
                    return [(None, _member_label(m), vals[m]) for m in pick]
    # 부문 합이 매출액과 1% 안에서만 다르면(본사 헤지 손익 등 부문 밖 매출, Alphabet) 차이를 조정 행으로 붙인다
    for f in F.order:
        for tag in REVENUE_TAGS:
            vals, _ = _axis_values(f, tag, end, SEGMENT_AXES, months)
            if len(vals) < 2:
                continue
            gap = revenue - sum(vals.values())
            if abs(gap) <= abs(revenue) * 0.01:
                return [(None, _member_label(m), v) for m, v in vals.items()] + ([(None, RECONCILING, gap)] if abs(gap) > tol else [])
    return None


def interim_segments(iv: dict, annual_segments: list):
    """보도자료 본문의 부문 매출 문장 ('revenues for the segment X increased from €a million to €b million',
    'X revenues were €b million', 'Licensing and other revenues amounted to €b million')."""
    html = sec_get(iv["url"], "edgar_" + iv["url"].split("/")[-2] + "_" + iv["url"].split("/")[-1])
    text = re.sub(r"\s+", " ", BeautifulSoup(html, "html.parser").get_text(" ", strip=True))
    num = r"\D{0,3}?([\d.,]+) million"
    out = []
    for _, label, _ in annual_segments:
        if label == RECONCILING:
            m = re.search(r"(?:licens\w*|other)(?: and other)? revenues? (?:were|was|amounted to|of)" + num, text, re.I)
            val = m and m.group(1)
        else:
            words = r"\s+".join("(?:and|&)" if w == "&" else re.escape(w) for w in label.split())
            m = re.search(words + r"[^.]{0,40}?(?:increased|decreased|grew|declined|rose|fell) from" + num + r" to" + num, text, re.I)
            val = m and m.group(2)
            if not val:
                m = re.search(words + r" revenues? (?:were|was|amounted to|of)" + num, text, re.I)
                val = m and m.group(1)
        if not val:
            if label == RECONCILING:
                continue
            return None
        out.append((None, label, float(val.replace(",", "")) * 1e6))
    total = sum(v for *_, v in out)
    rev = iv["values"].get("revenue")
    if rev is not None and abs(total - rev) > 0.15e6 * len(out):  # 보도자료 문장은 0.1백만 반올림
        return None
    return out


def interim_figures(iv: dict, default_rate: float) -> dict:
    g = iv["values"].get
    v = {k: g(k) for k in ("revenue", "op_income", "pretax", "net_income")}
    v["cogs"] = abs(g("cogs") or 0)
    v["gross_profit"] = g("gross_profit")
    v["selling"], v["admin"], v["rnd"] = (abs(g(k) or 0) for k in ("selling", "admin", "rnd"))
    v["sga"] = v["selling"] + v["admin"] + v["rnd"]
    v["op_other_income"], v["op_other_expense"] = g("op_other_income") or 0, abs(g("op_other_expense") or 0)
    v["net_income_owner"], v["nci_income"], v["discontinued"] = v["net_income"], 0, 0
    fr = g("fin_result") or 0
    v["fin_income"], v["fin_cost"] = (fr, 0) if fr > 0 else (0, -fr)  # 보도자료는 금융손익 순액만 공시
    v["other_income"] = v["other_expense"] = v["equity_method"] = 0
    v["tax"] = v["pretax"] - v["net_income"] if v["pretax"] is not None and v["net_income"] is not None else None
    rate = v["tax"] / v["pretax"] if v["pretax"] and v["pretax"] > 0 and v["tax"] is not None else None
    ok = rate is not None and 0 <= rate <= 0.5
    v["tax_rate"], v["tax_rate_is_default"] = (rate if ok else default_rate), not ok
    v["cfo"] = g("cfo")
    v["capex_combined"], v["capex_ppe"], v["capex_intangible"] = True, abs(g("capex") or 0), 0
    v["ppe_disposal"] = 0
    v["dep_amort"] = abs(g("dep_amort")) if g("dep_amort") else None
    v["interest_paid_op"], v["interest_paid_fin"] = 0, abs(g("interest_paid") or 0)
    v["interest_recv_op"], v["interest_recv_inv"] = 0, abs(g("interest_recv") or 0)
    v["borrow_in"], v["borrow_out"], v["lease_repay"] = abs(g("borrow_in") or 0), abs(g("borrow_out") or 0), abs(g("lease_repay") or 0)
    v["bs_missing"] = g("assets") is None
    v["cash"], v["st_financial"] = g("cash") or 0, []
    fin = (g("fin_liab_c") or 0) + (g("fin_liab_nc") or 0)
    v["debt"] = [("금융부채 합계 (차입처별 미공시)", fin), ("리스부채", (g("lease_c") or 0) + (g("lease_nc") or 0))]
    v["debt_src"] = {"금융부채 합계 (차입처별 미공시)": ["중간기 보도자료는 유동·비유동 금융부채 합계만 공시 (워런트·전환사채 포함)"],
                     "리스부채": ["유동·비유동 리스부채"]}
    v["other_fin_liab"] = None
    v["wc"] = {
        "매출채권및기타채권": g("receivables") or 0, "계약자산 (미청구공사)": 0, "재고자산": g("inventories") or 0,
        "기타유동자산 (선급금 등)": g("other_ca") or 0, "매입채무및기타채무": g("payables") or 0,
        "계약부채 (초과청구공사·선수금)": g("contract_liab") or 0, "기타유동부채": g("other_cl") or 0,
    }
    return v


# ---------------------------------------------------------------- 주가 / 시가총액

def yahoo_daily(symbol: str, start_year: int) -> dict:
    resp = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
                        params={"period1": int(datetime.datetime(start_year, 1, 1).timestamp()),
                                "period2": int(datetime.datetime.now().timestamp()), "interval": "1d", "events": "split"},
                        headers=YAHOO_HEADERS, timeout=30)
    resp.raise_for_status()
    res = resp.json()["chart"]["result"][0]
    offset = res["meta"].get("gmtoffset", 0)
    splits = [(int(e["date"]), e["numerator"] / e["denominator"]) for e in (res.get("events", {}).get("splits") or {}).values()]
    out = {}
    for ts, close in zip(res.get("timestamp", []), res["indicators"]["quote"][0]["close"]):
        if close is None:
            continue
        factor = 1.0
        for split_ts, ratio in splits:
            if split_ts > ts:
                factor *= ratio
        out[datetime.datetime.utcfromtimestamp(ts + offset).date()] = close * factor
    today_local = datetime.datetime.utcfromtimestamp(time.time() + offset).date()
    return {d: p for d, p in out.items() if d < today_local}, res["meta"].get("currency")  # 오늘(진행 중) 봉 제외


def yahoo_shares(symbol: str):
    s = requests.Session()
    s.headers.update(YAHOO_HEADERS)
    try:
        s.get("https://fc.yahoo.com", timeout=20)
    except requests.RequestException:
        pass
    crumb = s.get("https://query1.finance.yahoo.com/v1/test/getcrumb", timeout=20).text
    r = s.get(f"https://query1.finance.yahoo.com/v10/finance/quoteSummary/{symbol}",
              params={"modules": "defaultKeyStatistics", "crumb": crumb}, timeout=20).json()
    return r["quoteSummary"]["result"][0]["defaultKeyStatistics"]["sharesOutstanding"]["raw"]


def _on_or_before(series: dict, day: datetime.date):
    ds = [d for d in series if d <= day]
    return (max(ds), series[max(ds)]) if ds else (None, None)


# ---------------------------------------------------------------- 표 보정 (국내기업 표 구성에 해외 공시 특성 반영)

def _adjust_tables(tables: list, keys: list, figs: dict, interim_key):
    by_title = {t["title"]: t for t in tables}
    income = by_title["손익"]["rows"]

    def col(k):
        return [figs[y].get(k) for y in keys]

    # 매출총이익 -> 영업이익 사이 (기능별 비용 + 영업 안의 기타손익)
    sub = [
        ("(−) 판매비와관리비", [-x if x is not None else None for x in col("sga_combined")], "SG&A 한 줄로 공시"),
        ("(−) 판매비", [-x if x is not None else None for x in col("selling")], ""),
        ("(−) 관리비", [-x if x is not None else None for x in col("admin")], ""),
        ("(−) 연구개발비", [-x if x is not None else None for x in col("rnd")], ""),
        ("(+) 기타영업수익", col("op_other_income"), "IFRS 기능별 손익계산서는 기타수익·기타비용이 영업이익 안에 있음"),
        ("(−) 기타영업비용", [-x if x is not None else None for x in col("op_other_expense")], ""),
    ]
    resid = []
    for y in keys:
        f = figs[y]
        sga = f.get("sga_combined")
        sga = sga if sga is not None else _sum(f.get("selling"), f.get("admin"))
        if f.get("op_income") is None or f.get("gross_profit") is None or sga is None:
            resid.append(None)
            continue
        resid.append(f["op_income"] - (f["gross_profit"] - sga - (f.get("rnd") or 0)
                                       + f["op_other_income"] - f["op_other_expense"]))
    sub.append(("(±) 기타 영업손익", resid, "영업이익과 위 항목 합계의 차이: 구조조정비용·무형자산상각·손상·상장비용 등 별도 표시된 영업 항목"))
    at = next(i for i, r in enumerate(income) if r["label"] == "영업이익")
    income[at:at] = [{"label": l, "values": v, "kind": "sub", "note": n, "tag": ""}
                     for l, v, n in sub if any(x for x in v if x is not None)]

    # XBRL 반올림 차이로 생긴 0에 가까운 브리지 행(예: 기타 영업외손익 -0.001)은 숨긴다
    by_title["손익"]["rows"] = [r for r in income if r["kind"] != "sub" or any(
        x is not None and abs(x) >= 50_000 for x in r["values"])]
    if all(figs[y].get("capex_combined") for y in keys):
        for title in ("FCFF", "FCFE"):
            for r in by_title[title]["rows"]:
                if r["label"] == "(−) 유형자산 취득":
                    r["label"] = "(−) 유·무형자산 취득"
                    r["note"] = "현금흐름표에 유형·무형자산 취득이 한 줄로 공시됨"
            by_title[title]["rows"] = [r for r in by_title[title]["rows"] if r["label"] != "(−) 무형자산 취득"]
    rate = figs[keys[0]]["default_tax_rate"]
    for r in by_title["FCFF"]["rows"]:
        if r["label"] == "유효법인세율 t":
            r["note"] = f"법인세비용 ÷ 세전이익 (적자 등으로 못 구하면 법정세율 {rate:.1%})"

    net = by_title["순현금"]["rows"]
    other = col("other_fin_liab")
    if any(other):
        at = next(i for i, r in enumerate(net) if r["label"] == "차입금 합계") + 1
        net.insert(at, {"label": "참고: 기타 금융부채 (순현금 미포함)", "values": other, "kind": "check",
                        "note": "워런트·파생상품·주식으로 결제하는 의무(XJ Harbour 상계약정 등). 현금 상환 의무가 아니라 차입금에서 뺌", "tag": ""})
    net[:] = [r for r in net if not (r["label"] == "리스부채" and all(x is None for x in r["values"]))]
    lease = next((r for r in net if r["label"] == "리스부채"), None)
    if lease:  # 리스부채는 차입금 항목 맨 뒤 (국내기업 표와 같은 순서)
        net.remove(lease)
        net.insert(next(i for i, r in enumerate(net) if r["label"] == "차입금 합계"), lease)

    # 재무상태표가 없는 해(가장 오래된 보고서의 비교 연도)는 시점 표를 비운다
    missing = [i for i, y in enumerate(keys) if figs[y].get("bs_missing")]
    for t in tables:
        if not t.get("point_in_time"):
            continue
        for r in t["rows"]:
            for i in missing:
                r["values"][i] = None
                if r["label"].startswith("운전자본 증감") and i + 1 < len(keys):
                    r["values"][i + 1] = None
    # 직전 열이 연간이고 이번 열이 중간기면 '운전자본 증감'은 직전 연말 대비가 된다 (그대로 둠)


# ---------------------------------------------------------------- 실행

CF_KEYS = ("cfo", "capex_ppe", "capex_intangible", "ppe_disposal", "interest_paid_op", "interest_paid_fin",
           "interest_recv_op", "interest_recv_inv", "borrow_in", "borrow_out", "lease_repay", "dep_amort")

SEGMENT_ALIASES = {
    "SPCX": {"AI": "SI (AI)", "SI": "SI (AI)"},
    # Generac: 연간은 제품별(Residential/C&I Power Products + Other), 2026 분기는 새 사업부문 -> 같은 줄로
    "GNRC": {"Residential Segment": "가정용 (Residential)", "Residential Power Products": "가정용 (Residential)",
             "Commercial & Industrial Segment": "상업·산업 (C&I)", "Commercial & Industrial Power Products": "상업·산업 (C&I)",
             "Other Products & Services": "기타 제품·서비스"},
}

# 부문 아래 제품ㆍ서비스별 매출 (XBRL ProductOrServiceAxis 멤버를 부문에 묶는 표, 회사마다 손으로 정함)
# Microsoft FY27 새 부문: Agents & Infra / Devices & Consumer
PRODUCT_TREE = {
    "MSFT": {
        "Agents & Infra": [("AzureMember", "Azure 및 기타 클라우드"), ("MicrosoftThreeSixFiveCloudMember", "Microsoft 365 클라우드"),
                           ("ProductivityAndServerLicensingMember", "생산성·서버 라이선스"), ("IndustrySolutionsMember", "산업 솔루션"),
                           ("FrontierAndSupportServicesMember", "Frontier·지원 서비스")],
        "Devices & Consumer": [("SearchAndAdvertisingMember", "검색·광고"), ("XBOXMember", "Xbox"),
                               ("WindowsOEMAndDevicesMember", "Windows OEM·기기")],
    },
    "GOOGL": {
        "Google Services": [("GoogleSearchOtherMember", "검색 및 기타"), ("YouTubeAdvertisingRevenueMember", "유튜브 광고"),
                            ("GoogleNetworkMember", "구글 네트워크"), ("SubscriptionsPlatformsAndDevicesRevenueMember", "구독·플랫폼·기기")],
    },
}


def _product_value(f, tag: str, end: str, member: str, months: int):
    """ProductOrServiceAxis 멤버 값. 사업부문 축이 같이 붙은 사실값(Alphabet: 제품 × Google Services)도 받는다."""
    for per, vals in f.dim_facts.get(tag, {}).items():
        if not _period(per, end, months):
            continue
        for dims, v in vals.items():
            d = dict(dims)
            if d.get("ProductOrServiceAxis") == member and all(a in ("ProductOrServiceAxis",) + SEGMENT_AXES for a in d):
                return v
    return None


def fill_fourth_quarter_segments(tables: list, keys: list, past: dict) -> None:
    """손익 표 부문ㆍ제품 행의 4분기 칸 = 연간 - 1~3분기 합. 부문 합이 매출액과 2% 넘게 다르면 그 칸들을 비운다."""
    rows = next(t for t in tables if t["title"] == "손익")["rows"]
    top = next(i for i, r in enumerate(rows) if r["kind"] == "total")
    seg = []
    for r in rows[top + 1:]:
        if r["kind"] not in ("sub", "sub2"):
            break
        seg.append(r)
    for k in [k for k in past if k.startswith("4Q")]:
        i, year = keys.index(k), keys.index(past[k])
        qs = [keys.index(f"{n}Q{k[2:]}") for n in (1, 2, 3)]
        for r in seg:
            v = r["values"]
            r["values"][i] = v[year] - sum(v[q] for q in qs) if all(v[j] is not None for j in [year, *qs]) else None
        total = sum(r["values"][i] for r in seg if r["kind"] == "sub" and r["values"][i] is not None)
        revenue = rows[top]["values"][i]
        if revenue is None or abs(total - revenue) > abs(revenue) * 0.02:
            for r in seg:
                r["values"][i] = None


def rpo_table(filings: list, keys: list, ends: dict, previous: list):
    """잔여이행의무(RPO, 계약됐지만 아직 매출로 인식 안 된 금액) 표. XBRL에 없으면 None.
    MajorCustomersAxis로 상업용(Commercial)만 따로 공시하면(Microsoft) 그 행도 둔다."""
    tag, pct_tag = "RevenueRemainingPerformanceObligation", "RevenueRemainingPerformanceObligationPercentage"

    def instant(k, dim_member=None, t=tag):
        for f in reversed(filings):
            if dim_member:
                d = f.dim_facts.get(t, {}).get(ends[k], {})
                v = next((v for dims, v in d.items() if len(dims) == 1 and dims[0][1] == dim_member), None)
            else:
                v = f.facts.get(t, {}).get(ends[k])
            if v is not None:
                return v
        return None
    total = [instant(k) if ends.get(k) else None for k in keys]
    if not any(v for v in total):
        return None
    members = {dims[0][1] for f in filings for d in f.dim_facts.get(tag, {}).values() for dims in d if len(dims) == 1
               and dims[0][0] == "MajorCustomersAxis"}
    rows = [{"label": "잔여이행의무 (RPO)", "values": total, "kind": "total",
             "note": "계약은 됐지만 아직 매출로 인식하지 않은 금액 (XBRL RevenueRemainingPerformanceObligation, 기말 잔액)", "tag": ""}]
    names = {"CommercialCustomersMember": "상업용 RPO (Commercial)"}
    for m in sorted(members):
        vals = [instant(k, m) if ends.get(k) else None for k in keys]
        if any(vals):
            rows.append({"label": names.get(m, m.replace("Member", "")), "values": vals, "kind": "sub", "note": "MajorCustomersAxis: " + m, "tag": ""})
            pct = [instant(k, m, pct_tag) if ends.get(k) else None for k in keys]
            if any(pct):
                rows.append({"label": "└ 향후 12개월 내 인식 비중", "values": pct, "kind": "ratio", "note": "RPO 중 12개월 안에 매출로 인식될 비중", "tag": ""})
    growth = [b / total[j] - 1 if j is not None and total[j] and b else None for b, j in zip(total, previous)]
    rows.append({"label": "RPO 증감률 (직전 열 대비)", "values": growth, "kind": "ratio", "note": "연간 열은 전년 말 대비, 분기 열은 직전 분기 말 대비", "tag": ""})
    return {"title": "수주잔고 (RPO)", "point_in_time": True, "rows": rows}


# 회사별 손익 표 손질: 빼는 부문 행 / 빈칸을 0으로 채우는 행(값이 다른 행에 포함돼 따로 공시되지 않는 열)
SEGMENT_DROP = {"GNRC": {"Domestic", "International"}}
SEGMENT_FILL_ZERO = {}  # 빈칸을 0으로 채울 행 (값이 없으면 비워 두는 게 원칙)


# 부문 안을 제품 × 지역 등 두 축 조합으로 나누는 행 (Generac: C&I 제품 매출의 국내/해외)
SEGMENT_SPLIT = {"GNRC": {"상업·산업 (C&I)": [
    ("└ 국내", {"ProductOrServiceAxis": "CommercialAndIndustrialPowerProductsMember", "StatementBusinessSegmentsAxis": "DomesticMember"}),
    ("└ 해외", {"ProductOrServiceAxis": "CommercialAndIndustrialPowerProductsMember", "StatementBusinessSegmentsAxis": "InternationalMember"})]}}
SEGMENT_ZERO_ALL = set()  # 부문 빈칸을 0으로 채울 회사 (값이 없으면 비워 두는 게 원칙)
# 부문 행이 빈 해를 제품 축 단일 값으로 채움 (Generac 2016~2021: 지역 부문만 골라져 제품별 줄이 비었음)
SEGMENT_FILL_PRODUCT = {"GNRC": {"가정용": "ResidentialPowerProductsMember", "상업·산업 (C&I)": "CommercialAndIndustrialPowerProductsMember",
                                 "기타 제품·서비스": "OtherProductsAndServicesMember"}}  # 부문 행의 빈칸을 모두 0으로 (사용자 요청 2026-11-26)


def add_split_rows(tables: list, ticker: str, filings: list, keys: list, ends: dict, months_of: dict) -> None:
    spec = SEGMENT_SPLIT.get(ticker)
    table = next((t for t in tables if t["title"] == "손익"), None)
    if table and SEGMENT_FILL_PRODUCT.get(ticker):
        tags_ = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues")
        for r in table["rows"]:
            member = SEGMENT_FILL_PRODUCT[ticker].get(r["label"])
            if not member or r.get("kind") != "sub":
                continue
            for n, k in enumerate(keys):
                if r["values"][n] is None and ends.get(k):
                    for f in reversed(filings):
                        v = next((x for per, d in f.dim_facts.get(tags_[0], {}).items() if _period(per, ends[k], months_of[k])
                                  for dims, x in d.items() if dict(dims) == {"ProductOrServiceAxis": member}), None)
                        if v is not None:
                            r["values"][n] = v
                            break
    if not spec or not table:
        return
    tags = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues")
    rows = table["rows"]
    for parent, items in spec.items():
        i = next((k for k, r in enumerate(rows) if r["label"] == parent and r.get("kind") == "sub"), None)
        if i is None:
            continue
        new = []
        for label, want in items:
            vals = []
            for k in keys:
                v = None
                if ends.get(k):
                    for f in reversed(filings):
                        for tag in tags:
                            for per, d in f.dim_facts.get(tag, {}).items():
                                if _period(per, ends[k], months_of[k]):
                                    v = next((x for dims, x in d.items() if dict(dims) == want), v)
                            if v is not None:
                                break
                        if v is not None:
                            break
                vals.append(v)
            new.append({"label": label, "values": vals, "kind": "sub2", "note": "XBRL 제품 × 사업부문(지역) 매출", "tag": ""})
        j = i + 1
        while j < len(rows) and rows[j].get("kind") == "sub2":
            j += 1
        rows[j:j] = new


# 부문 행을 XBRL 차원 조합으로 직접 정하는 회사 (자동 분할이 시장ㆍ부문을 섞거나 못 찾는 경우).
# dims: {축: 멤버 또는 (대안 멤버들)}. ConsolidationItemsAxis=OperatingSegmentsMember는 붙어 있어도 무시.
# rest: 부문 행이면 매출액 - 다른 부문 합, 하위 행이면 부모 - 형제 합.
_ATI_SEG = {"HPMC": "HighPerformanceMaterialsComponentsMember", "AAS": ("AdvancedAlloysSolutionsMember", "FlatRolledProductsMember")}


def _ati_segment(label, seg):
    return {"label": label, "dims": {"MajorCustomersAxis": "ExternalCustomersMember", "StatementBusinessSegmentsAxis": seg},
            "children": [{"label": "항공우주·방산", "dims": {"ContractWithCustomerSalesChannelAxis": "AerospaceandDefenseMarketMember",
                                                         "StatementBusinessSegmentsAxis": seg}},
                         {"label": "기타 시장", "rest": True}]}


_CRS_MARKETS = [("AerospaceAndDefenseMarketsMember", "항공우주·방산"), ("MedicalMarketMember", "의료"),
                ("TransportationMarketMember", "운송"), ("EnergyMarketMember", "에너지"),
                ("IndustrialAndConsumerMarketsMember", "산업·소비재"), ("DistributionMarketMember", "유통")]


def _crs_segment(label, seg):
    return {"label": label, "dims": {"StatementBusinessSegmentsAxis": seg},
            "children": [{"label": n, "dims": {"ProductOrServiceAxis": m, "StatementBusinessSegmentsAxis": seg}} for m, n in _CRS_MARKETS]}


SEGMENT_DIMS = {
    "ATI": [_ati_segment("HPMC (고성능 소재·부품)", _ATI_SEG["HPMC"]),
            _ati_segment("AA&S (첨단 합금·솔루션)", _ATI_SEG["AAS"])],
    "CRS": [_crs_segment("SAO (특수합금 사업부)", "SpecialtyAlloysOperationsSegmentMember"),
            _crs_segment("PEP (고성능 엔지니어링 제품)", "PerformanceEngineeredProductsSegmentMember"),
            {"label": "부문간 거래 제거", "rest": True}],
}
SEGMENT_DIMS_NOTE = {
    "ATI": "XBRL 사업부문별 외부고객 매출(MajorCustomers=External) · 하위 행은 부문별 최종시장 매출, '기타 시장'은 부문 매출 - 항공우주·방산",
    "CRS": "XBRL 사업부문 매출(부문간 매출 포함) · 하위 행은 부문별 최종시장 매출 · '부문간 거래 제거'는 매출액 - 두 부문 합",
}


def _dim_value(filings: list, end: str, months: int, want: dict):
    tags = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet")
    for f in reversed(filings):
        for tag in tags:
            for per, d in f.dim_facts.get(tag, {}).items():
                if not _period(per, end, months):
                    continue
                for dims, x in d.items():
                    dd = dict(dims)
                    if dd.get("ConsolidationItemsAxis") == "OperatingSegmentsMember":
                        dd.pop("ConsolidationItemsAxis")
                    if set(dd) == set(want) and all(dd[a] == m or (isinstance(m, tuple) and dd[a] in m) for a, m in want.items()):
                        return x
    return None


def replace_segment_rows(tables: list, ticker: str, filings: list, keys: list, ends: dict, months_of: dict) -> None:
    spec = SEGMENT_DIMS.get(ticker)
    table = next((t for t in tables if t["title"] == "손익"), None)
    if not spec or not table:
        return
    rows = table["rows"]
    ti = next(k for k, r in enumerate(rows) if r.get("kind") == "total")
    total = rows[ti]["values"]
    j = ti + 1
    while j < len(rows) and rows[j].get("kind") in ("sub", "sub2"):
        rows.pop(j)
    note = SEGMENT_DIMS_NOTE.get(ticker, "XBRL 사업부문 매출")

    def values(item):
        return [_dim_value(filings, ends[k], months_of[k], item["dims"]) if ends.get(k) else None for k in keys]
    subs = [(s, None if s.get("rest") else values(s)) for s in spec]
    out = []
    for s, vals in subs:
        if s.get("rest"):
            others = [v for t, v in subs if v is not None]
            vals = [total[i] - sum(o[i] for o in others) if total[i] is not None and others and all(o[i] is not None for o in others) else None
                    for i in range(len(keys))]
        out.append({"label": s["label"], "values": vals, "kind": "sub", "note": note, "tag": ""})
        kids = [(c, None if c.get("rest") else values(c)) for c in s.get("children", [])]
        for c, cv in kids:
            if c.get("rest"):
                sib = [v for t, v in kids if v is not None]
                cv = [vals[i] - sum(o[i] for o in sib) if vals[i] is not None and sib and all(o[i] is not None for o in sib) else None
                      for i in range(len(keys))]
            if any(v for v in cv):  # 값이 전부 0이거나 없으면 행을 넣지 않음 (Carpenter SAO 유통)
                out.append({"label": c["label"], "values": cv, "kind": "sub2", "note": note, "tag": ""})
    rows[ti + 1:ti + 1] = out


def tidy_segment_rows(tables: list, ticker: str) -> None:
    table = next((t for t in tables if t["title"] == "손익"), None)
    if not table:
        return
    drop, fill = SEGMENT_DROP.get(ticker, set()), SEGMENT_FILL_ZERO.get(ticker, {})
    table["rows"] = [r for r in table["rows"] if not (r.get("kind") in ("sub", "sub2") and r["label"] in drop)]
    if ticker in SEGMENT_ZERO_ALL:
        rows_ = table["rows"]
        k = next(n for n, x in enumerate(rows_) if x.get("kind") == "total") + 1
        while k < len(rows_) and rows_[k].get("kind") in ("sub", "sub2"):
            rows_[k]["values"] = [0 if v is None else v for v in rows_[k]["values"]]
            k += 1
    for r in table["rows"]:
        if r.get("kind") in ("sub", "sub2") and r["label"] in fill:
            rows_ = table["rows"]
            start = next(k for k, x in enumerate(rows_) if x.get("kind") == "total") + 1
            end = start
            while end < len(rows_) and rows_[end].get("kind") in ("sub", "sub2"):
                end += 1
            others = [x for x in rows_[start:end] if x.get("kind") == "sub" and x is not r and x["label"] not in fill]  # 매출액 바로 아래 부문 행만
            has = [any(o["values"][i] is not None for o in others) for i in range(len(r["values"]))]
            r["values"] = [(0 if v is None else v) if has[i] else (None if not v else v)
                           for i, v in enumerate(r["values"])]  # 부문 숫자가 있는 열만 0, 없는 열의 0은 빈칸으로
            r["note"] = (r.get("note") or "") + (" · " if r.get("note") else "") + fill[r["label"]]


def add_product_rows(tables: list, ticker: str, filings: list, keys: list, ends: dict, months_of: dict, all_keys: list = None) -> None:
    """PRODUCT_TREE의 제품 행을 손익 표의 부문 행 바로 아래(sub2)에 넣는다. 값이 하나도 없으면 넣지 않음."""
    tree = PRODUCT_TREE.get(ticker)
    table = next((t for t in tables if t["title"] == "손익"), None)
    if not tree or not table:
        return
    tags = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues")
    rows = table["rows"]
    for parent, members in tree.items():
        i = next((k for k, r in enumerate(rows) if r["label"] == parent and r.get("kind") == "sub"), None)
        if i is None:
            continue
        new = []
        all_keys = all_keys or keys
        keys_here = all_keys
        for member, label in members:
            vals = []
            for k in keys_here:
                v = None
                if k not in ends or not ends.get(k):
                    vals.append(None)
                    continue
                if rows[i]["values"][all_keys.index(k)] is None:  # 그 부문이 없는 열(옛 부문 체계 연도)은 비운다
                    vals.append(None)
                    continue
                for f in reversed(filings):
                    for tag in tags:
                        v = _product_value(f, tag, ends[k], member, months_of[k])
                        if v is not None:
                            break
                    if v is not None:
                        break
                vals.append(v)
            if any(x is not None for x in vals):
                new.append({"label": label, "values": vals, "kind": "sub2", "note": "XBRL 제품·서비스별 매출 (" + member + ")", "tag": ""})
        j = i + 1
        while j < len(rows) and rows[j].get("kind") == "sub2":
            j += 1
        rows[j:j] = new


def build_us(company: dict) -> dict:
    ticker = company["code"]
    cik = cik_of(ticker)
    subs = submissions(cik, f"{datetime.date.today().year - ff.YEARS}-01-01")
    annual = [f for f in subs if f["form"] in ANNUAL_FORMS and f["xbrl"]]
    by_date = {}
    for f in annual:
        by_date.setdefault(f["report_date"], []).append(f)
    filings = []
    for _, group in sorted(by_date.items())[-ff.YEARS:]:
        # 같은 회계연도 정정본은 최신 것. 단 재무제표 없이 표지ㆍPart III만 고친 10-K/A(Navitas)는
        # 매출 태그가 없으므로 건너뛰고 그 전 보고서를 쓴다.
        chosen = None
        for f in sorted(group, key=lambda f: f["date"], reverse=True):
            try:
                F = Filing(cik, f)
            except StopIteration:  # XBRL 인스턴스 파일이 없는 옛 보고서는 건너뛴다 (TSMC)
                print(f"  {f['report_date']} {f['form']}: XBRL 인스턴스 없음 -> 제외")
                continue
            if chosen is None:
                chosen = F
            if any(tag in F.facts for tag in REVENUE_TAGS):
                chosen = F
                break
        if chosen is not None:
            filings.append(chosen)
    # 올해 상장해 10-K가 아직 없으면(SpaceX) 10-Q 분기 열만으로 만든다 (달력 회계연도 가정)
    q_only = not filings
    if q_only:
        qs = [f for f in subs if f["form"] in ("10-Q", "10-Q/A") and f["xbrl"]]
        if not qs:
            raise RuntimeError("XBRL 연차보고서가 없습니다.")
        first_q = min(f["report_date"] for f in qs)
        print(f"  연차보고서 없음(신규 상장) -> 10-Q {len({f['report_date'] for f in qs})}개 분기 열로 작성")

    # 연도 열: 어느 보고서에든 1년 매출이 있는 기말일
    # 52/53주 회계연도는 기말일이 해마다 며칠씩 달라서, 최근 기말과 달력상 ±10일이면 같은 회계연도 말로 본다
    last = datetime.date.fromisoformat(filings[-1].period_end if filings else f"{int(first_q[:4]) - 1}-12-31")

    def same_fy_end(day: str) -> bool:
        d = datetime.date.fromisoformat(day)
        diff = abs((d.replace(year=2001, day=min(d.day, 28)) if d.month == 2 else d.replace(year=2001)) -
                   (last.replace(year=2001, day=min(last.day, 28)) if last.month == 2 else last.replace(year=2001))).days
        return min(diff, 365 - diff) <= 10
    ends = sorted({per[1] for f in filings for tag in REVENUE_TAGS
                   for per in f.facts.get(tag, {}) if isinstance(per, tuple) and _annual_period(per, per[1])
                   and same_fy_end(per[1])})[-ff.YEARS:]
    end_of, q_months = {}, {}
    figs, natures, columns, segments = {}, {}, [], {}

    def fy_label(day: str) -> str:
        d = datetime.date.fromisoformat(day)
        return str(d.year - 1 if d.month == 1 and d.day <= 10 else d.year)  # 1월 초에 끝나는 52주 회계연도는 전년도
    # 같은 회계연도에 기말일이 둘 잡히면(비교 수치의 12/29 vs 12/31 등) 마지막 것만 쓴다 (Onto 2018)
    ends = sorted({fy_label(e): e for e in ends}.values())
    for end in ends:
        y = fy_label(end)
        end_of[y] = end
        figs[y] = year_figures(filings, end)
        natures[y] = expense_by_nature(filings, end)
        segments[y] = segment_revenue(filings, end, figs[y]["revenue"])
        own = next((f for f in filings if f.period_end == end), None)
        src = own or next(f for f in filings if f.period_end > end)
        columns.append({"label": y, "basis": "연결" + ("" if own else "·비교"), "source": src.url, "kind": "annual", "_end": end})
        q_months[y] = 12
        n_sum = sum(v for _, v in natures[y] or [])
        expected = (figs[y]["cogs"] or 0) + (figs[y]["sga"] or 0)
        status = "주석 없음" if not natures[y] else "일치" if abs(n_sum - expected) <= max(expected * 0.005, 2000) else "불일치"
        print(f"  {y} {src.form} 매출 {figs[y]['revenue']:,.0f}  성격별비용 {status} ({n_sum:,.0f} vs {expected:,.0f})"
              f"  부문 {len(segments[y]) if segments[y] else '없음'}")
    if ends:  # 첫 열의 운전자본 증감용 직전 연말 잔액
        P = year_figures(filings, Facts(filings, ends[0]).prior_end())
        figs[fy_label(ends[0])]["prior_wc"] = None if P["bs_missing"] else P["wc"]
    # 앞쪽의 매출 0 연도(SPAC 합병 전 껍데기 회사 등, Vertiv)는 뺀다
    while len(columns) > 1 and not figs[columns[0]["label"]].get("revenue"):
        y = columns.pop(0)["label"]
        for d in (figs, natures, segments, end_of):
            d.pop(y, None)
        print(f"  {y}: 매출 0 -> 제외")

    # 분기 열: 10-Q(20-F 제출사 중 GFSㆍArm은 6-K에 분기 XBRL을 붙인다). 손익은 3개월 값, 현금흐름은 누적에서 직전 분기 누적을 뺀다.
    fy_end = last
    q_subs = {}
    for f in subs:
        if f["xbrl"] and f["form"] in ("10-Q", "10-Q/A", "6-K"):
            q_subs.setdefault(f["report_date"], []).append(f)
    parsed = {}

    def quarter_filing(day: str):
        """그 분기 보고서. 정정본이 재무제표 없이 표지만 고쳤을 수 있어 매출 태그가 있는 최신 것을 쓴다."""
        if day not in parsed:
            parsed[day] = None
            for f in sorted(q_subs[day], key=lambda f: f["date"], reverse=True):
                try:
                    F = Filing(cik, f)
                except StopIteration:
                    continue
                if any(_period(per, day, 3) for tag in REVENUE_TAGS for per in F.facts.get(tag, {})):
                    parsed[day] = F
                    break
        return parsed[day]

    def quarter_ends(start: datetime.date, before: str = "9999") -> list:
        """start(직전 회계연도 말) 뒤 3ㆍ6ㆍ9개월 보고서의 [(개월, 기말일)]. 기말이 달력과 며칠 어긋나는 6-K 수시 공시는 뺀다."""
        found = {}
        for day in sorted(q_subs):
            if not start.isoformat() < day < before:
                continue
            days = (datetime.date.fromisoformat(day) - start).days
            m = round(days / 30.44)
            if m in (3, 6, 9) and abs(days - m * 30.44) <= 12 and m not in found and quarter_filing(day):
                found[m] = day
        return sorted(found.items())

    past, keys, qkeys, cf_blank = {}, [], (), set()
    prev_end = {}  # 분기 열을 만들 연도 -> 직전 회계연도 말
    for y in end_of:
        if int(y) >= ff.PAST_QUARTER_FROM:
            prev_end[y] = datetime.date.fromisoformat(Facts(filings, end_of[y]).prior_end())
    if ticker in press_6k.COMPANIES and filings:  # 분기 XBRL이 없는 20-F 제출사 -> 6-K 실적 보도자료의 손익
        subs_all = submissions(cik, f"{ff.PAST_QUARTER_FROM - 1}-01-01")
        for start in [*prev_end.values(), fy_end]:
            for P in press_6k.quarters(cik, subs_all, start, filings[-1].currency or "USD", figs[fy_label(end_of[max(end_of)])]["revenue"]):
                parsed[P.period_end] = P
                q_subs[P.period_end] = []
    past_ends = {y: quarter_ends(start, end_of[y]) for y, start in prev_end.items()}
    now_ends = quarter_ends(fy_end)
    allf = sorted(filings + [f for f in parsed.values() if f], key=lambda f: f.period_end)
    # 그 해 분기보고서가 없으면(중간에 상장 등) 이듬해 분기보고서의 전년 동기 비교 수치로 채운다 (재무상태표는 없어 빈다)
    for y, start in prev_end.items():
        have = dict(past_ends[y])
        for f in allf:
            for tag in REVENUE_TAGS:
                for per in f.facts.get(tag, {}):
                    if isinstance(per, tuple) and _period(per, per[1], 3) and start.isoformat() < per[1] < end_of[y]:
                        days = (datetime.date.fromisoformat(per[1]) - start).days
                        m = round(days / 30.44)
                        if m in (3, 6, 9) and abs(days - m * 30.44) <= 12:
                            have.setdefault(m, per[1])
        past_ends[y] = sorted(have.items())

    def restate_quarters(fy: str, parent: str, ytd: dict):
        """연중에 사업을 떼어내(중단영업) 앞 분기 매출이 3분기 누적과 안 맞으면(AppLovin 2025) 이듬해 보고서의
        재작성된 비교 수치로 손익을 바꾼다. 비교 수치가 아직 없으면 공시 그대로 둔다."""
        ks = [f"{n}Q{int(fy) % 100:02d}" for n in (1, 2, 3)]
        total = lambda: sum(figs[k]["revenue"] or 0 for k in ks)
        if not ytd["revenue"] or abs(total() - ytd["revenue"]) <= abs(ytd["revenue"]) * 0.02:
            return
        later = [f for f in allf if f.period_end > end_of[parent]]
        for k in ks:
            col = next(c for c in columns if c["label"] == k)
            src = next((f for f in later if any(_period(per, col["_end"], 3) for tag in REVENUE_TAGS for per in f.facts.get(tag, {}))), None)
            if src is None or abs(total() - ytd["revenue"]) <= abs(ytd["revenue"]) * 0.02:
                continue
            new = year_figures([src], col["_end"], 3)
            figs[k].update({n: new[n] for n in ff.FLOW_KEYS if n in new})
            segments[k] = segment_revenue([src], col["_end"], new["revenue"], 3)
            col.update(basis="연결·재작성", source=src.url)
            print(f"  {k} 재작성된 비교 수치로 바꿈 (매출 {new['revenue']:,.0f})")

    def add_quarters(quarter_list: list, fy: str, parent: str = None):
        """한 회계연도의 분기 열을 붙이고 (마지막 분기 개월 수, 누적 값)을 돌려준다."""
        nonlocal qkeys
        prev_ytd, prev_months = None, 0
        for months, end in quarter_list:
            if months != prev_months + 3 and not (q_only and prev_ytd is None):
                break  # 분기가 빠지면 차분을 못 하므로 거기서 멈춘다
            k = f"{months // 3}Q{int(fy) % 100:02d}"
            f3 = year_figures(allf, end, 3)
            ytd = f3 if months == 3 else year_figures(allf, end, months)
            if isinstance(parsed.get(end), press_6k.PressFiling):
                for key in PRESS_OPTIONAL:  # 연차보고서에 따로 없는 항목은 분기에서도 '기타'에 둔다 (행 비교가 되게)
                    if not figs[parent or annual_columns[-1]["label"]].get(key):
                        f3[key] = ytd[key] = 0
            f3["_ytd_cf"] = {key: ytd.get(key) for key in CF_KEYS}
            if ytd["cfo"] is None:  # 비교 수치만 있는 분기 등 현금흐름표가 없으면 0이 아니라 빈칸
                cf_blank.add(k)
            for key in CF_KEYS:
                # 상장 첫 분기가 2분기 이후면(SpaceX) 직전 누적이 없어 3개월 현금흐름을 못 구한다 -> 비움
                if prev_ytd is None:
                    f3[key] = 0 if months > 3 else ytd.get(key) if key == "dep_amort" else ytd.get(key) or 0
                else:
                    f3[key] = ff.quarter_value(key, f3["_ytd_cf"], prev_ytd)
            if prev_ytd is None and months > 3:
                cf_blank.add(k)  # 표를 만든 뒤 현금흐름 칸을 비운다
            f3["tax_rate"], f3["tax_rate_is_default"] = ytd["tax_rate"], ytd["tax_rate_is_default"]  # 연초 누적 손익 기준
            figs[k], natures[k] = f3, None
            segments[k] = segment_revenue(allf, end, f3["revenue"], 3)
            own = parsed.get(end)
            src = own or next(f for f in allf if f.period_end > end)
            columns.append({"label": k, "basis": getattr(own, "basis", "연결") if own else "연결·비교", "source": src.url, "kind": "quarter", "_end": end,
                            **({"parent": parent} if parent else {})})
            q_months[k] = 3
            keys.append(k)
            qkeys += (k,)
            if parent:
                past[k] = parent
            prev_ytd, prev_months = f3["_ytd_cf"], months
            last_ytd = ytd
            print(f"  {k} {src.form} 매출 {f3['revenue'] or 0:,.0f}  부문 {len(segments[k]) if segments[k] else '없음'}")
        if parent and prev_months == 9:
            restate_quarters(fy, parent, last_ytd)
        if parent and prev_months == 9:  # 4분기 = 연간 - 3분기 누적
            k = f"4Q{int(fy) % 100:02d}"
            figs[k] = ff.fourth_quarter(figs[parent], last_ytd, prev_ytd)
            if isinstance(parsed.get(quarter_list[-1][1]), press_6k.PressFiling):
                press_fourth_quarter(figs[k], figs[parent], last_ytd)
            natures[k] = segments[k] = None  # 부문 매출은 표를 만든 뒤 연간 - 1~3분기로 채운다
            if f"3Q{k[2:]}" in cf_blank:
                cf_blank.add(k)
            columns.append({"label": k, "basis": "연결", "source": next(c["source"] for c in columns if c["label"] == parent),
                            "kind": "quarter", "_end": end_of[parent], "parent": parent})
            q_months[k] = 3
            keys.append(k)
            qkeys += (k,)
            past[k] = parent
            print(f"  {k} (연간 - 3분기 누적) 매출 {figs[k]['revenue'] or 0:,.0f}")

    annual_columns, columns = columns, []
    for c in annual_columns:
        columns.append(c)
        keys.append(c["label"])
        if c["label"] in past_ends:
            add_quarters(past_ends[c["label"]], c["label"], c["label"])
    add_quarters(now_ends, str(int(fy_label(fy_end.isoformat())) + 1))  # 1월 초 기말이면 그 전년도가 회계연도
    qfilings = [parsed[end] for _, end in now_ends]

    interim = None if qfilings or not filings else latest_interim(cik, subs, filings[-1].period_end)
    if interim:
        k = interim["label"]
        figs[k] = interim_figures(interim, figs[keys[-1]]["default_tax_rate"])
        natures[k] = None
        last_seg = next((segments[y] for y in reversed(keys) if segments[y]), None)
        segments[k] = interim_segments(interim, last_seg) if last_seg else None
        print(f"  {k} 부문 매출 " + (", ".join(f"{n} {v:,.0f}" for _, n, v in segments[k]) if segments[k] else "없음"))
        columns.append({"label": k, "basis": "연결", "span": f"{interim['months']}개월", "source": interim["url"], "kind": "quarter"})
        keys.append(k)
        qkeys += (k,)
        print(f"  {k} 6-K 보도자료 매출 {figs[k]['revenue']:,.0f}")

    currency = (filings or qfilings)[-1].currency or "USD"
    start_year = int((ends[0] if ends else qfilings[0].period_end)[:4])
    # 시가총액 (주가 통화 -> 재무제표 통화)
    market_cap = None
    try:
        prices, price_ccy = yahoo_daily(ticker, start_year - 1)
        fx = {}
        if price_ccy and price_ccy != currency:
            fx, _ = yahoo_daily(f"{price_ccy}{currency}=X", start_year - 1)

        def convert(day, amount):
            if not fx:
                return amount
            _, rate = _on_or_before(fx, day)
            return amount * rate if rate else None

        for y in keys:
            if y in qkeys:
                continue
            pe = datetime.date.fromisoformat(Facts(filings, end_of[y]).prior_end())
            day, price = _on_or_before(prices, pe)
            shares = figs[y].get("prior_shares")
            ok = day is not None and (pe - day).days < 10 and shares
            figs[y].update(prior_close_date=day.isoformat() if ok else None,
                           prior_close=round(price, 4) if ok else None,
                           prior_mcap=convert(day, price * shares) if ok else None)
            if not ok:
                figs[y]["prior_shares"] = None  # 상장 전: 주가·시가총액과 같이 비움
        last_day = max(prices) if prices else None
        if last_day:
            shares_now = yahoo_shares(ticker)
            value = price_ccy and prices[last_day] * shares_now
            market_cap = {"value": convert(last_day, value), "value_local": value, "currency": price_ccy,
                          "date": last_day.isoformat(), "price": round(prices[last_day], 4), "shares": shares_now}
            print(f"  시가총액 {price_ccy} {value:,.0f} ({last_day} 종가 {prices[last_day]:.3f} × {shares_now:,}주)")
    except Exception as e:  # 주가 조회 실패는 표에 영향 없음
        print(f"  주가 조회 실패 (시가총액 비움): {e}")

    # 같은 부문의 이름이 분기마다 바뀐 경우 (SpaceX: 2분기 'AI' -> 3분기 'SI'(Super Intelligence))
    alias = SEGMENT_ALIASES.get(ticker, {})
    for k in keys:
        if segments.get(k):
            segments[k] = [(s_, alias.get(n, n), v) for s_, n, v in segments[k]]

    def norm(label):
        return re.sub(r"s", "", re.sub(r"[^a-z가-힣 ]", "", label.lower())).replace(" ", "")
    canon = {}
    for k in reversed(keys):
        for _, n, _ in segments.get(k) or []:
            canon.setdefault(norm(n), n)
    for k in keys:
        if segments.get(k):
            segments[k] = [(s_, canon.get(norm(n), n), v) for s_, n, v in segments[k]]
    price_unit = (market_cap or {}).get("currency") or currency
    tables = [ff.valuation_table(keys, figs, qkeys, price_unit)] + ff.build_tables(keys, figs, natures, qkeys, segments,
        "XBRL 사업부문(Operating segments) 매출. 부문 공시가 없으면 제품·서비스별 매출. 6-K 중간기는 보도자료 본문 수치(0.1백만 반올림)", past)
    _adjust_tables(tables[1:], keys, figs, qkeys[0] if qkeys else None)
    q_end = {c["label"]: c.get("_end") for c in columns}
    add_product_rows(tables, ticker, allf, [k for k in keys if q_end.get(k)], q_end, q_months, keys)
    add_split_rows(tables, ticker, allf, keys, q_end, q_months)
    tidy_segment_rows(tables, ticker)
    replace_segment_rows(tables, ticker, allf, keys, q_end, q_months)
    fill_fourth_quarter_segments(tables, keys, past)
    rpo = rpo_table(allf, keys, q_end, ff.previous_columns(keys, qkeys, past))
    if rpo:
        i = next((n for n, t in enumerate(tables) if t["title"] == "손익"), 0)
        tables.insert(i + 1, rpo)
    for t in tables:
        if t["title"].startswith(("FCFF", "FCFE")):
            for r in t["rows"]:
                for k in cf_blank:
                    r["values"][keys.index(k)] = None
    has_nature = any(natures.get(y) for y in keys)
    if not has_nature:  # 10-K는 성격별 비용을 공시하지 않음 (US-GAAP 기능별 손익계산서)
        tables = [t for t in tables if not t["title"].startswith("비용의 성격별")]
    unit_label = {"EUR": "백만유로", "USD": "백만달러"}.get(currency, f"백만 {currency}")
    mcap_note = "직전 회계연도 말 종가 × 그 시점 발행주식수"
    if market_cap and market_cap["currency"] != currency:
        mcap_note += f" ({market_cap['currency']} 주가를 그날 환율로 {currency} 환산)"
    for r in tables[0]["rows"]:
        if r["label"] == "직전연도 말 시가총액":
            r["note"] = mcap_note + ". 상장 전 연도는 비움"
        if r["label"].startswith("직전연도 말 주가"):
            r["note"] = f"직전 회계연도 말 마지막 거래일 종가 ({price_unit}, Yahoo Finance)"
        if r["label"] == "직전연도 말 지배주주자본":
            r["note"] = "자본잠식(음수)이면 ROE·PBR 표시 안 함"
    has_press = any(isinstance(f, press_6k.PressFiling) for f in allf)
    notes = [
        f"금액 단위: {unit_label} ({currency}). 각 연도는 그 해 연차보고서({filings[-1].form if filings else '10-K 없음, 10-Q만'}) XBRL의 당기 금액(as-reported). "
        "'연결·비교' 열은 가장 오래된 보고서의 비교 수치.",
        *(["비용의 성격별 분류 = 매출원가·판매비·관리비·연구개발비 주석의 항목을 성격별로 합산. 검증 행의 '판관비'는 판매비+관리비+연구개발비.",
           "고정비/변동비: 원재료·소모품비, 판매수수료, 운반비 = 변동비 / 종업원급여, 감가상각비, 지급수수료, 외부 용역비, 광고선전비, 기타 = 고정비."]
          if has_nature else ["비용의 성격별 분류(고정비/변동비) 표 없음: 10-K(US-GAAP)는 비용을 기능별(매출원가·판관비·연구개발비)로만 공시."]),
        "차입금 = XBRL 차입금 계정(차입처별 공시가 있으면 차입처별) + 리스부채(US-GAAP은 운용·금융리스 부채 합계). "
        "워런트, 파생상품, 주식으로 결제하는 의무는 '기타 금융부채'로 따로 표시하고 순현금에는 넣지 않음.",
        "운전자본의 매출채권은 기타채권(주주 대여금 등 금융성 채권)을 뺀 금액.",
        *([ff.PAST_QUARTER_NOTE] if past else []),
        *(["분기 열(1Q·2Q·3Q)은 10-Q XBRL의 3개월 값, 순현금·운전자본은 분기말 잔액. 분기 현금흐름은 누적 공시값에서 직전 분기 누적을 빼서 구함. "
           "분기 세율 t는 연초 누적 손익 기준."] if qkeys and not interim and not has_press else []),
        *ff.FCF_NOTES,
    ]
    if has_press:
        notes.append("'보도자료' 분기 열: 분기 XBRL이 없어 6-K 실적 보도자료(감사 전)의 3개월 손익을 읽음. 재무상태·현금흐름은 요약만 있거나 "
                     "연차보고서와 계정 구분이 달라 비워 둠(4분기 현금흐름도 비움).")
    if interim:
        notes.append(f"{interim['label']} 열: 6-K 실적 보도자료(감사 전)의 {interim['months']}개월 누적 값과 {interim['end']} 잔액. "
                     "분기별 XBRL이 없어 보도자료 표를 읽음. 금융수익/비용은 순액(금융손익)만 공시되어 한 줄로 표시, "
                     "지배/비지배 구분이 없어 지배주주순이익 = 당기순이익, 차입금은 금융부채 합계(워런트·전환사채 포함).")
    if market_cap:
        notes.append(f"시가총액: {market_cap['date']} 종가 {market_cap['price']} {market_cap['currency']} × "
                     f"발행주식수 {market_cap['shares']:,}주 (Yahoo Finance)" +
                     (f", {currency} 환산" if market_cap["currency"] != currency else ""))
    return {
        "name": company["name"], "code": ticker, "market": "US", "source": "SEC EDGAR",
        "unit": 1_000_000, "unit_label": unit_label, "decimals": 1, "currency": currency,
        "updated_at": datetime.date.today().isoformat(),
        "market_cap": market_cap, "columns": [{k: v for k, v in c.items() if k != "_end"} for c in columns], "tables": tables, "notes": notes,
    }
