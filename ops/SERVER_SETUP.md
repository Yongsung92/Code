# 서버에서 한 번 해야 하는 설정

저장소만으로는 할 수 없고 Lightsail 서버(`/home/ubuntu`)에서 직접 해야 하는 작업입니다.
비밀 파일(`credentials.json`, `telegram.env`, `*.pem`)은 저장소에 올리지 않습니다.

## 1. 배치 결과 텔레그램 알림 붙이기

2026-12-28 적용됨. `/home/ubuntu/dashboard-batch/run_daily.sh`가 맨 끝 `exit` 앞에서 단계별 종료 코드를 넘겨 알림을 보냅니다.
(전체 내용은 백업본 `ops/server/run_daily.sh` 참고)

```bash
venv/bin/python ops/notify_batch.py --env /home/ubuntu/telegram-watch/telegram.env --always \
    --step 배치=$batch_status --step 뉴스요약=$summary_status \
    --step 주간요약=$weekly_status --step 배포=$publish_status
```

- `--always`라서 정상일 때도 매일 한 번 옵니다. 문제가 있을 때만 받으려면 `--always`를 뺍니다.
- 먼저 `venv/bin/python ops/notify_batch.py --dry-run --always`로 메시지만 확인합니다.
- `telegram.env`의 토큰 이름이 `TELEGRAM_BOT_TOKEN`/`BOT_TOKEN`/`TOKEN`, 채팅 ID 이름이 `TELEGRAM_CHAT_ID`/`CHAT_ID`가 아니면 스크립트의 `TOKEN_KEYS`, `CHAT_KEYS`에 이름을 추가합니다.

## 2. 서버에만 있는 코드 저장소에 올리기

`run_daily.sh`, `publish_dashboard.py`, `/home/ubuntu/telegram-watch`의 `*.py`와 systemd 서비스 파일을
저장소 `ops/server/` 아래로 복사해 커밋합니다. `telegram.env`, `credentials.json`, 상태 JSON(`*_seen.json`, `*_state.json`), `logs/`는 제외합니다.

`run_daily.sh`와 `publish_dashboard.py`는 `ops/server/`에 백업되어 있습니다(2026-12-28). 백업용이라 `deploy_code.sh`가 서버의 실행 파일을 덮어쓰지 않습니다. 서버에서 고치면 여기에도 다시 복사해 커밋합니다.

현재 텔레그램 쪽은 `ops/server/telegram-watch/`(스크립트·채널 설정·`telegram.env.example`)와 `ops/server/systemd/`(유닛 4개)에 백업되어 있습니다.

## 3. 매일 06:00 배치 전에 저장소 코드 받아 오기 (`ops/deploy_code.sh`)

서버의 배포 전용 사본(`/home/ubuntu/dashboard-repo`)을 main 최신으로 맞춘 뒤, **코드 파일만** 배치 폴더로 옮깁니다.
옮기는 것: `*.py`, `*.sh`, `dashboard.html`, `requirements.txt`, `CLAUDE.md`(작업 안내), `*/prompts/*.txt`, `valuechain`ㆍ`financials`ㆍ`earnings`의 `companies.csv`.
영상 요약도 옮깁니다: `youtube/*/manifest.csv`, `youtube/*/*/index.csv`, `youtube/*/*/summary/*.txt`. 추가ㆍ갱신만 하고 서버에서 지우지 않으며, 목록 CSV에 서버에만 있는 행이 있으면 덮지 않고 `deploy.log`에 "건너뜀"으로 남깁니다. 스크립트 전문(`en/`, `ko/`)은 저장소에 없으므로 옮기지 않습니다.
투자 기록(`records/index.json`, `records/*.md`)과 학습 노트(`notes/index.json`, `notes/*.md`, `notes/images/*.png`)도 같은 규칙으로 옮깁니다. `index.json`에 서버에만 있는 항목이 있으면 덮지 않고 "건너뜀"으로 남깁니다.
밸류체인 종목 스크립트 요약(`earnings/summary/*.txt`)도 추가ㆍ갱신만 합니다. `index.json`은 복사하지 않고 서버에 있는 요약 파일로 다시 만듭니다.
데이터 파일(수집 결과 CSV/JSON, 뉴스 요약)과 서버에만 있는 `run_daily.sh`, `publish_dashboard.py`, `credentials.json`은 건드리지 않습니다.

- 파이썬 문법 오류가 있거나 저장소를 받지 못하면 아무것도 바꾸지 않습니다(배치는 이전 코드로 계속).
- 바뀐 파일은 덮기 전에 `deploy_backups/code_날짜.tar.gz`로 백업합니다(최근 14개 보관).
- 결과는 `deploy.log`에 남습니다.

`run_daily.sh`의 run.py 앞에 한 줄을 넣습니다.

```bash
bash /home/ubuntu/dashboard-repo/ops/deploy_code.sh >> /home/ubuntu/dashboard-batch/deploy.log 2>&1 || echo "코드 배포 실패: 이전 코드로 계속"
```

이렇게 하면 PR을 병합하는 것만으로 다음 06:00 배치부터 반영됩니다. 로컬에서 `python sync.py`로 전체 업로드하면 서버의 최신 데이터를 로컬의 오래된 데이터로 덮어쓰므로, 데이터는 서버 배치에 맡깁니다.
