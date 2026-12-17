"""AI 아레나 2번 VM 시세 · 1차 필터 워커 (PR 1).

1번 서버(app.py · 봇 · DB)와 분리된 독립 프로세스다. 저장소의 다른 패키지를 import 하지 않는다
(예외: market.market_hours 를 있으면 읽기 전용으로 씀 — 없으면 내장 간이 규칙).
의존성은 표준 라이브러리 + requests + websocket-client 뿐 (pandas · numpy · yfinance · SQLAlchemy 없음).
"""
FILTER_VERSION = "pr1-t1t2t3t8t11t12-v1"
