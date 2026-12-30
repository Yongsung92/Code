"""
분기 XBRL이 없는 미국 상장 해외기업(20-F 제출사)의 분기 손익: 6-K 실적 보도자료의 손익계산서 표를 읽는다 (edgar.py가 호출).

보도자료마다 표 모양이 달라(3개월 열 위치, 위안/달러 두 통화, 백만/천 단위) 열 머리글을 펼쳐
'그 분기 말로 끝나는 3개월 + 보고통화' 열을 찾고, 행 이름을 XBRL 태그 이름으로 바꿔 edgar.Filing처럼 쓴다.
  - 단위는 최근 연간 매출과 자릿수를 비교해 정한다.
  - 매출 - 매출원가 = 매출총이익이 안 맞으면 잘못 읽은 것으로 보고 버린다.
  - 재무상태ㆍ현금흐름은 요약만 있거나 연차보고서와 계정 구분이 달라 읽지 않는다 (그 칸은 비움).
"""
import datetime
import re

from bs4 import BeautifulSoup

COMPANIES = {"SPOT", "BABA", "PDD", "BIDU", "TCOM", "SE", "CAMT", "NVMI"}

OWNER = r"^net (income|loss|profit).*attributable to (?!.*(non-?controlling|mezzanine|ordinary shareholders$))"
# (XBRL 태그, 행 이름 정규식 목록(앞이 우선), 비용이라 절댓값으로 읽나)
ROWS = [
    ("Revenues", (r"^net revenues?$", r"^total (net )?revenues?$", r"^revenues?$"), False),
    ("CostOfRevenue", (r"^total costs? of (revenues?|sales)$", r"^costs? of (revenues?|sales)$", r"^cost of goods sold$"), True),
    ("GrossProfit", (r"^gross profit$",), False),
    ("SellingAndMarketingExpense", (r"^(sales|selling) and marketing( expenses?)?$",), True),
    ("GeneralAndAdministrativeExpense", (r"^general and administrative( expenses?)?$",), True),
    ("SellingGeneralAndAdministrativeExpense", (r"^selling, general and administrative( expenses?)?$",), True),
    ("ResearchAndDevelopmentExpense", (r"^(research|product) (and )?development( expenses?)?(, net)?$",), True),
    ("OperatingIncomeLoss", (r"^operating (income|profit|loss)$", r"^(income|profit|loss) from operations$"), False),
    ("InvestmentIncomeInterest", (r"^interest (and investment )?income(, net)?$", r"^finance income$"), False),
    ("InterestExpense", (r"^interest expenses?$", r"^finance costs?$"), True),
    ("IncomeLossFromEquityMethodInvestments", (r"^(share of (results|earnings|losses)|equity in) .*",), False),
    ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
     (r"^(income|profit|loss) before .*tax.*",), False),
    ("ProfitLoss", (r"^net (income|profit|loss)( for the period)?$",), False),
    ("NetIncomeLoss", (OWNER, r"^net (income|loss|profit).*attributable to .+'s ordinary shareholders$"), False),
]


def _label(text: str) -> str:
    """각주 번호ㆍ'(loss)' 같은 부호 병기를 뗀 소문자 행 이름."""
    s = text.lower().replace("’", "'")
    s = re.sub(r"\((loss|losses|income|expenses?)\)\s*/\s*", "", s)  # (loss)/income -> income
    s = re.sub(r"\bloss\s*/\s*\(?(income|profit)\)?", r"\1", s)
    s = re.sub(r"/?\s*\((loss|losses|income|profit|expenses?)\)|/\(?(loss|losses|income|profit)\)?", " ", s)
    s = re.sub(r"\(\s*[\d,\s]+\s*\)|\*", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" :-")
    return re.sub(r" ,", ",", s)


def _number(text: str):
    t = text.replace(",", "").replace("$", "").replace("€", "").replace("RMB", "").strip()
    if t in ("-", "—", "–"):
        return 0.0
    m = re.fullmatch(r"(\()?\s*(-?\d+(?:\.\d+)?)\s*\)?", t)
    return (-1 if m.group(1) else 1) * float(m.group(2)) if m else None


def _grid(table) -> list:
    """colspan을 펼친 [[칸 글자]]."""
    rows = []
    for tr in table.find_all("tr"):
        row = []
        for c in tr.find_all(["td", "th"], recursive=False):
            text = re.sub(r"\s+", " ", c.get_text(" ", strip=True).replace("\xa0", " ").replace("\u200b", "")).strip()
            row += [text] * int(c.get("colspan") or 1)
        rows.append(row)
    return rows


