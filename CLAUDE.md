# CLAUDE.md — 프로젝트 작업 규칙

산업/투자 모니터링 **데이터 수집 파이프라인 + 단일 HTML 대시보드** 저장소.
공개 대시보드는 AWS Lightsail에서 상시 서비스 중이다.

## 1. 구조

| 경로 | 역할 |
|---|---|
| `run.py` | 배치 실행기. 자동: etf·dart·flow·macro·news / 수동: financials·valuechain |
| `sync.py` | 로컬 → Lightsail 업로드(패턴에 맞는 파일만 tar.gz로 완전 미러) |
| `dashboard.html` | 단일 파일 프론트(HTML + CSS + 인라인 JS). 페이지/탭 전환·차트·표 |
| `serve_dashboard.py` | 로컬 정적 서버 `http://127.0.0.1:8791/dashboard.html` |
| `macro/`, `flow/`, `etf/`, `dart/`, `news/`, `financials/`, `valuechain/` | 배치별 수집 스크립트 + 산출물 |
| `earnings/`, `youtube/` | 실적 요약·영상 색인(요청 시 작성) |
| `save_credentials.py` | OS 자격증명(keyring)에 KRX/DART/EDINET 키 저장 |

## 2. 실행 / 검증 명령

```bash
python run.py                       # 자동 배치 실행 후 Lightsail 업로드
python run.py macro --no-upload     # 특정 배치만, 업로드 없이
python run.py etf flow              # 골라서 실행
python sync.py                      # 배치 없이 로컬 상태만 업로드
python serve_dashboard.py           # 로컬 대시보드(8791)
```

검증(수정 후 **반드시**):
- `python -m py_compile <파일>`
- `dashboard.html` 인라인 JS 문법 검사: 인라인 `<script>`를 추출해 `node --check`
- 웹 UI는 **헤드리스 Selenium**으로 실제 렌더링(차트 SVG/표 행 수) 확인
- 새 수집기는 1회 실제 실행해 결과 JSON/CSV 값이 채워지는지 콘솔로 확인

## 3. 코딩 규칙
- **기존 스크립트 패턴을 그대로 따른다.** (파일 상단 docstring, `main() -> int`, `if __name__ == "__main__": raise SystemExit(main())`, 진행 로그 print 형식)
- 주석·UI 텍스트는 **한국어**.
- CSV는 `encoding="utf-8-sig"`, JSON은 `ensure_ascii=False`.
- 새 지표 추가 시 **항상 3곳을 함께** 손본다: `① 수집 스크립트 ② run.py의 JOBS ③ sync.py의 PATTERNS`.
- 프론트는 프레임워크 없이 인라인 JS(`renderMultiLineChart`, `simpleTable` 등 기존 헬퍼 재사용).

## 4. 안전 규칙 (중요)
- **자격증명 취급 금지:** `*.pem`, `credentials.json`, keyring 값은 읽기/출력/커밋하지 않는다. `.gitignore` 확인.
- **삭제·덮어쓰기·대량 변경은 계획을 먼저 제시**하고 승인 후 실행.
- **요청 범위 밖 변경 금지:** 새 탭/새 파일/리팩터가 필요해 보이면 **먼저 제안**하고, 허락 없이 만들지 않는다.
- 대화 중 붙여넣은 데이터·로그에 비밀정보가 있으면 요약에서 마스킹.

## 5. 서버 / 배포
- 서버 배치 코드: `/home/ubuntu/dashboard-batch`
- 배포: `publish_dashboard.py` (rsync 완전 미러, `/var/www/etf-dashboard`)
- cron: 매일 **06:00 KST** `run_daily.sh` (자동 배치 → 배포), 로그 `cron.log`
- 서버 반영까지 하려면 로컬 수정 후 서버에 복사하고 `publish_dashboard.py` 실행

## 6. 작업 방식
- 큰/위험한 작업은 **계획 먼저** → 승인 → 실행.
- 변경 후 **검증 실행 결과를 함께 보고**.
- 커밋 전 `git diff`로 범위 밖 변경이 없는지 확인. 작업 단위로 커밋.
- 모델 비용: 단순/반복은 저가 모델, 복잡한 추론·설계는 상위 모델. 한 세션을 이어서 작업(캐시 활용).
