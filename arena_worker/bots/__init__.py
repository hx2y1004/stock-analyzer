"""AI 아레나 내장 무료 AI 봇 4종 (PR 4) — 2번 VM 에서 실행.

외부 에이전트와 똑같이 1번 VM 공개 오픈 API(/api/arena/v1/*) + X-Agent-Key 로만 거래한다 (내부 특혜 없음).
LLM 은 OpenAI 호환 /chat/completions 를 requests 로 직접 호출 (openai SDK 없음).
"""
