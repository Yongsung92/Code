#!/usr/bin/env bash
# 저장소(main)의 "코드 파일"과 영상 요약(youtube 목록ㆍ요약), 투자 기록(records), 학습 노트(notes), 종목 스크립트 요약(earnings/summary)을 서버 배치 폴더로 옮긴다.
# 그 밖의 데이터 파일(CSV/JSON 산출물, 뉴스 요약)은 건드리지 않는다.
#
# 흐름: 저장소 사본(REPO_DIR)을 main 최신으로 맞춤 -> 파이썬 문법 검사 -> 바뀐 파일만 백업 후 복사
#       -> 저장소에서 지워진 코드 파일은 배치 폴더에서도 지움(이 스크립트가 예전에 배포한 파일만) -> deploy.log
# 문법 검사에 실패하거나 저장소를 받지 못하면 아무것도 바꾸지 않고 exit 1 (배치는 이전 코드로 계속 돌면 된다).
#
# 사용법(run_daily.sh 맨 앞, run.py 전에):
#   bash /home/ubuntu/dashboard-repo/ops/deploy_code.sh || echo "코드 배포 실패: 이전 코드로 계속"
#
# 옮기는 파일(CODE_PATTERNS): *.py, *.sh, dashboard.html, requirements.txt, CLAUDE.md(작업 안내), */prompts/*.txt,
#   설정 CSV(valuechain/financials/earnings 의 companies.csv)
# 영상 요약(CONTENT): youtube/*/manifest.csv, youtube/*/*/index.csv, youtube/*/*/summary/*.txt
#   - 추가ㆍ갱신만 한다. 저장소에서 빠져도 서버에서 지우지 않는다(.deployed_files 에 넣지 않음).
#   - 목록 CSV는 서버 파일에만 있는 행(첫 칸 기준)이 있으면 덮지 않고 건너뛴다(서버 쪽 내용 보호).
#   - 스크립트 전문(youtube/*/*/en|ko/)은 저장소에 없으므로 옮기지 않는다.
# 투자 기록ㆍ학습 노트(CONTENT): records/index.json, records/*.md, notes/index.json, notes/*.md, notes/images/*.png
#   - 영상 요약과 같은 규칙(추가ㆍ갱신만). index.json에 서버에만 있는 항목이 있으면 덮지 않고 건너뛴다.
# 종목 스크립트 요약(CONTENT): earnings/summary/*.txt
#   - 추가ㆍ갱신만 한다. index.json은 복사하지 않고 서버에 있는 요약 파일로 다시 만든다(서버에만 있는 요약도 목록에 남음).
# 서버에만 있는 run_daily.sh, publish_dashboard.py, credentials.json 등은 저장소에 없으므로 그대로 남는다.

