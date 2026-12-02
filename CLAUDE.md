# CLAUDE.md

주식 분석 웹앱 (Flask). 이 파일은 Claude 세션(로컬, 클라우드)이 작업 전에 읽는 규칙과 구조 요약이다.

## 꼭 지킬 규칙

- **민감 정보 커밋 금지.** 서버 IP, 포트, 도메인, SSH 키, API 키와 시크릿, 비밀번호, DB 접속 주소, 이메일, 실명, 증권 계좌 정보는 코드, 문서, 커밋 메시지 어디에도 넣지 않는다. 문서에 필요하면 `<ORACLE_VM_IP>`, `<PROXY_PORT>`, `<OWNER>` 같은 자리표시자를 쓴다. 커밋 전에 `git diff --cached`로 확인한다.
- 비밀 값은 환경변수로만 읽는다. 변수 이름은 `.env.example` 참고. `.env`와 `ssh-key-*`는 `.gitignore` 대상이다.
- 이 저장소는 2026-11에 민감 정보 제거를 위해 기록을 다시 작성했다. 강제 push(`--force`)는 사용자가 명시적으로 요청할 때만 한다.

## 배포 (push = 운영 반영)

- `main`에 push하면 운영 서버가 약 5분 안에 자동으로 가져가 재시작한다. 재시작 후 응답이 없으면 직전 커밋으로 자동 롤백한다.
- 그래서 `main`은 항상 배포 가능한 상태여야 한다. push 전에 최소한 `python -c "import app"`이 성공하는지 확인한다.
- `requirements.txt`가 바뀌면 서버가 패키지를 다시 설치한다. 운영 Python은 3.11이다 (pandas 3, numpy 2.4는 3.11 이상 필요).
- 운영 실행: gunicorn **워커 1개 + gthread 스레드 8개**, timeout 120초. 메모리 캐시와 백그라운드 스레드(섹터맵, 봇 스케줄러, 스크리너, `trend_setups.py`)가 단일 프로세스를 전제로 하므로 워커 수를 늘리지 않는다.
- 운영 DB는 PostgreSQL (`DATABASE_URL`). 로컬에서 비워 두면 SQLite(`instance/portfolio.db`)를 쓴다. 모델 변경 시 운영 데이터와 호환되는지 신경 쓴다 (마이그레이션 도구 없음).
- 운영 서버 메모리가 작다 (1GB + 스왑). 무거운 의존성 추가는 피한다.
- `Procfile`, `railway.toml`은 예전 Railway 배포용이다. 지금은 쓰지 않는다.

## 로컬 실행

```bash
python -m venv .venv && .venv/Scripts/activate   # Windows (Linux/Mac: source .venv/bin/activate)
pip install -r requirements.txt
cp .env.example .env    # 값은 직접 채움. 비워 두면 일부 기능은 폴백 동작
python app.py           # http://127.0.0.1:5000
```

API 키가 없으면 토스 시세는 yfinance로, AI 기능은 비활성 또는 대체 동작한다. 화면과 로직 수정 확인은 키 없이도 가능하다.

## 구조

