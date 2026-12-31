"""
Lightsail 공개 대시보드(http://54.117.165.207/dashboard.html)를 로컬과 똑같이 맞춘다.

dashboard.html이 읽는 파일만 골라 tar.gz 하나로 묶어 SSH 연결 한 번으로 올리고,
서버에서는 새 폴더에 풀어 기존 폴더와 통째로 바꿔치기한다. 그래서
  - 로컬에서 지운 파일은 서버에서도 사라지고(완전 미러),
  - 업로드 도중 실패해도 서버의 기존 대시보드는 그대로 남는다.

유튜브 en/ko 스크립트 전문은 저작권 있는 원 콘텐츠라 절대 올리지 않는다
(index.csv, manifest.csv, summary/ 직접 요약본만 올림).

사용법: python sync.py
"""
import glob
import os
import subprocess
import sys
import tarfile
import time

CODE_DIR = os.path.dirname(os.path.abspath(__file__))
SERVER_HOST = "ubuntu@54.117.165.207"
SERVER_PATH = "/var/www/etf-dashboard"
KEY_PATH = os.path.join(CODE_DIR, "LightsailDefaultKey-ap-northeast-2.pem")
TIMEOUT_SEC = 600  # 네트워크가 느린 날(2026-11-24) 120초로는 부족했음

# dashboard.html이 fetch하는 파일들 (CODE_DIR 기준 glob 패턴)
PATTERNS = [
    "dashboard.html",
    "etf/*_holdings_timeseries.csv",
    "dart/insider_buys.csv",
    "dart/ir_events.csv",
    "dart/ir_mcap.json",
    "valuechain/valuechain.json",
    "notes/index.json",
    "notes/*.md",
    "notes/images/*.png",
    "records/index.json",
    "records/*.md",
    "earnings/summary/*.txt",
    "earnings/summary/index.json",
    "earnings/transcript_status.json",
    "flow/kospi_rsi.csv",
    "flow/kosdaq_rsi.csv",
    "flow/credit_balance.csv",
    "macro/nasdaq.csv",
    "macro/baa10y.csv",
    "macro/fedfunds.csv",
    "macro/ust10y.csv",
    "macro/copper.csv",
    "macro/nasdaq_ad.csv",
    "macro/fedwatch.json",
    "macro/btc_gold.csv",
    "macro/sp500_drawdown.json",
    "macro/cb_rates.json",
    "macro/factset.csv",
    "macro/ai_capex.json",
    "macro/rpo.json",
    "macro/rpo_customers.json",
    "macro/hy_spread.csv",
    "macro/us_indicators.csv",
    "macro/openrouter.json",
    "macro/token_index.json",
    "macro/ai_arr.json",
    "macro/tw_monthly_rev.json",
    "macro/theme_relative.json",
    "market/naver_themes.json",
    "market/us_themes.json",
    "news/news_index.json",
    "news/summary/*.txt",
    "financials/manifest.json",
    "financials/data/*.json",
    "youtube/*/manifest.csv",
    "youtube/*/*/index.csv",
    "youtube/*/*/summary/*.txt",
]

# 새 폴더에 풀고 -> 기존 폴더와 교체 (중간에 실패하면 기존 폴더는 그대로)
REMOTE_CMD = f"""set -e
D={SERVER_PATH}; N="$D.new"
sudo rm -rf "$N" "$D.old"; sudo install -d -o "$(id -un)" "$N"
tar -xzf - -C "$N"
if [ -d "$D" ]; then sudo mv "$D" "$D.old"; fi
sudo mv "$N" "$D"; sudo rm -rf "$D.old"
"""


def write_summary_index() -> None:
    """earnings/summary/TICKER_YYYY-MM-DD[_n].txt 목록 -> index.json
    {티커: [{"file": "YYYY-MM-DD[_n]", "date": "YYYY-MM-DD", "kind": "실적 콜"|"탐방"|...}, 최신순]}
    (브라우저는 폴더 목록을 못 보므로 '과거 실적' 탭이 이 목록을 읽는다.
     요약 첫 줄이 [탐방] 같은 꼬리표면 그게 종류, 없으면 실적 콜)"""
    import json
    import re
    idx = {}
    for path in glob.glob(os.path.join(CODE_DIR, "earnings", "summary", "*.txt")):
        m = re.fullmatch(r"(.+)_((\d{4}-\d{2}-\d{2})(_\d+)?)\.txt", os.path.basename(path))
        if not m:
            continue
        with open(path, encoding="utf-8-sig") as f:
            first = f.readline().strip()
        t = re.fullmatch(r"\[(.+?)\]", first)
        idx.setdefault(m.group(1), []).append({"file": m.group(2), "date": m.group(3),
                                                "kind": t.group(1) if t else "실적 콜"})
    for k in idx:
        idx[k].sort(key=lambda e: e["file"], reverse=True)
    with open(os.path.join(CODE_DIR, "earnings", "summary", "index.json"), "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False, sort_keys=True)


def collect_files() -> list:
    files = set()
    for pattern in PATTERNS:
        for path in glob.glob(os.path.join(CODE_DIR, pattern)):
            files.add(os.path.relpath(path, CODE_DIR).replace(os.sep, "/"))
    return sorted(files)


def _world_readable(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.mode = 0o755 if info.isdir() else 0o644
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


def main() -> bool:
    """업로드. 네트워크가 잠깐 끊기면(OSError: Invalid argument / BrokenPipe) 최대 3번까지 다시 시도한다."""
    for attempt in range(3):
        try:
            if _upload_once():
                return True
        except OSError as e:
            print(f"업로드 중 연결 오류({e}) -> 다시 시도 {attempt + 1}/3")
        time.sleep(5 * (attempt + 1))
    return False


def _upload_once() -> bool:
    if not os.path.exists(KEY_PATH):
        print(f"SSH 키를 찾을 수 없습니다: {KEY_PATH}")
        return False
    write_summary_index()
    files = collect_files()
    if "dashboard.html" not in files:
        print("dashboard.html이 없어 업로드하지 않습니다.")
        return False

    proc = subprocess.Popen(
        ["ssh", "-i", KEY_PATH, "-o", "StrictHostKeyChecking=accept-new",
         "-o", "ConnectTimeout=30", SERVER_HOST, REMOTE_CMD],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        with tarfile.open(fileobj=proc.stdin, mode="w|gz") as tar:
            for rel in files:
                tar.add(os.path.join(CODE_DIR, rel), arcname=rel, filter=_world_readable)
        proc.stdin.close()
        _, err = proc.communicate(timeout=TIMEOUT_SEC)
    except (OSError, subprocess.TimeoutExpired) as e:
        proc.kill()
        _, err = proc.communicate()
        print(f"업로드 실패: {e} {err.decode('utf-8', 'replace').strip()}")
        return False

    if proc.returncode != 0:
        print(f"업로드 실패: {err.decode('utf-8', 'replace').strip()}")
        return False
    print(f"Lightsail 업로드 완료: 파일 {len(files)}개")
    return True


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