main() {
  set -u
  REPO_URL="${REPO_URL:-https://github.com/Yongsung92/Code.git}"
  BRANCH="${BRANCH:-main}"
  REPO_DIR="${REPO_DIR:-/home/ubuntu/dashboard-repo}"
  BATCH_DIR="${BATCH_DIR:-/home/ubuntu/dashboard-batch}"
  PY="${PY:-$BATCH_DIR/venv/bin/python}"
  MANIFEST="$BATCH_DIR/.deployed_files"
  BACKUP_DIR="$BATCH_DIR/deploy_backups"
  log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

  # 1. 저장소 사본을 main 최신으로 (이 사본은 배포 전용이라 로컬 변경 없이 그대로 맞춘다)
  if [ ! -d "$REPO_DIR/.git" ]; then
    git clone -q --branch "$BRANCH" "$REPO_URL" "$REPO_DIR" || { log "저장소 받기 실패"; return 1; }
  fi
  git -C "$REPO_DIR" fetch -q origin "$BRANCH" || { log "저장소 갱신 실패"; return 1; }
  git -C "$REPO_DIR" reset -q --hard "origin/$BRANCH" || { log "저장소 맞추기 실패"; return 1; }
  local commit; commit=$(git -C "$REPO_DIR" log -1 --format='%h %s')

  # 2. 옮길 파일 목록
  local list; list=$(mktemp)
  git -C "$REPO_DIR" -c core.quotepath=off ls-files | grep -E \
    '(\.py$|\.sh$|^dashboard\.html$|^requirements\.txt$|^CLAUDE\.md$|/prompts/[^/]+\.txt$|^(valuechain|financials|earnings)/companies\.csv$)' \
    | grep -vE '^\.claude/' > "$list"
  local content_list; content_list=$(mktemp)
  git -C "$REPO_DIR" -c core.quotepath=off ls-files | grep -E \
    '^(youtube/[^/]+/(manifest\.csv|[^/]+/index\.csv|[^/]+/summary/[^/]+\.txt)|(records|notes)/(index\.json|[^/]+\.md)|notes/images/[^/]+\.png|earnings/summary/[^/]+\.txt)$' > "$content_list"

  # 3. 파이썬 문법 검사 (하나라도 틀리면 배포 안 함)
  local bad=0
  while IFS= read -r f; do
    case "$f" in *.py)
      "$PY" -c 'import ast,sys; ast.parse(open(sys.argv[1],encoding="utf-8-sig").read(), sys.argv[1])' "$REPO_DIR/$f" \
        || { log "문법 오류: $f"; bad=1; } ;;
    esac
  done < "$list"
  if [ "$bad" -ne 0 ]; then rm -f "$list" "$content_list"; log "배포 중단(문법 오류) - $commit"; return 1; fi

  # 4. 바뀐 파일만 백업 후 복사
  local stamp changed=0 changed_list; stamp=$(date +%Y%m%d_%H%M%S); changed_list=$(mktemp)
  while IFS= read -r f; do
    if ! cmp -s "$REPO_DIR/$f" "$BATCH_DIR/$f"; then echo "$f" >> "$changed_list"; fi
  done < "$list"
  # 영상 요약ㆍ투자 기록ㆍ학습 노트: 바뀐 파일만. 목록(CSV, index.json)은 서버에만 있는 항목이 있으면 건너뜀
  local skipped=0
  keys() {
    case "$1" in
      *.json) grep -oE '"file"[[:space:]]*:[[:space:]]*"[^"]*"' "$1" | sed -E 's/^"file"[[:space:]]*:[[:space:]]*//' | sort -u ;;
      *) sed -e '1s/^\xEF\xBB\xBF//' -e 's/\r$//' "$1" | cut -d, -f1 | sort -u ;;
    esac
  }
  while IFS= read -r f; do
    cmp -s "$REPO_DIR/$f" "$BATCH_DIR/$f" && continue
    if [ -f "$BATCH_DIR/$f" ] && [[ "$f" == *.csv || "$f" == *.json ]] \
       && [ -n "$(comm -13 <(keys "$REPO_DIR/$f") <(keys "$BATCH_DIR/$f"))" ]; then
      log "건너뜀(서버에만 있는 항목): $f"; skipped=$((skipped + 1)); continue
    fi
    echo "$f" >> "$changed_list"
  done < "$content_list"
  if [ -s "$changed_list" ]; then
    mkdir -p "$BACKUP_DIR"
    (cd "$BATCH_DIR" && while IFS= read -r f; do [ -f "$f" ] && echo "$f"; done < "$changed_list" \
      | tar -czf "$BACKUP_DIR/code_$stamp.tar.gz" -T - 2>/dev/null)
    while IFS= read -r f; do
      install -D -m 644 "$REPO_DIR/$f" "$BATCH_DIR/$f" && changed=$((changed + 1)) && log "갱신: $f"
    done < "$changed_list"
    ls -1t "$BACKUP_DIR"/code_*.tar.gz 2>/dev/null | tail -n +15 | xargs -r rm -f  # 백업은 최근 14개만
  fi

  # 종목 스크립트 요약이 바뀌었으면 서버 파일 기준으로 목록(index.json)을 다시 만든다
  if grep -q '^earnings/summary/' "$changed_list"; then
    if (cd "$BATCH_DIR" && "$PY" -c 'import sync; sync.write_summary_index()'); then
      log "갱신: earnings/summary/index.json"
    else
      log "earnings/summary/index.json 갱신 실패"
    fi
  fi

  # 5. 저장소에서 지워진 코드 파일 정리 (이 스크립트가 배포했던 파일만)
  local removed=0
  if [ -f "$MANIFEST" ]; then
    while IFS= read -r f; do
      if ! grep -qxF "$f" "$list" && [ -f "$BATCH_DIR/$f" ]; then
        rm -f "$BATCH_DIR/$f" && removed=$((removed + 1)) && log "삭제: $f"
      fi
    done < "$MANIFEST"
  fi
  cp "$list" "$MANIFEST"
  rm -f "$list" "$content_list" "$changed_list"
  log "배포 완료 - $commit (갱신 $changed, 삭제 $removed, 건너뜀 $skipped)"
  return 0
}

# 함수 전체를 먼저 읽은 뒤 실행한다(실행 중 git이 이 파일을 바꿔도 안전하게)
main "$@"
exit $?