| 경로 | 역할 |
|---|---|
| `app.py` | Flask 앱 본체. 페이지 라우트와 `/api/*` (분석, 차트, 시황, 섹터맵, 검색, 포트폴리오, 모의투자, 랭킹 등) |
| `auth.py` | Google, 카카오 OAuth 로그인. 콜백 주소는 `BASE_URL` 기준 |
| `models.py` | SQLAlchemy 모델 (users, holdings, paper_holdings, transactions, asset_snapshots, user_badges, ai_cache, 봇·알림·푸시 테이블). 전체 목록은 README |
| `portfolio_analytics.py` | 홈 '내 포트폴리오' 리스크 · 배당 계산(네트워크 없음): 섹터 비중·편중(ETF·기타 제외 업종 기준 40%), 통화 노출, 연간·월별 예상 배당(dividendRate 우선), 다가오는 배당락일. API `/api/portfolio/analytics` 가 `_dividend_profile`(12시간 캐시)로 입력을 만든다 |
| `badges.py` | 모의투자 배지 |
| `toss_api.py` | 토스증권 Open API (실시간 시세, 캔들, 환율). 허용 IP 제한이 있어 운영 서버에서만 동작. 여러 화면의 실시간가는 `get_prices_cached`(종목별 20초 공용 캐시, 200종목 묶음) 1순위, 실패 시 네이버/yfinance |
| `market_hours.py` | 한·미 거래일·장 시간 (표준 라이브러리만). 미국 휴장일·조기폐장 13:00 ET 자동 계산, KRX 고정 휴장일·대체공휴일 규칙 + 연도별 음력·선거일 표(`KR_YEARLY`, 2025~2028 — 2029년부터는 표 추가 필요), 연말 휴장·연초/수능일 개장 시각. `is_market_open`·`session_window`·`market_status`·`next_trading_day` |
| `krx_ref.py` | 한국 종목 KRX 공식 전일 종가(네이버 실시간 폴링 `종가 − 전일 대비`, 50종목 묶음·1분 캐시). 종목 상세·추세 셋업·스크리너·섹터맵·급등락의 등락률 기준을 통일 |
| `trends_scanner.py`, `trend_setups.py` | 추세 셋업. 점수 계산(일봉 입력, 네트워크 없음)과 저장. 장 마감 배치가 봇 일봉을 재사용해 `trend_setups` 확정, 장중엔 섹터맵 시세로 돌파만 덮어씀. 화면은 `/screener?tab=trends` |
| `sector_map.py` | 메인 섹터맵: 전체 유니버스 시총가중 집계와 백그라운드 스냅샷. 분류는 `sector_universe.json` (`build_sector_universe.py` 로 생성). 갱신 때 상승·하락 수를 `market_breadth` 로 넘김 |
| `market_breadth.py` | 시장 폭 일별 스냅샷 `market_breadth_daily`((market, trade_date) 유니크 UPSERT, 추가 외부 호출 0건 — 섹터맵 집계 + 홈 시황의 S&P 500·KOSPI 값). 5거래일 미만 '수집 중', 이후 최근 20거래일 누적 A/D 와 지수 비교로 고점·바닥 다이버전스 판정. 홈 시황 `breadth` |
| `splits.py` | 액면분할 자동 반영 (yfinance splits 12시간 캐시 → 모의·봇 계좌·봇 신호·실제 포트폴리오 수량·단가·목표/손절 보정, `applied_stock_splits` 로 멱등). 봇 장 마감 배치 시작·장중 -40% 급락 방어·사용자 화면 하루 1회 |
| `bot_engine.py`, `bot_trader.py`, `notifier.py` | AI 매매 신호 봇: 신호 생성·추적, 봇 가상 계좌 매매, 알림. 8단계: 배치 시작 때 매크로 국면(`app.bot_macro_context`, 1회)으로 AI 봇 신규 진입만 Risk-Off 강화(`macro_adjust`), 한국 실적일은 `earnings` 캐시(`kr_earnings_date`). `CONTROL_KEYS`(기준선 정량)는 둘 다 미적용 — 효과 비교용 대조군. **균형형 스윙 전용 20일선 추세 청산**(`exit.mode="ma20"`): 고정 손절 -5%(장중 5분 체크 · 일봉 공통) · 익절 상한/단기 트레일링 없음 · 장 마감 배치 `track_signals` 재계산에서 진입 당일 제외 종가 < MA20(`Close.rolling(20)`, indicators 와 같은 식) 이면 그날 종가로 `MA20_EXIT`('20일선 이탈') · 최대 60거래일. 키는 `MA20_EXIT_KEYS` — 기준선 정량은 seed·`load_strategies` 에서 제거(대조군 청산 그대로) |
| `bot_engine.py` · 5번째 봇 `trend_long` | **📈 중장기 추세** (kind `trend`, AI 미사용 · AI 호출 0, 돈치안 55/20). 진입(장 마감 배치): 대표 지수 종가 > MA20(`index_above_ma20` — `app._index_trend` 캐시만, 자료 없으면 보류) + 종가 > 직전 55거래일 고가(`trend_feats`, 이 봇만 계산 — 다른 봇 근거 데이터 불변) + 거래량 > 20일 평균 × 1.2 + **펀더멘털 45점 안전망**(`TREND_FUND_MIN`, `entry.fund_min`: 상위 40 후보는 이미 받은 펀더멘탈, 나머지는 `screener.fund_scores` 스냅샷 `fundamental_score` — DB 만. 점수가 있고 45 미만이면 '부실주 안전망' 제외, 없으면 통과 · 같은 날은 `trend_priority` 펀더멘털 높은 순. 다른 봇 `fund` · 근거는 그대로, 값은 x `trend_fund`·`trend_fund_src`). 공통 방어선(거래대금 · 실적 블랙아웃 · 갭 6% · 섹터 30%) 그대로, 최대 6종목 · 16%. 기존 봇 펀더멘탈 상위 40 은 기존 후보만으로 뽑고, 이 봇만 해당하는 종목(`trend_only`)은 펀더멘탈 조회 없이 블랙아웃(DB · 캐시)만. 청산(`exit.mode="donchian"`): 장중 -7% 손절만 · 장 마감 진입 당일 제외 종가 < 직전 20거래일 저가 → `LOW20_EXIT`('20일 저점 이탈') · 익절 상한/최대 보유 기간 없음 · 목표가 NULL. 추적 때 `evidence.exit_line.low20` 저장 → `/ai-bots` 보유 '20일 저점까지'. 종목 상세: `indicators.donchian`(`DC55_high`·`DC20_low`, 오늘 제외), 응답 `trend_long_plan`(breakout/near/holding/below · `fund_score`·`fund_ok` — 돌파여도 45점 미만이면 `entry_ready` False → 카드 노란 '55일 돌파 · 재무 주의 (펀더멘털 XX점)', 매매 전략 체크리스트 '조건 3 · 펀더멘털 45점 이상', 판정은 `tl_entry_ready` 하나), 카드 '단기 스윙 \| 중장기 추세' 토글(localStorage `planMode`, 모의 매수는 손절 -7% 만 — 매매 전략 탭 가격 구간 맵도 같은 모드로 `_renderTrendStrategy`), 기술적 분석 탭 돈치안 카드(`_taDonchianBar` → 6개 지표와 같은 `tc-card`), 차트 '돈치안' 토글. 거래량 배수는 `tl_vol_ratio`(마지막 봉 거래량 0 · 평균의 5% 미만이면 직전 거래일) |
| `bot_risk.py` | AI 봇 Phase 1 실행 방어 · 리스크 제어(순수 계산, 네트워크 · 스레드 없음): 시가 갭 가드(`_try_fill`, 성향별 `entry_guard.max_gap_pct` 안정 3%·균형/기준선 4%·공격 6% 또는 기대수익 35% 소진 → 신호 `SKIPPED_GAP`, 국내 기준가는 `krx_ref.cached_prev_today` 캐시), 최소 거래대금(정량 1차 전 최근 20일 평균 종가×거래량 국내 30억·미국 $5M, `BOT_MIN_TURNOVER_KR/US`), 포트폴리오 가드(`bot_trader._sync` 매수 직전: 기존 `max_positions` → 섹터 30%(`sector_universe.json`, '기타' 제외) → 방어/위험 국면 현금 버퍼(시장 폭 `weak`=위험·`weakening`/`bearish_divergence`=방어 + 홈 시황 매크로 Risk-Off(점수 ≤ -5 위험), 공격 20%·균형 30%·안정 40%·위험 50%, 기준선 정량 제외) → 위반 시 `bot_positions` SKIPPED '[리스크] …'). Phase 2: 실적 블랙아웃 `earnings_blackout`(D-3 ~ D+1, 후보 = `screener_snapshots.next_earnings_date`(DB) → 펀더멘탈 실적일 → `earnings.peek` 캐시의 예정·직전 발표일, 블랙아웃 종목은 AI 평가도 생략, 기준선 정량은 한국 실적일 미적용 유지) |
| `market_regime.py` | 시장 흐름 공통 헬퍼(AI 봇 3종 · 종목 상세 공용, 새 스레드 · 외부 호출 0). ① 주도 섹터 Top 2: `screener_snapshots`(봇 배치 일봉으로 채우는 `ret20`·`ret5` · 섹터맵 `change_pct`)를 `sector_universe.json` 섹터별 시총가중 평균 — 기준은 시장에서 값이 절반 이상인 첫 항목 20일 → 5일 → 당일, 지주·기타 · 3종목 미만 제외, 30분 캐시(배치는 `force`). ② `bull_override`: 대표 지수(KOSPI · S&P 500) 종가 > MA20 · 5거래일 > 0 · VIX < 28 → '경계 · 지수 강세'(10분 캐시). 지수는 이미 조회된 값만 — 홈 시황 캐시(`yf.download` 1회 요청 기간 2개월로 MA20 계산) → `_BENCHMARK_CACHE` → `market_breadth_daily.index_close`, 자료 없으면 엄격 유지. 봇: AI 봇 3종 주도 섹터 정량 +6, 균형·안정 20일선 눌림목(`leading_pullback`), 프롬프트 1줄, Risk-Off 완화(공격 85→78 · -6 극단만 보류, 균형 82/75→78/70, 방어 현금 버퍼 -10%p), `bot_run` 에 `leading` · `bull_override`. 종목 상세: 헤더 `주도 섹터 N위` 배지, AI 인사이트 프롬프트 1줄, `combine_scores` 음수 매크로 절반 · 라벨. **기준선 정량은 전부 미적용** |
| `bot_intraday.py` | AI 봇 Phase 3 — **공격형 모멘텀 전용** ⚡ 장중 돌파 50% 분할 진입. 새 스레드 없이 장중 5분 체크 맨 끝(`bot_engine._scheduler_loop`)에서 `run(market)`, 예외는 안에서 격리. 시간: 한국 09:10~15:10 KST · 미국 개장 10분 후~마감 20분 전(조기폐장 반영). 후보는 `trend_setups` DB(live_at ≥ computed_at · 현재가 > pivot, 시세는 섹터맵 15분 갱신값). 중복 차단(대기·보유 · 24시간 안 신호 · 오늘 체결 · 최근 SKIPPED_GAP) → 거래대금(전일 종가×avg_volume20) → 실적 블랙아웃 → 매크로 Risk-Off(캐시) → 최대 보유 · 하루 신규 → plan_levels(% 손절) → 갭 가드(SKIPPED_GAP 기록) → AI(3일 안 `ai_stock_assessments` 재사용 — 이때는 뉴스도 조회 안 함, 신규는 장중 하루 `BOT_INTRADAY_AI_CAP`=10 · 전체 60 안, ai_cache `bot_ai_intraday:{날짜}`, 신규 직전에만 뉴스 헤드라인 최대 5건 `fetch_news`(`BOT_INTRADAY_NEWS_TIMEOUT` 4초, 미국은 번역 없이 영문 원문 `us_headlines_raw`, 실패·초과면 공시·내부자만)) → 신호 ACTIVE(현재가 체결, `evidence_json.entry_source='intraday_breakout'`) → `bot_trader` 가 비중 50% · 섹터 · 현금 버퍼 적용. 진입일은 진입 전 고가·저가를 모르므로 현재가/종가로만 청산 판정. 화면 `⚡ 장중 돌파` 배지(`entry_source`) |
| `bot_report.py` | AI 봇 Phase 4 (AI 호출 0 · 새 스레드 없음). **AI ROI 실증**: 시장별 장 마감 배치 직후 `on_batch(market, data)` 가 배치 일봉으로 ① AI 평가(pass vs reject·치명적 악재) 5·20거래일 사후 수익률 · ③ `SKIPPED_GAP` 보류 가격(evidence `gap_open` 또는 사유 문구) 대비 5거래일 뒤 수익률을 표본 ai_cache `bot_roi_samples`(120일)에 채우고, ② 국면(배치 실행 기록 `bot_run:{시장}:{날짜}` · 장중은 evidence)별 AI 봇 3종 vs 기준선 정량 청산 수익률과 함께 스냅샷 `bot_roi_snapshot` 저장. 표본 부족(①③ 5건 · ② 국면별 3건 미만)은 '표본 수집 중 (N건)'. overview 는 스냅샷 즉시 반환(없으면 1회 계산). **주간 손절 오답노트**: 스케줄러 `weekly_tick` 토요일 09:00 KST 이후 ISO 주차당 1번(`bot_pm_done:{주차}` 먼저 저장 + 프로세스 메모), 최근 30일 청산 (봇 × 진입 태그 × 손익비 구간) 승률 하위 3(손실 있는 패턴만, 표본 2건 이상 우선) → `bot_weekly_postmortem`, 소유자(`TOSS_OWNER_*`)에게 `notifier.notify_user` 1회(청산 0건이면 생략). 화면 `/ai-bots` 'AI ROI 실증' · '주간 손절 오답노트' |
| `stock_alerts.py` | 내 보유·관심종목 맞춤 알림(5단계): 규칙 `stock_alert_rules`(목표가·손절가·RSI 30/70·공시/내부자 매수·매도/실적 D-1), 이력 겸 중복 방지 `stock_alert_logs`((user_id, dedup_key) 유니크 — 이력을 먼저 커밋한 쪽만 발송). 봇 스케줄러 장중 5분 체크(`_RUN_LOCK` 안, 시장별 정규장)에서 가격·RSI, 루프 매 회차에서 30분 주기로 공시·내부자·실적. 목표·손절은 1회 후 자동 해제, RSI 24시간 쿨다운. API `/api/alerts/rules`·`/logs`·`/test`, 화면 `static/js/alerts.js` |
| `webpush.py` | PWA 웹 푸시 (VAPID 키가 없으면 자동으로 꺼짐, pywebpush 는 보낼 때만 import) |
| `screener.py` | 스크리너 스냅샷(`screener_snapshots`) 갱신·조회와 종목 비교. 가격은 섹터맵, 기술 지표는 봇 배치에서 받고 펀더멘탈은 7일 순환(같은 순환에서 `next_earnings_date` 도 저장 — 실패·ETF 는 NULL, 어제 실적일은 D+1 위해 유지) |
| `analysis/theme_news.py` · `theme_universe.json` | **테마 뉴스 급증 레이더**(발굴 `?tab=theme-news`). 테마 31개(한국 20 · 미국 11, 대표주는 `sector_universe.json` 종목 3~5개). 새 스레드 없이 스크리너 순환 스레드가 `tick()` 을 부른다(`screener._theme_tick` · 10분 쉬는 동안에도 6초마다 차례 확인) — 25초에 최대 1건, 테마당 2시간마다 1번. 한국 · 미국 모두 Google News RSS(`when:1d`, 한국 `hl=ko` · 미국 `hl=en-US`) 단독 — 키 · 유료 API 없음(네이버 검색 API 는 신규 신청 종료로 쓰지 않음). 최근 24시간 · 제목 정규화 중복 제거, 429 · 차단이면 1시간 백오프(그동안 수집 전체 쉼, 이전 DB 값 유지, `/api/debug/ai` `theme_news`). 1회성 과거 백필: 오늘 수집할 테마가 없는 회차에만 직전 평일 7일 중 DB 에 없는 (테마, 날짜) 1건을 `after:{D-1} before:{D+1}`(경계 제외 연산자) 로 조회 → 건수만(헤드라인 `[]`, source `google_rss_backfill`), 기저장 날짜는 재조회 없음 · 같은 건 일반 오류 3회면 포기 · 진행은 `theme_news.backfill_left`. 표 `theme_news_daily`((theme_id, stat_date KST) PK, 시작 때 `CREATE TABLE IF NOT EXISTS` + ON CONFLICT UPSERT). 지표는 DB 만: 직전 평일 최대 7일 평균 · `buzz_ratio = count / max(평균, 3.0)`(평일 3일 미만 '수집 중') · 전날 대비 · 대표주 평균 등락률(`screener_snapshots`) → 재료 급등 / 악재 주의 / 관심 집중. API `/api/screener/theme-news?market=KR\|US\|ALL&sort=ratio\|count\|sector`. 소속 테마 평소 2.5배↑면 종목 상세 AI 인사이트 · AI 봇 검증 프롬프트에 1줄(`prompt_line`, 10분 캐시, AI 호출 0) |
| `screener_signals.py` | 스크리너 선행지표 요약 `screener_signals`(종목당 1행, 7단계). 백그라운드 스레드가 동시 3개로 기존 모듈 캐시를 재사용해 천천히 채움 — 어닝 12h(`earnings`) · 국내 수급 3h(`kr_flow`) · 국내 공매도 6h(`kr_short`) · 미국 공매도 72h(yfinance info → `short_interest`). 봇 작업 중엔 대기, 시장별 시총 순위로 번갈아. `/api/screener` 는 이 표를 바깥 조인만(요청 중 외부 호출 없음) — 프리셋 `earnings_beat`·`flow_double`(한국 전용)·`short_squeeze`. 프리셋 `trend_long`(📈 55일 돌파, 9번째)은 `screener_snapshots.dc55_high`·`dc20_low`·`dc_close`(봇 배치 일봉 `donchian_fields`, 마지막 봉 제외 · 봇과 같은 '종가') — 돌파 완료(종가 ≥ 55일 고가 · 거래량 1.2배) 또는 임박(-3%~0% · 20일 저점 위) · 펀더멘털 45 미만 제외(없으면 뒤로) · 정렬 돌파 → 근접도(1% 구간) → 펀더멘털, 근거 배지 `dc` |
| `disclosures.py` | 공시·수주 레이더(`disclosure_events`): DART 공급계약·자사주·유상증자·임원 내부자 매수·매도(15분, `elestock.json`). `recent_for_prompt` = AI 봇 진입 검증 프롬프트용 최근 14일 요약(DB 만, 최대 4건, 8-K 기타 제외) · SEC Form 4 장내 매수·대량 매도·8-K(30분). 내부자 매도 `insider_sell` = 한국 추정 1억 원 또는 지분 0.05%p 이상 · 미국 $1M · 보유 10% 처분 · 14일 2명 집중 매도(매도 이력 ai_cache `insider_sell_log`). 14일 소급 백필 행은 `is_backfill=True` → 어떤 알림도 없음(최근 14일 매도 0건이면 시장별 1회, 끝 표시 `disc_sell_backfill_{시장}`). 분류·종목 상세 캐시는 `analysis/insider.py`(`/api/stock/<t>/insider` 6시간·실패 15분·4초). 봇 스케줄러 루프에 합류(새 스레드 없음), 30일 보관, 보유·관심종목 알림. 화면은 `/screener?tab=disclosures` — `/api/disclosures` 의 `q`(저장된 30일 전체에서 티커·종목명·제목·요약 ILIKE, `%`·`_` 는 글자 그대로)·`mine=1`(로그인 사용자 보유(실제·모의)+관심종목, 비로그인 무시)은 DB 조회만, URL `?q=&mine=1` 동기화 |
| `analysis/` | 기술적 분석(`indicators.py`, `advanced.py`), 종합 판단(`ai_analysis.py`: 종합 점수 = 기술 게이지 55% + 펀더멘털 Q·V·G 평균 45%(Momentum 제외) + 매크로 ±6. 목표가 = 현재가 + 0.5 ATR 이상 가장 가까운 저항선(20·60일 · 52주 고점 · BB 상단 · 애널리스트 목표가), 신고가 구간만 ATR 폴백. 손익비는 `rr_ratio` 한 식, 1.5 미만 avoid(종합 판정 매수·강한 매수 + 추세 ≥ 30 이면 `avoid_kind=pullback` → 카드 배너는 노란 '눌림목 대기 (손익비 부족)'). 카드 %는 진입 추천가 기준, `diff_pct` 는 `/api/analyze` 가 실시간가로 다시 계산), 밸류에이션과 DCF(`valuation.py`), 거시 국면(`macro.py`: 10년물·VIX·금·달러 + 선행지표 3종 — FRED 공개 CSV T10Y2Y·BAMLH0A0HYM2, 실패 시 yfinance ^TNX−2YY=F · HYG/LQD 근사, 구리/금 HG=F÷GC=F. 6시간·실패 15분, 백그라운드 1스레드 갱신. 홈 시황 `regime`·`leading_indicators`. AI 봇 배치는 `force_refresh=True` 로 시작 때 1회 강제 갱신·실패 시 기존 캐시), 미국 공매도(`short_interest.py`), 국내 외국인·기관 수급(`kr_flow.py`: 네이버 모바일 JSON, 30분·200종목 LRU 캐시, `/api/stock/<ticker>/flow`), 국내 공매도 순보유잔고·거래 비중(`kr_short.py`: KRX 외부 제공 화면 `_OUT` 조회 — 로그인 불필요, 보통주만. 1순위 전종목 일괄 `MDCSTAT30501_OUT`·`30101_OUT` 요청 약 9건/12시간, 실패하면 마지막 성공 자료 유지(일반 실패 15분 뒤 재시도, KRX 'IP 접속 제한(자동화 수단·이용 제한)' 응답이면 8시간 KRX 호출 전면 중단 — ai_cache `kr_short_block` 저장으로 재시작에도 유지) + ai_cache `kr_short_bulk` 저장으로 재시작에도 유지, 만료 시 백그라운드 갱신. 예비 종목별 조회는 일괄 자료가 없을 때만 1개씩·1초 간격, 예비 ② 에프앤가이드 `wcomp.fnguide.com` Snapshot 대차잔고비중(주간, `kind="lending"` — 공매도 잔고 아님, 화면은 '대차잔고 (참고)', 12시간·실패 10분). 스크리너 배치는 예비 ①② 모두 금지(`fallback=False`). 상태는 `/api/debug/ai` 의 `kr_short`(last_error = HTTP 코드·title·본문 앞 200자, fnguide_error 따로). `/api/stock/<ticker>/short`), 어닝 서프라이즈·실적 일정(`earnings.py`: yfinance `get_earnings_dates` 1순위 + `earnings_history` 분기 라벨 + `calendar` 예비, 6시간·실패 15분·300종목 LRU, 공용 풀 4스레드·4초, `/api/stock/<ticker>/earnings`, 포트폴리오 60일 캘린더 `/api/portfolio/earnings`) |
| `stock_db.json` | 종목 검색 DB (KOSPI, KOSDAQ, S&P500, NASDAQ). `build_stock_db.py`로 생성 |
| `static/js/chart.js` | 종목 상세 기술적 분석 차트 (LightweightCharts 4.1: 툴바, 동기화, 터치, 전체화면). main.js 는 `renderCharts(data)` 만 부른다 |
| `templates/`, `static/` | 프론트엔드 (바닐라 JS, LightweightCharts). 정적 파일 캐시 무효화는 `?v=` 쿼리 숫자를 올린다 |
| `tests/` | 네트워크 없는 단위 테스트 (`python tests/<파일>.py`, 외부 테스트 도구 불필요) |
| `HANDOFF.md` | 세션별 작업 기록. 큰 작업 후 갱신 (민감 정보 금지 규칙 동일) |

## 클라우드 세션에서 작업할 때

- 운영 서버에 접속할 수 없다 (SSH 키 없음). 서버 로그 확인이나 서버 설정 변경은 로컬 PC 세션에서 한다.
- 코드 수정 → `main`에 push → 약 5분 뒤 운영 반영. 사용자가 브랜치나 PR을 원하면 그에 따른다.
