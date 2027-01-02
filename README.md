<div align="center">

# 📈 StockAnalyzer

**한국·미국 주식 통합 분석 웹앱**
*종목 종합 분석 · 시총가중 섹터맵 & 테마 버블맵 · 발굴(스크리너·추세 셋업·공시·테마 뉴스) · 모의투자와 랭킹 · 멀티 AI 봇 5종 가상 매매 · PWA 모바일 푸시*

[![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Flask-3.1-000000?logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![PWA](https://img.shields.io/badge/PWA-Ready-5A0FC8?logo=pwa&logoColor=white)](https://web.dev/progressive-web-apps/)

</div>

> ⚠️ 이 서비스의 분석, AI 해설, 매수·매도 구간, AI 봇 신호와 가상 수익률은 참고·알고리즘 검증용 정보이며 투자 권유가 아닙니다.

---

## 주요 기능

| 기능 | 설명 |
|---|---|
| 🔍 **종목 종합 분석** | 캔들·볼린저·일목·이동평균·RSI·MACD·ADX·OBV 차트, 종합 점수(기술 게이지 55% + 펀더멘털 퀄리티·가치·성장 45% + 매크로 ±6), 진입·손절·목표 구간과 손익비(1.5 미만이면 회피), DCF 적정가, 애널리스트 의견, 실적·배당 일정, 국내 외국인·기관 수급, 공매도(국내 순보유잔고 · 미국 short interest), 내부자 거래. 지금 걸려 있는 발굴 기준 배지, 추세 점수(차트 · 모멘텀 · 재무)와 변동성 등급. 파는 방법 선택(`추세 끝까지` 50일선 이탈 매도 \| `짧게 팔기` 목표가 · 손절가) |
| 🤖 **AI 해설 (통합 호출 + 캐싱)** | 종목당 한 번의 AI 호출로 등락 사유·밸류에이션 코멘트·영문 뉴스 번역을 함께 생성. 결과는 DB(`ai_cache`)와 메모리에 캐시. Gemini(가벼운 모델 우선 자동 선택) → 한도 초과 시 Groq → 선택적 백업 공급자 순으로 폴백 |
| 🗺 **시황 대시보드** | KOSPI·KOSDAQ·환율·S&P 500·나스닥·VIX, 거시 국면(10년물·금·달러) + 선행지표 3종(장단기 금리차·하이일드 스프레드·구리/금), 시장 폭(누적 A/D 다이버전스), 오늘의 급등락 |
| 🧩 **섹터맵 & 세부 테마 버블맵** | 한국 350 · 미국 569종목을 섹터별 **시가총액 가중 등락률**로 집계. 한 종목 비중은 **20% 상한(Capped-Weight)**, 초과분은 나머지에 시총 비례로 재분배(유효 5종목 이하는 동일 가중). `[오늘 \| 20일]` 트리맵(면적 = 섹터 시총)과 `[테마]` **SVG 버블맵**(한국 20 · 미국 12개 세부 테마, 테마당 대표주 5~10종목). 테마 수익률은 `N ≥ 7` 최고·최저 제외 절사평균, `N ≤ 6` 중앙값. 뉴스 급증 테마는 이중 링 표시, 클릭하면 구성 종목과 동반 상승률(`상승 M/N`) 드릴다운 |
| 🔎 **발굴 › 종목 스크리너 · 종목 비교** | 프리셋 9종(우량주 과매도 · 추세 돌파+수급(미국) · 저평가 가치주 · 당일 모멘텀(미국) · AI 봇 최근 신호 · 연속 어닝 Beat · 외인·기관 쌍끌이 · 공매도 스퀴즈 · 🧭 주도 섹터)과 세부 필터. 2~3종목을 상대 수익률 차트와 항목별 비교 표로 나란히 비교 |
| 📈 **발굴 › 추세 셋업** | 장 마감 배치가 전체 887종목의 Stage2·BB 수축/돌파·OBV·상대강도·52주 신고가·펀더멘탈 점수와 **돌파 기준가**를 확정, 장중에는 섹터맵 15분 시세로 **⚡ 장중 돌파** 표시. 유효 셋업만(최종 60점↑ · 최소 거래대금 · 종가 > 60일선), 기본 목록은 **60점↑ 흑자** 점수순(`모두 보기` 전환), 상태는 돌파 전 · 막 진입 · 진행 중 · 꺾임(매도선 = 종가 50일선 이탈), 선행지표 가산(주도 섹터 · 쌍끌이 · 어닝 Beat)과 경고(실적 임박 · 주의 공시 · 과열) |
| 📰 **발굴 › 공시·수주 레이더** | DART 공급계약·자사주·유상증자·임원 내부자 매수/매도, SEC Form 4·8-K. 30일 보관, 검색과 '내 종목만' 필터, 보유·관심종목 알림 |
| 🔥 **발굴 › 테마 뉴스 급증 레이더** | 32개 테마별 Google 뉴스 RSS 건수를 직전 평일 **최대 7일 평균 대비 버즈 배수**로 비교 → 재료 급등 · 약세 주의 · 관심 집중. 평소 2.5배 이상이면 종목 상세 AI 인사이트와 AI 봇 검증 프롬프트에 반영 |
| 🌅 **발굴 › 한국 장전 뉴스 브리핑** | 한국 거래일 **08:40 KST** 이후 하루 1번 자동 생성. 직전 거래일 마감 ~ 당일 08:40 사이 테마 뉴스 헤드라인 + DART 공시(+ 부족하면 RSS 보충)를 합쳐 AI가 핵심 기사를 고르고 `신규 · 연속 · 업종 파급` 태그와 섹터·종목을 붙임(AI 실패 시 키워드 폴백). `★ 핵심만` 필터, 3개 태그 모두 붙은 기사가 있으면 푸시 알림 |
| 💼 **포트폴리오 · 관심종목** | 실제 보유 종목(토스증권 계좌 불러오기, 소유자 전용), 섹터 편중·통화 노출·예상 배당 분석, 60일 실적 캘린더, 관심종목 현재가·등락률 |
| 🎮 **모의투자 · 랭킹** | 1억 원 가상 계좌, 서버 실시간가 체결, 수수료 0.1%, 목표가·손절가 자동 청산, 자산 곡선, 배지, 닉네임 랭킹(7일·30일·전체), 액면분할 자동 보정 |
| 🤖 **멀티 AI 봇 5종** | 아래 [멀티 AI 봇](#멀티-ai-봇-5종) 참고. 봇마다 1억 원 가상 계좌, `/ai-bots`에서 수익률 비교 차트, AI ROI 실증, 주간 손절 오답노트, 보유 포지션, 매매 이력, 신호 사후 검증 |
| 🔔 **알림 · PWA 웹 푸시** | 봇 신호 구독(봇·종목 범위·최소 신뢰도), 내 종목 맞춤 알림(목표가·손절가·RSI 30/70·공시/내부자·실적 D-1). **PWA 웹 푸시**를 켜면 앱을 닫아도 휴대폰·PC로 알림 |
| 📱 **PWA** | 홈 화면에 설치해 앱처럼 실행. 서비스워커 캐시와 푸시 처리 |

### 멀티 AI 봇 5종

| 봇 | 성격 | 진입 · 청산 요약 |
|---|---|---|
| 🔥 **공격형 모멘텀** | AI 검증 | 장 마감 신호 + **⚡ 장중 2-Track 돌파**: Track A `trend_setups` 돌파 · Track B 오늘의 주도 섹터/강세 테마 모멘텀(당일 +3~9% · 거래량 1.3배↑). 돌파선 +5% · 전일 +12% 초과로 추격이면 바로 사지 않고 **눌림목 재돌파** 감시. 같은 섹터 · 테마는 장중 하루 1종목, 분할 진입(기본 50%, 눌림 재돌파·과열·반등 초입 35%) |
| ⚖️ **균형형 스윙** | AI 검증 | 20일선 눌림목 포함 스윙 진입, **20일선 추세 청산**(종가 < MA20 이탈 · 고정 손절 -5% · 최대 60거래일) |
| 🛡️ **안정형 가치** | AI 검증 | 펀더멘털 · 밸류에이션 중심, 넓은 손절과 높은 목표 |
| 📈 **중장기 추세** | AI 미사용 | 돈치안 55/20: 지수 > 20일선 · 종가 > 직전 55일 고가 · 거래량 1.2배 · 펀더멘털 45점 안전망. 청산은 손절 -7% 또는 종가 < 직전 20일 저가 |
| 📊 **기준선 정량** | AI 미사용 대조군 | 같은 정량 필터만으로 매매 — AI 검증 · 매크로 · 주도 섹터 가산의 효과 비교 기준 |

**공통 리스크 방어선**
- 시가 갭 가드(성향별 3/4/6%) · 최소 거래대금(국내 30억 원 · 미국 $5M) · 섹터 비중 30% · 국면별 현금 버퍼
- **계좌 MDD 킬 스위치(-15%)**: 최고 자산 대비 낙폭이 넘으면 신규 매수 정지, 소유자가 수동 재가동 (기준선 정량 제외)
- **데이터 신선도 가드**: 일봉 2거래일↑ · 장중 시세 35분↑ 지연 종목 제외, 절반 이상 지연이면 그날 신규 중단
- **실적 블랙아웃(D-3 ~ D+1)** · 매크로 **Risk-Off** 시 AI 봇 진입 기준 강화(지수 강세면 완화)
- 주도 섹터 Top 2 · 강세 테마 Top 2 소속이면 정량 점수 `max(+6, +4)` 한 번만 가산 (기준선 정량 미적용)

---

## 운영 환경 · 아키텍처

```
사용자 ─ HTTPS ─ <YOUR_DOMAIN>:<PORT>
                    │
            Oracle Cloud VM (메모리 1GB + 스왑, Python 3.11)
            ├─ gunicorn app:app — 워커 1개 × gthread 스레드 8개, timeout 120초
            ├─ 백그라운드 스레드 (단일 프로세스 전제): 섹터맵 스냅샷 · AI 봇 스케줄러 · 스크리너 순환 · 스크리너 선행지표 · 거시 선행지표 갱신 · 추세 셋업 워밍업
            └─ PostgreSQL (DATABASE_URL) — 로컬·테스트는 SQLite(instance/portfolio.db)
```

- **자동 배포**: `main`에 push하면 서버가 약 5분 안에 가져가 재시작합니다. 재시작 후 응답이 없으면 직전 커밋으로 자동 롤백합니다. 그래서 `main`은 항상 배포 가능한 상태로 둡니다(push 전 최소 `python -c "import app"`). `requirements.txt`가 바뀌면 서버가 패키지를 다시 설치합니다.
- **워커는 1개만**: 메모리 캐시와 백그라운드 스레드가 단일 프로세스를 전제로 합니다.
- **새 백그라운드 스레드는 만들지 않는 것이 원칙**: 새 주기 작업은 기존 루프(봇 스케줄러, 스크리너 순환 등)에 얹습니다. 예) 공시 레이더 · 장중 돌파 · 종목 알림은 봇 스케줄러 루프, 테마 뉴스 · 장전 뉴스는 스크리너 순환 스레드에서 차례로 실행.
- **메모리를 아끼는 구조**: 섹터맵·AI 결과는 미리 만든 스냅샷/캐시를 돌려주고, 화면 요청 중에는 외부 호출을 최소화합니다. 무거운 라이브러리(웹 푸시 등)는 실제로 쓸 때만 불러옵니다. 무거운 의존성 추가는 피합니다.
- **DB 마이그레이션 도구 없음**: 새 테이블은 앱 시작 시 `db.create_all()`(일부는 `CREATE TABLE IF NOT EXISTS`)이 만듭니다. 기존 테이블 구조를 바꿀 때는 PostgreSQL·SQLite 양쪽과 운영 데이터 호환을 따로 챙깁니다.
- 토스증권 Open API는 허용 IP 제한이 있어 운영 서버에서만 동작합니다(`TOSS_PROXY_SETUP.md`). 그 밖의 환경에서는 yfinance·네이버로 폴백합니다.
- `Procfile`, `railway.toml`은 예전 Railway 배포용으로 지금은 쓰지 않습니다.

### 데이터 출처
Yahoo Finance(yfinance), 네이버 증권(국내 시세·업종·시가총액·지수·수급·뉴스), 토스증권 Open API, 금융감독원 DART, SEC EDGAR, KRX 공매도 통계, FRED 공개 CSV, Google 뉴스 RSS, S&P 500 GICS 공개 데이터셋. 시세는 제공처 사정에 따라 지연될 수 있습니다.

---

## 빠른 시작 (로컬)

```bash
git clone https://github.com/<OWNER>/stock-analyzer.git
cd stock-analyzer
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # 필요한 값만 채움 (비워 두면 해당 기능은 폴백)
python app.py                      # http://127.0.0.1:5000
```

- `DATABASE_URL`을 비워 두면 SQLite(`instance/portfolio.db`)를 씁니다.
- API 키가 없어도 화면과 대부분의 로직은 확인할 수 있습니다(AI는 비활성 또는 대체 문구, 시세는 yfinance).
- 로컬 개발 중 백그라운드 작업을 끄려면 `BOT_SCHEDULER=0`, `SECTORMAP_SCHEDULER=0`, `SCREENER_SCHEDULER=0`, `TRENDS_SCHEDULER=0`, `DISCLOSURES_ENABLED=0`, `THEME_NEWS_ENABLED=0`.

### 데이터 파일 다시 만들기 (가끔)

스크립트는 어느 위치에서 실행해도 프로젝트 루트의 `data/`에 저장합니다.

```bash
python scripts/build_stock_db.py          # data/stock_db.json: 검색·스캔 유니버스 (KOSPI·KOSDAQ·S&P 500·NASDAQ)
python scripts/build_sector_universe.py   # data/sector_universe.json: 섹터 분류 + 미국 발행주식수 (분기 1회 권장, 수 분 소요)
```

- `build_stock_db.py`는 `FinanceDataReader`가 필요합니다(운영 의존성이 아니므로 `requirements.txt`에 없음, 실행할 때만 따로 설치).
- `data/theme_universe.json`(세부 테마 32개)은 손으로 관리합니다. 대표주는 `data/sector_universe.json`에 있는 종목만 쓰고, 정합성은 `tests/test_theme_map.py`가 확인합니다.

---

## 테스트

네트워크 없이 도는 단위 테스트입니다. 로컬 SQLite에 시험용 행(`ZZ…` 티커)을 넣었다가 지웁니다.

```bash
python tests/test_bot_intraday.py         # 파일 하나 실행 (외부 테스트 도구 불필요, 끝에 "N passed, 0 failed")
pip install pytest                        # pytest 는 requirements.txt 에 없음
python -m pytest tests -q                 # 전체 실행 (파일마다 test_all_checks_passed 1건)
```

- 각 테스트 파일은 import 시점에 검사를 실행하고 `check()` 결과를 출력하며, pytest에서는 `test_all_checks_passed`로 실패 여부를 모읍니다.
- 테스트는 백그라운드 스케줄러를 끄는 환경변수(`BOT_SCHEDULER=0` 등)를 스스로 설정합니다.

---

## 환경변수 (`.env.example` 참고)

실제 값은 서버의 `.env`에만 둡니다. 저장소·문서·커밋에는 절대 넣지 않습니다.

| 구분 | 변수 | 설명 |
|---|---|---|
| 기본 | `FLASK_SECRET_KEY` | 세션 서명 키. 운영에서 없으면 재시작 때마다 로그인이 풀림 |
| | `DATABASE_URL` | PostgreSQL 접속 주소. 비우면 로컬 SQLite |
| | `BASE_URL` | OAuth 콜백 기준 주소 (예: `https://<YOUR_DOMAIN>:<PORT>`) |
| 로그인 | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `KAKAO_REST_API_KEY`, `KAKAO_CLIENT_SECRET` | Google·카카오 OAuth |
| AI | `GEMINI_API_KEY`, `GROQ_API_KEY` | 둘 중 하나만 있어도 동작. 둘 다 있으면 Gemini 우선 |
| | `AI_BACKUP_BASE_URL`, `AI_BACKUP_API_KEY`, `AI_BACKUP_MODEL` | (선택) OpenAI 호환 백업 공급자 |
| | `GEMINI_MODELS`, `GROQ_MODELS` | (선택) 모델 고정. 비우면 공급자 모델 목록에서 자동 선택 |
| 토스·공시 | `TOSS_CLIENT_ID`, `TOSS_CLIENT_SECRET`, `TOSS_PROXY_URL` | (선택) 토스증권 시세·계좌 |
| | `TOSS_OWNER_EMAIL` 또는 `TOSS_OWNER_USER_IDS` | 소유자 전용 기능(계좌 불러오기, 진단 화면, 봇 수동 실행·킬 스위치 재가동, 장전 뉴스 새로 만들기)과 소유자 알림 대상 |
| | `DART_API_KEY` | (선택) 국내 분기 실적 · 공시 레이더 · 국내 내부자 거래 |
| | `SEC_USER_AGENT` | (선택) SEC EDGAR 요청용 연락처 User-Agent. 비우면 소유자 이메일 · `VAPID_SUBJECT`로 자동 구성 |
| | `DISCLOSURES_ENABLED` | `0`이면 공시 수집 중단 (화면·API는 저장된 것만 표시). 기본 켜짐 |
| 테마 뉴스 | `THEME_NEWS_ENABLED` | `0`이면 테마 뉴스 · 장전 뉴스 수집 중단. 기본 켜짐 (Google 뉴스 RSS, 키 없음) |
| AI 봇 | `AI_DAILY_BUDGET` (기본 60), `BOT_AI_INTERVAL` (기본 4초), `BOT_SCHEDULER` | 봇 AI 평가 하루 상한 · 호출 간격 · 스케줄러 끄기 |
| | `BOT_INTRADAY_AI_CAP` (기본 15, 시장별), `BOT_INTRADAY_NEWS_TIMEOUT` (기본 4초) | (선택) 장중 돌파 신규 AI 평가 하루 상한 · 뉴스 조회 제한 시간 |
| | `BOT_MIN_TURNOVER_KR`, `BOT_MIN_TURNOVER_US` | (선택) 최소 20일 평균 거래대금 (기본 국내 30억 원 · 미국 $5M) |
| 로그 | `LOG_LEVEL` | 기본 `INFO`(배치·스케줄러 진행: `[BOT]`·`[TRENDS]`·`[SCREENER]`·`[SECTORMAP]`·`[AI]`·`[intraday]` 등). `DEBUG` 면 요청별 세부 진단까지, `WARNING` 이면 경고 이상만 |
| 새 규칙 봇 자료 | `RULE_DATA` | `0`이면 실험실 새 규칙 봇의 자료 받기(종목 목록 · SEC 재무 · 8-K 2.02) 중단. 기본 켜짐 (키 없음, SEC 는 기존 `SEC_USER_AGENT` 사용) |
| 섹터맵 · 스크리너 · 추세 셋업 | `SECTORMAP_SCHEDULER`, `SCREENER_SCHEDULER`, `TRENDS_SCHEDULER` | `0`이면 각각의 백그라운드 갱신 끔 (추세 셋업은 첫 워밍업만 끄고, 장 마감 확정·장중 돌파는 봇 배치·섹터맵이 계속 갱신. 스크리너를 끄면 선행지표 수집 · 테마 뉴스 순환도 멈춤) |
| 화면 | `LOGO_URL_TEMPLATE` | (선택) 회사 로고 이미지 주소 템플릿(`{symbol}` 자리에 티커). 비우면 기본 CDN, 실패 시 이니셜 배지 |
| 화면 | `LOGO_DEV_TOKEN`, `LOGO_KR_URL_TEMPLATE` | (선택) 한국 종목 로고. Logo.dev 공개용 키(`pk_`)만 넣으면 주소가 자동으로 만들어짐(화면에 노출되므로 비밀 키 금지). 다른 서버는 템플릿(`{symbol}` · `{code}`)으로. 둘 다 비우면 이니셜 배지 |
| 알림 | `NOTIFY_PROVIDERS` | 기본 `inapp` (사이트 안 알림) |
| 웹 푸시 | `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT` | (선택) PWA 푸시. 비워 두면 푸시만 꺼지고 나머지는 정상. 키 만드는 한 줄 명령은 `.env.example`에 있음 |

운영 설정 상태는 소유자 계정으로 로그인한 뒤 `/api/debug/ai`에서 값 없이 **설정됨(true)/미설정(false)**과 수집기 상태(공매도 · 테마 뉴스 · 장전 뉴스 등)로 확인할 수 있습니다.

---

## 백그라운드 작업 (운영 단일 프로세스)

| 작업 | 시각 (시장 현지) | 내용 |
|---|---|---|
| AI 봇 장 마감 배치 | 한국 평일 15:45 · 미국 평일 16:30 (조기폐장 · 수능일은 마감 시각 기준으로 조정) | 매크로 국면 갱신 → 전체 유니버스 정량 필터(거래대금 · 신선도) → 후보 펀더멘털 → 실적 블랙아웃 → 종목당 하루 1회 AI 평가(봇 공유) → 봇별 판정 → 신호 저장, 신호 추적, 봇 계좌 동기화(리스크 가드 · 킬 스위치), 알림·푸시, AI ROI 표본 갱신 |
| AI 봇 장중 체크 | 장중 매 5분 | 대기 신호 체결, 보유 신호 손절·익절, 모의투자 자동 청산, 내 종목 알림(가격·RSI), 마지막에 공격형 **⚡ 장중 돌파** |
| 공시 · 종목 알림 | 봇 스케줄러 루프 | 공시 레이더(한국 15분 · 미국 30분), 공시·내부자·실적 알림(30분) |
| 주간 손절 오답노트 | 토요일 09:00 KST 이후 주 1회 | 최근 30일 청산에서 승률 하위 패턴 3개 → 소유자 알림 |
| 섹터맵 스냅샷 | 장중 매시 7·22·37·52분, 마감 후 한국 15:40 · 미국 16:20 | 시세 받아 시총가중(20% 상한) 집계 후 `ai_cache`에 저장, 시장 폭 기록. 주말·휴장일 스킵 |
| 스크리너 순환 | 섹터맵 · 봇 배치에 함께 + 펀더멘탈 순환 | 섹터맵 갱신 때 가격, 봇 배치 때 기술 지표(돈치안 · 60일선 포함), 7일 지난 종목만 펀더멘탈·목표가·다음 실적일 갱신 |
| 테마 뉴스 · 장전 뉴스 | 스크리너 순환 스레드 안 (25초에 최대 1건) | 테마당 2시간마다 RSS 1번, 빈 과거 날짜 백필, 한국 거래일 08:40 이후 장전 뉴스 1회 |
| 스크리너 선행지표 | 별도 스레드 (동시 3개, 봇 작업 중 대기) | 어닝 · 국내 수급 · 국내/미국 공매도 요약을 `screener_signals`에 채움 |
| 추세 셋업 확정 · 장중 돌파 | 봇 장 마감 배치 · 섹터맵 장중 갱신에 함께 | 봇이 받은 1년 일봉을 재사용해 점수·돌파 기준가 저장(추가 다운로드 없음), 장중엔 현재가만 덮어씀 |

---

## 프로젝트 구조

```
stock-analyzer/
├── app.py              # Flask 본체 (gunicorn app:app 진입점): 페이지 라우트와 /api/*
├── models.py           # SQLAlchemy 모델 (아래 표)
├── auth.py             # Google·카카오 OAuth
│
├── bots/               # 🤖 AI 봇
│   ├── bot_engine.py   #   전략 5종 정의, 장 마감 배치, 신호 추적, 장중 체크, 스케줄러
│   ├── bot_intraday.py #   공격형 장중 2-Track 돌파 · 눌림목 재돌파 감시
│   ├── bot_risk.py     #   실행 방어 (갭 · 거래대금 · 신선도 · 섹터 · 현금 버퍼 · 실적 블랙아웃 · 킬 스위치)
│   ├── bot_trader.py   #   봇 가상 계좌 매매 동기화, 성적, MDD 킬 스위치
│   └── bot_report.py   #   AI ROI 실증 · 주간 손절 오답노트
│
├── market/             # 🗺 시장 데이터 · 국면
│   ├── sector_map.py   #   시총가중(20% 상한) 섹터맵 스냅샷
│   ├── market_regime.py#   주도 섹터 Top 2 · 지수 강세 판정 · 세부 테마 맵 · 강세 테마
│   ├── market_breadth.py#  시장 폭 일별 스냅샷 · 다이버전스
│   ├── market_hours.py #   한·미 거래일 · 장 시간 · 휴장일
│   ├── krx_ref.py      #   KRX 공식 전일 종가
│   ├── splits.py       #   액면분할 자동 반영
│   └── disclosures.py  #   공시·수주 레이더 (DART · SEC)
│
├── screening/          # 🔎 발굴
│   ├── screener.py     #   스크리너 스냅샷 · 프리셋 · 종목 비교
│   ├── screener_signals.py # 선행지표 요약 (어닝 · 수급 · 공매도)
│   ├── trends_scanner.py   # 추세 셋업 점수 계산 (네트워크 없음)
│   └── trend_setups.py #   추세 셋업 저장 · 장중 돌파 · 방어선
│
├── services/           # 🔧 공용 서비스
│   ├── ai_cache.py     #   AI 결과 영구 캐시 (메모리 LRU + DB)
│   ├── notifier.py     #   알림 발송 (사이트 안 알림 + 웹 푸시)
│   ├── webpush.py      #   VAPID 웹 푸시
│   ├── stock_alerts.py #   내 종목 맞춤 알림
│   ├── portfolio_analytics.py # 포트폴리오 리스크 · 배당
│   ├── badges.py       #   모의투자 배지
│   └── toss_api.py     #   토스증권 Open API
│
├── analysis/           # 📊 분석 (지표 · 종합 판단 · DCF · 거시 · 수급 · 공매도 · 실적 · 내부자 · 테마 뉴스 · 장전 뉴스)
├── data/               # 📁 sector_universe.json · theme_universe.json · stock_db.json
├── scripts/            # 🛠 build_stock_db · build_sector_universe · generate_icons · toss_to_sql
├── templates/          # index(홈 · 종목 상세) · screener(발굴) · ai_bots · trading(모의투자) · leaderboard + 공통 헤더·푸터
├── static/
│   ├── js/             #   main · chart · screener · ai_bots · trading · leaderboard · notify · alerts · logo · hsort
│   ├── css/style.css   #   다크 테마
│   ├── service-worker.js, manifest.json, icons/   # PWA
├── tests/              # 🧪 네트워크 없는 단위 테스트
├── HANDOFF.md          # 작업 기록 (세션별 변경, 운영 확인 사항)
├── CLAUDE.md           # 작업 규칙 · 모듈별 상세 요약
└── TOSS_PROXY_SETUP.md # 토스 고정 IP 프록시 구성
```

import는 패키지 경로와 기존 이름 별칭을 씁니다(예: `import bots.bot_risk as bot_risk`, `from services.badges import BADGES`). 모듈별 세부 동작은 `CLAUDE.md`의 구조 표에 정리되어 있습니다.

### 주요 테이블

| 테이블 | 용도 |
|---|---|
| `users` | 사용자(OAuth)와 AI 봇 계좌(`provider='bot'`), 모의투자 현금·초기 자본, 닉네임 |
| `holdings` / `paper_holdings` / `transactions` | 실제 보유 / 모의투자 보유 / 모의투자 거래 내역 |
| `asset_snapshots`, `user_badges` | 일별 자산, 배지 |
| `ai_cache` | AI 결과 · 섹터맵 스냅샷 · 봇 배치 요약 · 킬 스위치 · AI ROI · 장전 뉴스 · 잠금 |
| `bot_strategies`, `ai_stock_assessments`, `ai_signals`, `bot_positions` | 봇 전략 파라미터, 종목별 AI 평가, 신호와 사후 추적, 신호 ↔ 봇 계좌 거래 |
| `applied_stock_splits`, `drop_hold_states` | 반영한 액면분할 기록, 장중 -40% 급락 손절 보류 상태 |
| `user_signal_subscriptions`, `watchlist_items`, `notifications`, `push_subscriptions` | 봇 신호 알림 구독, 관심종목, 사이트 안 알림, 기기별 웹 푸시 구독 |
| `stock_alert_rules`, `stock_alert_logs` | 내 종목 맞춤 알림 규칙, 발송 이력(중복 방지) |
| `screener_snapshots`, `screener_signals` | 스크리너 종목별 스냅샷(가격 · 밸류에이션 · 기술 지표 · 펀더멘탈 · 실적일), 선행지표 요약 |
| `trend_setups` | 추세 셋업 종목별 스냅샷 (확정 점수 · 태그 · 돌파 기준가 · 방어선 + 장중 현재가) |
| `disclosure_events` | 공시·수주 · 내부자 거래 이벤트 (30일 보관) |
| `market_breadth_daily` | 시장별 일별 상승·하락 종목 수와 지수 종가 |
| `theme_news_daily` | 테마별 일별 뉴스 건수 · 헤드라인 |

---

## 주요 API

| 구분 | 경로 |
|---|---|
| 분석 | `GET /api/analyze?ticker=`, `GET /api/analyze/extra`, `GET /api/chart?interval=10m\|1h\|1d\|1wk\|1mo`, `GET /api/search?q=`, `GET /api/realtime-price` |
| 종목 부가 정보 | `GET /api/stock/<종목>/earnings`, `/flow`, `/short`, `/insider`, `GET /api/stock-bots/<종목>` (종목 상세 봇 현황) |
| 시황 | `GET /api/market/overview`, `GET /api/market/sectormap?market=KR\|US`, `GET /api/market/movers` |
| 추세 셋업 | `GET /api/trends/setups?market=ALL\|KR\|US`, `POST /api/trends/refresh` (현시점 갱신, 시장별 60초 쿨다운), `POST /api/trends/scan` (소유자 전체 재스캔), `GET /api/trends/status` |
| 스크리너 · 비교 | `GET /api/screener`, `GET /api/screener/meta`, `GET /api/compare?tickers=A,B,C` |
| 공시 · 테마 뉴스 | `GET /api/disclosures?q=&mine=1`, `GET /api/screener/theme-news?market=KR\|US\|ALL&sort=ratio\|count\|sector`, `GET /api/screener/premarket-news`, `POST /api/screener/premarket-news/refresh` (소유자) |
| 포트폴리오 | `GET/POST /api/portfolio`, `PUT/DELETE /api/portfolio/<id>`, `GET /api/portfolio/analytics`, `GET /api/portfolio/earnings`, `POST /api/portfolio/import-toss` (소유자) |
| 관심종목 | `GET/POST /api/watchlist`, `DELETE /api/watchlist/<ticker>`, `GET /api/watchlist/quotes` |
| 모의투자 | `GET /api/trading/dashboard`, `POST /api/trading/buy` (선택 `target_price`·`stop_loss_price`), `POST /api/trading/sell`, `PATCH /api/trading/holdings/<ticker>/targets`, `GET /api/trading/transactions`, `GET /api/trading/history` |
| 랭킹 | `GET /api/leaderboard?metric=total\|7d\|30d&bots=1\|0` |
| AI 봇 | `GET /api/ai-bots/overview`, `GET /api/ai-bots/chart?period=`, `GET /api/ai-bots/<봇>`, `GET /api/ai-bots/<봇>/trades`, `POST /api/ai-bots/<봇>/killswitch/reset` (소유자), `GET /api/bots/signals`, `GET /api/bots/signals/<id>`, `GET /api/bots/runs`, `POST /api/admin/bots/run` (소유자) |
| 알림 | `GET/PUT /api/signal-subscription`, `GET /api/notifications`, `POST /api/notifications/read`, `GET/POST/DELETE /api/alerts/rules`, `GET /api/alerts/logs`, `POST /api/alerts/test` |
| 웹 푸시 | `GET /api/push/vapid-public-key`, `POST /api/push/subscribe`, `POST /api/push/unsubscribe`, `POST /api/push/test` |
| 진단 (소유자) | `GET /api/debug/ai`, `GET /api/debug/toss` |

---

## PWA 웹 푸시 켜기

1. 운영 서버에서 키를 만듭니다 (`pywebpush` 설치 후 한 줄 명령, `.env.example` 참고).
2. 출력된 `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`와 `VAPID_SUBJECT=mailto:<연락 받을 주소>`를 서버 `.env`에 넣고 앱을 재시작합니다.
3. 사이트에서 헤더 종 → **알림 설정** → **이 기기에서 푸시 받기** → **테스트 푸시 보내기**.
   - Android·PC 크롬/엣지/삼성 인터넷/파이어폭스 지원
   - iPhone·iPad는 Safari에서 **홈 화면에 추가**한 앱으로 열었을 때만 가능 (iOS 16.4 이상)
4. 키를 바꾸면 기존 기기 구독은 다시 켜야 합니다.

---

## 보안

- 비밀 값은 환경변수로만 읽고, `.env`와 `ssh-key-*`는 `.gitignore` 대상입니다.
- 모의투자 체결가는 클라이언트 값이 아니라 서버 실시간가로 강제합니다.
- 소유자 전용 기능과 진단 화면은 다른 사용자에게 404를 돌려줍니다.
- 웹 푸시 구독은 본인 기기만 저장·해제할 수 있고, 만료된 구독은 발송 중 자동 삭제됩니다.

---

## 라이선스

MIT License