def _read_table(grid: list, wanted) -> dict:
    """열 머리글이 wanted(머리글 글자)를 만족하는 열의 {태그: 값}. 손익계산서가 아니면 {}."""
    def is_data(row):
        name = next((c for c in row if c), "")
        return re.search(r"[A-Za-z]{4}", name) and _number(name) is None and any(
            _number(c) is not None and not re.fullmatch(r"(19|20)\d\d", c) for c in row if c != name)
    first = next((i for i, r in enumerate(grid) if is_data(r)), None)
    if first is None:
        return {}
    width = max(len(r) for r in grid)
    head = []
    for j in range(width):
        parts = []
        for r in grid[:first]:
            if j < len(r) and r[j] and r[j] not in parts:
                parts.append(r[j])
        head.append(" ".join(parts))
    cols = [j for j in range(width) if wanted(head[j])]
    order = order_hint = None  # (몇 번째 숫자, 한 줄의 숫자 개수)
    filled = [r for r in grid[first:] if any(_number(c) is not None for c in r)]
    if cols and sum(any(_number(r[j]) is not None for j in cols if j < len(r)) for r in filled) < len(filled) / 2:
        # 머리글 칸과 숫자 칸이 어긋난 표 (Trip.com 2026-06): 머리글 순서와 숫자 순서로 맞춘다
        leaf = next((r for r in reversed(grid[:first]) if sum(bool(re.search(r"20\d\d", c)) for c in r) > 1), [])
        starts = [j for j, c in enumerate(leaf) if c and (j == 0 or leaf[j - 1] != c)]
        hits = [i for i, j in enumerate(starts) if any(k >= j for k in cols if k < len(leaf) and leaf[k] == leaf[j]
                                                       and all(leaf[m] == leaf[j] for m in range(j, k + 1)))]
        order = (hits[0], len(starts)) if hits else None
    if not cols:
        return {}
    lines = []  # (행 이름, 값)
    for r in grid[first:]:
        spots = [(j, _number(c)) for j, c in enumerate(r) if _number(c) is not None]
        value = None if order else next((v for j, v in spots if j in cols), None)
        if value is not None:
            place = [j for j, _ in spots].index(next(j for j, _ in spots if j in cols))
            order_hint = (place, len(spots))
        elif (order or order_hint) and len(spots) == (order or order_hint)[1]:
            value = spots[(order or order_hint)[0]][1]  # 괄호 붙은 음수만 옆 칸에 있는 표 (Alibaba)
        name = next((c for c in r if c and _number(c) is None and re.search(r"[A-Za-z]{3}", c)), "")
        if value is not None:
            lines.append((_label(name), value))
        if re.match(r"net (income|loss|profit).*per |(earnings|loss).* per ", _label(name)):
            break  # 주당순이익부터는 손익 항목이 아니다
    out = {}
    for tag, patterns, expense in ROWS:
        for p in patterns:
            hit = next((v for n, v in lines if re.search(p, n)), None)
            if hit is not None:
                out[tag] = abs(hit) if expense else hit
                break
    if "Revenues" not in out:  # 합계 줄에 이름이 없는 표 (Sea): 첫 합계 = 매출, 다음 합계 = 매출원가
        totals = [v for n, v in lines if not n]
        if len(totals) >= 2:
            out["Revenues"], out["CostOfRevenue"] = totals[0], abs(totals[1])
    if "Revenues" not in out or "OperatingIncomeLoss" not in out or not ("ProfitLoss" in out or "NetIncomeLoss" in out):
        return {}
    if "CostOfRevenue" in out and "GrossProfit" in out and \
            abs(out["Revenues"] - out["CostOfRevenue"] - out["GrossProfit"]) > abs(out["Revenues"]) * 0.002 + 2:
        return {}
    return out


