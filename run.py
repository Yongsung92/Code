"""
대시보드 데이터 배치 실행기. 서버에서는 매일 06:00 cron(run_daily.sh)이 돌리고, 로컬에서는 필요할 때 직접 실행한다.

  python run.py                  # 자동 배치 실행 후 Lightsail 업로드
  python run.py etf flow         # 골라서 실행 후 업로드
  python run.py dart --no-upload # 실행만 하고 업로드는 안 함
  python run.py upload           # 배치 없이 지금 로컬 상태를 업로드만

자동 배치(매일 06:00 서버 cron): etf, dart, flow, macro, news, valuechain, financials, themes, manager
manager(가상 주식 매니저)는 다른 배치가 모은 이익ㆍ뉴스를 읽으므로 맨 뒤에 돈다.
financials는 증분 갱신: 새 정기공시(10-K/10-Qㆍ사업/분기보고서 등)가 확인된 기업만 다시 만들고,
나머지는 시가총액만 갱신한다.

서버 run_daily.sh는 이 자동 배치 뒤에 news/summarize_daily.py(전날 뉴스 LLM 요약)와
월요일에만 news/summarize_weekly.py(지난주 요약)를 실행하고 publish_dashboard.py로 공개 반영한다.
실적 콜ㆍ미팅 요약(earnings/summarize_earnings.py)과 영상 색인(youtube/person_transcripts.py)은
전사 원문이 로컬에만 있어 수동으로 돌린다. 배치가 끝나면 '요약 대기' 기업을 알려 준다.

출력은 화면에 보여주면서 각 폴더의 run.log에도 쌓는다. 배치 하나가 실패해도 나머지는
계속 돌고, 업로드는 지금 로컬에 있는 파일 기준으로 진행한다(실패한 배치는 이전 데이터 유지).
"""
import argparse
import datetime
import glob
import json
import os
import re
import subprocess
import sys

import sync

CODE_DIR = os.path.dirname(os.path.abspath(__file__))

JOBS = {
    # ETF는 내부에서 time -> ace_life -> time_ai -> koact_power -> koact 순으로 돈다(fetch_etf.py 참고).
    "etf": ["etf/fetch_etf.py"],
    "dart": ["dart/insider_buy_tracker.py", "dart/ir_tracker.py"],
    "flow": ["flow/fetch_flow.py"],
    "macro": ["macro/fetch_macro.py", "macro/fetch_indicators.py", "macro/fetch_breadth.py", "macro/fetch_fedwatch.py", "macro/fetch_rpo.py", "macro/fetch_rpo_customers.py", "macro/fetch_ai_capex.py", "macro/fetch_global.py", "macro/fetch_factset.py", "macro/fetch_openrouter.py", "macro/fetch_ai_arr.py", "macro/fetch_tw_monthly_rev.py", "macro/fetch_theme_relative.py"],
    "financials": ["financials/fetch_financials.py"],
    "news": ["news/fetch_news.py"],
    "valuechain": ["valuechain/fetch_valuechain.py", "earnings/fetch_transcript_status.py"],
    "themes": ["market/fetch_themes.py", "market/fetch_us_themes.py"],
    "manager": ["manager/run_manager.py"],
    "transcripts": ["earnings/check_transcripts.py"],
}

# 매일 자동으로 도는 배치. financials는 증분 갱신 방식으로 함께 돈다.
AUTO_JOBS = ["etf", "dart", "flow", "macro", "news", "valuechain", "financials", "themes", "manager"]


PARTIAL = {}  # 스크립트는 성공(exit 0)했지만 일부 항목이 실패한 줄 {스크립트: [줄]}


STATUS_PATH = os.path.join(CODE_DIR, "batch_status.json")  # 배치 결과 요약(ops/notify_batch.py가 읽음, 커밋ㆍ공개 안 함)


def write_status(jobs: list, failed: list, pend: list) -> None:
    """이번 실행 결과를 batch_status.json으로 남긴다: 실패 배치, 부분 실패, 요약 대기, 오래된 데이터 파일."""
    now = datetime.datetime.now()
    stale = []
    for rel in sync.collect_files():
        if rel == "dashboard.html" or "/summary/" in rel or rel.startswith(("youtube/", "notes/", "records/", "financials/data/")):
            continue  # 손으로 쓰거나 바뀔 때만 다시 만드는 파일은 날짜로 판단하지 않는다
        age = (now.timestamp() - os.path.getmtime(os.path.join(CODE_DIR, rel))) / 86400
        if age >= 3:
            stale.append({"file": rel, "days": round(age, 1)})
    stale.sort(key=lambda x: -x["days"])
    status = {
        "finished_at": now.strftime("%Y-%m-%d %H:%M"),
        "jobs": jobs,
        "failed": failed,
        "partial": {k: {"count": len(v), "lines": v[:5]} for k, v in PARTIAL.items()},
        "pending_summaries": pend,
        "stale_files": stale,
    }
    try:
        with open(STATUS_PATH, "w", encoding="utf-8") as f:
            json.dump(status, f, ensure_ascii=False, indent=1)
    except OSError as e:
        print(f"batch_status.json 저장 실패: {e}")


