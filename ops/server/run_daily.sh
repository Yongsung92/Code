#!/bin/bash
# 대시보드 자동 배치: 매일 cron이 호출한다. 배치 후 성공/실패와 무관하게
# 성공한 배치의 결과는 대시보드에 반영하고, 실패한 배치는 이전 파일을 유지한다.
set -u
cd /home/ubuntu/dashboard-batch || exit 1
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

# 이전 실행이 아직 돌고 있으면 중복 실행하지 않는다.
exec 9>/tmp/dashboard-batch.lock
if ! /usr/bin/flock -n 9; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] 이미 실행 중이라 건너뜁니다"
  exit 0
fi

echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] 배치 시작"
bash /home/ubuntu/dashboard-repo/ops/deploy_code.sh >> /home/ubuntu/dashboard-batch/deploy.log 2>&1 || echo "코드 배포 실패: 이전 코드로 계속"
/usr/bin/xvfb-run -a /home/ubuntu/dashboard-batch/venv/bin/python -u \
  /home/ubuntu/dashboard-batch/with_credentials.py run.py --no-upload
batch_status=$?
echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] 배치 종료 (exit $batch_status)"

echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] 뉴스 요약 시작"
/usr/bin/timeout 600 /home/ubuntu/dashboard-batch/venv/bin/python -u \
  /home/ubuntu/dashboard-batch/with_credentials.py -u news/summarize_daily.py
summary_status=$?
echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] 뉴스 요약 종료 (exit $summary_status)"

weekly_status=0
if [ "$(date +%u)" -eq 1 ]; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] 주간 뉴스 요약 시작"
  /usr/bin/timeout 600 /home/ubuntu/dashboard-batch/venv/bin/python -u \
    /home/ubuntu/dashboard-batch/with_credentials.py -u news/summarize_weekly.py
  weekly_status=$?
  echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] 주간 뉴스 요약 종료 (exit $weekly_status)"
fi

/home/ubuntu/dashboard-batch/venv/bin/python /home/ubuntu/dashboard-batch/publish_dashboard.py
publish_status=$?
echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] 대시보드 반영 종료 (exit $publish_status)"

# 배치 결과(성공/실패)를 텔레그램으로 알린다. 알림이 실패해도 아래 배치 종료 코드는 바뀌지 않는다.
/home/ubuntu/dashboard-batch/venv/bin/python /home/ubuntu/dashboard-batch/ops/notify_batch.py \
  --env /home/ubuntu/telegram-watch/telegram.env --always \
  --step 배치="$batch_status" --step 뉴스요약="$summary_status" \
  --step 주간요약="$weekly_status" --step 배포="$publish_status" \
  || echo "텔레그램 알림 실패"

if [ "$batch_status" -ne 0 ] || [ "$summary_status" -ne 0 ] || [ "$weekly_status" -ne 0 ] || [ "$publish_status" -ne 0 ]; then
  exit 1
fi
exit 0