def read_release(html: str, end: str, months: int, currency: str) -> tuple:
    """(3개월 손익, 연초 누적 손익). 표에 적힌 단위 그대로. 못 찾으면 빈 사전."""
    d = datetime.date.fromisoformat(end)
    month, spans = d.strftime("%B"), {3: r"(three months|quarter)", 6: r"six months", 9: r"nine months", 12: r"(year|twelve months)"}

    def wanted(span):
        def test(head):
            if currency != "USD" and re.search(r"US\s?\$|USD", head):
                return False  # 달러 편의환산 열
            m = re.search(spans[span] + r"\s+ended\s+" + month + r"\s+" + str(d.day) + r"\b(.*)", head, re.I)
            return bool(m) and str(d.year) in m.group(m.lastindex)
        return test
    quarter, ytd = {}, {}
    for table in BeautifulSoup(html, "lxml").find_all("table"):
        if table.find("table"):
            continue
        grid = _grid(table)
        if len(grid) < 8:
            continue
        for kept, span in ((quarter, 3), (ytd, months)):
            if span == months == 3 and kept is ytd:
                continue
            new = _read_table(grid, wanted(span))
            if not kept or new.get("Revenues") == kept["Revenues"]:  # 요약표 뒤에 나오는 전체 손익계산서로 빈 항목을 채운다 (Sea)
                for tag, v in new.items():
                    kept.setdefault(tag, v)
    for part in (quarter, ytd):
        if "ProfitLoss" in part and "NetIncomeLoss" in part:
            part["NetIncomeLossAttributableToNoncontrollingInterest"] = part["ProfitLoss"] - part["NetIncomeLoss"]
    return quarter, ytd


class PressFiling:
    """edgar.Filing과 같은 모양(facts, dim_facts, period_end, url, form)의 보도자료 한 건."""
    form, basis = "6-K", "보도자료"

    def __init__(self, url: str, end: str, currency: str):
        self.url, self.period_end, self.currency = url, end, currency
        self.facts, self.dim_facts = {}, {}


def quarters(cik: int, subs: list, start: datetime.date, currency: str, annual_revenue: float) -> list:
    """직전 회계연도 말(start) 뒤 1~3분기의 PressFiling 목록. 분기가 빠지면 거기서 멈춘다."""
    import edgar
    out, total = [], {}
    for n in (1, 2, 3):
        after = start + datetime.timedelta(days=1)
        month = after.month - 1 + 3 * n  # 다음 달 1일에서 하루를 빼 분기 말
        end = datetime.date(after.year + month // 12, month % 12 + 1, 1) - datetime.timedelta(days=1)
        found = None
        window = (end + datetime.timedelta(days=10)).isoformat(), (end + datetime.timedelta(days=100)).isoformat()
        for f in sorted((f for f in subs if f["form"] == "6-K" and window[0] <= f["date"] <= window[1]), key=lambda f: f["date"]):
            acc = f["accession"].replace("-", "")
            for name in edgar.filing_index(cik, f["accession"]):
                if not name.endswith(".htm") or re.fullmatch(r"R\d+\.htm", name) or "index" in name:
                    continue
                html = edgar.sec_get(edgar.filing_url(cik, f["accession"], name), f"edgar_{acc}_{name}")
                if len(html) < 40_000:  # 실적 보도자료는 표가 많아 이보다 크다
                    continue
                q, ytd = read_release(html, end.isoformat(), 3 * n, currency)
                if q or (ytd and total):
                    found = (edgar.filing_url(cik, f["accession"], name), q, ytd)
                    break
            if found:
                break
        if not found:
            break
        url, q, ytd = found
        revenue = (q or ytd).get("Revenues")
        scale = next((s for s in (1, 1e3, 1e6) if revenue and 0.1 <= revenue * s * 4 / annual_revenue <= 10), None)
        if scale is None:
            print(f"  {end} 보도자료 매출 {revenue} 단위를 정하지 못함 -> 제외")
            break
        # 3개월 표에 없는 항목(Sea: 세전이익ㆍ지배주주순이익)은 누적에서 직전 분기까지를 뺀다
        values = {tag: v * scale for tag, v in q.items()}
        for tag, v in ytd.items():
            if tag not in values and (n == 1 or tag in total):
                values[tag] = v * scale - total.get(tag, 0)
        total = {tag: total.get(tag, 0) + v for tag, v in values.items() if n == 1 or tag in total}
        P = PressFiling(url, end.isoformat(), currency)
        q_start = datetime.date(end.year - (end.month < 3), (end.month - 3) % 12 + 1, 1)
        for tag, v in values.items():
            P.facts[tag] = {(q_start.isoformat(), P.period_end): v}
        for tag, v in total.items():
            P.facts.setdefault(tag, {})[(after.isoformat(), P.period_end)] = v
        out.append(P)
    return out