LOG_MAX_BYTES = 512 * 1024   # run.log가 이보다 커지면
LOG_KEEP_BYTES = 256 * 1024  # 마지막 이만큼만 남기고 자른다(로그가 끝없이 쌓이지 않게)


def trim_log(path: str) -> None:
    """run.log가 LOG_MAX_BYTES를 넘으면 최근 LOG_KEEP_BYTES만 남긴다(줄 경계에서 자름)."""
    try:
        if os.path.getsize(path) <= LOG_MAX_BYTES:
            return
        with open(path, "rb") as f:
            f.seek(-LOG_KEEP_BYTES, os.SEEK_END)
            tail = f.read()
        cut = tail.find(b"\n")
        with open(path, "wb") as f:
            f.write(tail[cut + 1:] if cut >= 0 else tail)
    except OSError:
        pass


def run_script(rel_path: str) -> bool:
    script_dir, script = os.path.split(os.path.join(CODE_DIR, rel_path))
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    log_path = os.path.join(script_dir, "run.log")
    trim_log(log_path)
    with open(log_path, "a", encoding="utf-8") as log:
        def out(line: str) -> None:
            print(line, end="", flush=True)
            log.write(line)

        out(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] === {script} 시작 ===\n")
        proc = subprocess.Popen(
            [sys.executable, script], cwd=script_dir, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
        )
        for line in proc.stdout:
            out(line)
            if "실패" in line and "===" not in line:
                PARTIAL.setdefault(script, []).append(line.strip())
        ok = proc.wait() == 0
        out(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] === {script} "
            f"{'완료' if ok else f'실패 (exit {proc.returncode})'} ===\n")
    return ok


def pending_summaries() -> list:
    """밸류체인 summary=Y 해외 기업 중 최근 실적 발표 뒤 요약이 없는 곳 (대시보드 '요약 대기'와 같은 기준)."""
    try:
        with open(os.path.join(CODE_DIR, "valuechain", "valuechain.json"), encoding="utf-8") as f:
            companies = json.load(f)["companies"]
        with open(os.path.join(CODE_DIR, "earnings", "transcript_status.json"), encoding="utf-8") as f:
            status = json.load(f).get("items", {})
    except (OSError, ValueError, KeyError):
        return []
    latest = {}
    for path in glob.glob(os.path.join(CODE_DIR, "earnings", "summary", "*.txt")):
        m = re.fullmatch(r"(.+)_(\d{4}-\d{2}-\d{2})(_\d+)?\.txt", os.path.basename(path))
        if not m:
            continue
        latest[m.group(1)] = max(latest.get(m.group(1), ""), m.group(2))
    out, seen = [], set()
    for c in companies:
        if c.get("summary") != "Y" or c.get("country") == "한국":
            continue
        ticker = c["ticker"]
        if ticker in seen:  # 여러 세그먼트에 중복 등록된 티커는 한 번만 알린다.
            continue
        seen.add(ticker)
        last, have = c.get("last_earnings") or "", latest.get(ticker, "")
        if not last:
            continue
        due = (datetime.date.fromisoformat(last) - datetime.timedelta(days=3)).isoformat()
        if have and have >= due:
            continue
        # 실적 콜 전문이 실제로 게시된 기업만 요약 대기로 알린다.
        st = status.get(ticker) or {}
        if st.get("available") and (st.get("target_date") or st.get("date")) == last:
            out.append(f"{c['name']}({ticker}) {last}")
    return out


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("jobs", nargs="*", metavar="JOB",
                        help=f"{', '.join(JOBS)} 또는 upload (생략하면 전체)")
    parser.add_argument("--no-upload", action="store_true", help="Lightsail 업로드를 건너뜀")
    args = parser.parse_args()

    unknown = [j for j in args.jobs if j not in JOBS and j != "upload"]
    if unknown:
        parser.error(f"알 수 없는 배치: {', '.join(unknown)}")
    jobs = [j for j in args.jobs if j != "upload"] if args.jobs else list(AUTO_JOBS)

    failed = [job for job in jobs if not all([run_script(s) for s in JOBS[job]])]
    if failed:
        print(f"실패한 배치: {', '.join(failed)}")

    for script, lines in PARTIAL.items():
        print(f"[부분 실패] {script}: {len(lines)}건")
        for line in lines[:15]:
            print(f"  {line}")
        if len(lines) > 15:
            print(f"  ... 외 {len(lines) - 15}건 (run.log 참고)")
    pend = pending_summaries()
    print(f"요약 대기 {len(pend)}곳" + (": " + ", ".join(pend) if pend else ""))

    if not args.no_upload and not sync.main():
        failed.append("upload")
    write_status(jobs, failed, pend)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
