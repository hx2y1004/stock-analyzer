from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from datetime import datetime

db = SQLAlchemy()


# 모의투자 초기 자본 (1억원)
INITIAL_CAPITAL_KRW = 100_000_000


class User(UserMixin, db.Model):
    __tablename__ = "users"
    id            = db.Column(db.Integer, primary_key=True)
    provider      = db.Column(db.String(20),  nullable=False)   # 'google' | 'kakao'
    provider_id   = db.Column(db.String(100), nullable=False)
    name          = db.Column(db.String(100))
    email         = db.Column(db.String(200))
    profile_image = db.Column(db.String(500))
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)

    # 모의투자
    cash_balance    = db.Column(db.Float, default=INITIAL_CAPITAL_KRW)   # 현재 보유 현금 (KRW)
    initial_capital = db.Column(db.Float, default=INITIAL_CAPITAL_KRW)   # 시작 자본 (수익률 계산용)

    # 랭킹/프로필
    nickname        = db.Column(db.String(30), unique=True, nullable=True)
    is_public       = db.Column(db.Boolean, default=True)   # 랭킹 공개 여부
    reset_count     = db.Column(db.Integer, default=0)      # 모의투자 1억 초기화 횟수

    holdings = db.relationship(
        "Holding", backref="user", lazy=True, cascade="all, delete-orphan"
    )
    transactions = db.relationship(
        "Transaction", backref="user", lazy=True, cascade="all, delete-orphan"
    )
    __table_args__ = (
        db.UniqueConstraint("provider", "provider_id", name="uq_provider_id"),
    )


class Holding(db.Model):
    __tablename__   = "holdings"
    id              = db.Column(db.Integer, primary_key=True)
    user_id         = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    ticker          = db.Column(db.String(30),  nullable=False)
    name            = db.Column(db.String(200), nullable=False)
    quantity        = db.Column(db.Float,  nullable=False)
    purchase_price  = db.Column(db.Float,  nullable=False)
    currency        = db.Column(db.String(10), default="USD")
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)
    # 등록 경로 (sa-v219): manual 직접 입력 · import 잔고 가져오기(스크린샷 · 텍스트) · toss 토스 동기화.
    # 토스 동기화는 toss 행만 지우고 다시 넣는다 → 다른 증권사에서 가져온 종목은 그대로. 예전 행(NULL)은 manual 로 본다.
    source          = db.Column(db.String(20), default="manual", nullable=False)

    def to_dict(self):
        return {
            "id":             self.id,
            "ticker":         self.ticker,
            "name":           self.name,
            "quantity":       self.quantity,
            "purchase_price": self.purchase_price,
            "currency":       self.currency,
            "source":         self.source or "manual",
        }


class PaperHolding(db.Model):
    """모의투자 보유 종목 (1억 시뮬레이션). 실제 포트폴리오(Holding)와 분리."""
    __tablename__   = "paper_holdings"
    id              = db.Column(db.Integer, primary_key=True)
    user_id         = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    ticker          = db.Column(db.String(30),  nullable=False)
    name            = db.Column(db.String(200), nullable=False)
    quantity        = db.Column(db.Float,  nullable=False)
    purchase_price  = db.Column(db.Float,  nullable=False)
    currency        = db.Column(db.String(10), default="USD")
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)
    # 자동 청산 예약 (종목 통화 기준 가격, 없으면 예약 없음). 장중 5분 체크가 도달 시 전량 매도
    target_price    = db.Column(db.Float, nullable=True)      # 현재가 >= 목표가 → 자동 익절
    stop_loss_price = db.Column(db.Float, nullable=True)      # 현재가 <= 손절가 → 자동 손절

    def to_dict(self):
        return {
            "id":             self.id,
            "ticker":         self.ticker,
            "name":           self.name,
            "quantity":       self.quantity,
            "purchase_price": self.purchase_price,
            "currency":       self.currency,
            "target_price":   self.target_price,
            "stop_loss_price": self.stop_loss_price,
        }


class Transaction(db.Model):
    """모의투자 매매 내역."""
    __tablename__ = "transactions"
    id           = db.Column(db.Integer, primary_key=True)
    user_id      = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    ticker       = db.Column(db.String(30),  nullable=False)
    name         = db.Column(db.String(200), nullable=False)
    type         = db.Column(db.String(10), nullable=False)     # 'buy' | 'sell'
    price        = db.Column(db.Float,  nullable=False)         # 거래 단가 (native currency)
    quantity     = db.Column(db.Float,  nullable=False)
    currency     = db.Column(db.String(10), nullable=False)     # 'USD' | 'KRW'
    exchange_rate = db.Column(db.Float, default=1.0)            # 당시 USD/KRW 환율 (KRW일 때는 1.0)
    fee_krw      = db.Column(db.Float, default=0)               # 수수료 (KRW 환산)
    amount_krw   = db.Column(db.Float, nullable=False)          # 거래 총액 KRW (수수료 제외)
    realized_pnl_krw = db.Column(db.Float, default=0)           # 매도 시 실현 손익 (KRW)
    note         = db.Column(db.String(300))                    # 포지션 노트 (매매 이유 메모, 선택)
    timestamp    = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id":            self.id,
            "ticker":        self.ticker,
            "name":          self.name,
            "type":          self.type,
            "price":         self.price,
            "quantity":      self.quantity,
            "currency":      self.currency,
            "exchange_rate": self.exchange_rate,
            "fee_krw":       self.fee_krw,
            "amount_krw":    self.amount_krw,
            "realized_pnl_krw": self.realized_pnl_krw,
            "note":          self.note,
            "timestamp":     self.timestamp.isoformat() if self.timestamp else None,
        }


class AssetSnapshot(db.Model):
    """모의투자 일별 자산 스냅샷 (자산 변화 차트용)."""
    __tablename__ = "asset_snapshots"
    id                  = db.Column(db.Integer, primary_key=True)
    user_id             = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    date                = db.Column(db.Date, nullable=False)
    total_assets_krw    = db.Column(db.Float, nullable=False)
    cash_krw            = db.Column(db.Float, nullable=False)
    positions_value_krw = db.Column(db.Float, nullable=False)
    created_at          = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint("user_id", "date", name="uq_user_snapshot_date"),
    )

    def to_dict(self):
        return {
            "date":                self.date.isoformat() if self.date else None,
            "total_assets_krw":    round(self.total_assets_krw),
            "cash_krw":            round(self.cash_krw),
            "positions_value_krw": round(self.positions_value_krw),
        }


class UserBadge(db.Model):
    """사용자가 획득한 배지."""
    __tablename__ = "user_badges"
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    badge_key  = db.Column(db.String(50), nullable=False)   # BADGES 의 key
    earned_at  = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint("user_id", "badge_key", name="uq_user_badge_key"),
    )

    def to_dict(self):
        return {
            "badge_key": self.badge_key,
            "earned_at": self.earned_at.isoformat() if self.earned_at else None,
        }


class AiCache(db.Model):
    """AI 생성 결과 영구 캐시. 재시작·재배포에도 남아 무료 한도를 아낀다.

    cache_type: company_profile(30일) / news_translation(영구, expires_at=None) / daily_insight(수 시간)
    """
    __tablename__ = "ai_cache"
    id           = db.Column(db.Integer, primary_key=True)
    cache_key    = db.Column(db.String(200), nullable=False, unique=True, index=True)
    ticker       = db.Column(db.String(30), index=True)
    cache_type   = db.Column(db.String(40), nullable=False, index=True)
    payload_json = db.Column(db.Text, nullable=False)
    model_used   = db.Column(db.String(120))
    created_at   = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    expires_at   = db.Column(db.DateTime, nullable=True)        # None = 만료 없음


# ── AI 매매 신호 봇 (Step 1) ────────────────────────────────────────────────
class BotStrategy(db.Model):
    """봇 전략 설정. 파라미터는 JSON 이라 코드 수정 없이 튜닝·추가할 수 있다."""
    __tablename__ = "bot_strategies"
    id          = db.Column(db.Integer, primary_key=True)
    key         = db.Column(db.String(40), nullable=False, unique=True)   # aggressive_momentum ...
    name        = db.Column(db.String(60), nullable=False)
    emoji       = db.Column(db.String(8))
    kind        = db.Column(db.String(20), nullable=False)                # momentum | swing | value
    use_ai      = db.Column(db.Boolean, default=True)
    enabled     = db.Column(db.Boolean, default=True)
    params_json = db.Column(db.Text, nullable=False)
    user_id     = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)   # Step 3: 봇 모의투자 계정
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at  = db.Column(db.DateTime, default=datetime.utcnow)


class AiStockAssessment(db.Model):
    """종목·날짜별 공통 AI 평가. 여러 봇이 같은 평가를 공유한다(종목당 하루 1회 호출)."""
    __tablename__ = "ai_stock_assessments"
    id          = db.Column(db.Integer, primary_key=True)
    ticker      = db.Column(db.String(30), nullable=False, index=True)
    as_of       = db.Column(db.Date, nullable=False, index=True)          # 시장 기준 날짜
    confidence  = db.Column(db.Integer)                                   # 0~100
    verdict     = db.Column(db.String(10))                                # pass | caution | reject
    catalyst    = db.Column(db.Boolean, default=False)                    # 단기 호재·모멘텀
    fatal_risk  = db.Column(db.Boolean, default=False)                    # 치명적 악재
    structural_risk = db.Column(db.Boolean, default=False)                # 구조적 악재
    summary     = db.Column(db.String(300))
    payload_json = db.Column(db.Text)                                     # 전체 응답 + 입력 요약
    model_used  = db.Column(db.String(120))
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("ticker", "as_of", name="uq_ai_assess_ticker_date"),)


class AiSignal(db.Model):
    """봇별 신호 불변 스냅샷 + 사후 결과.

    status: PENDING(다음 장 체결 대기) → ACTIVE → TARGET_HIT | STOP_LOSS | TRAILING_STOP | TIME_STOP
            | TREND_EXIT | AI_RISK_EXIT | MA20_EXIT(균형형 20일선 종가 이탈),  또는 CANCELLED(다음 장 시가가 계획을 깨뜨림)
            | SKIPPED_GAP(시가 갭 가드 기각 — 갭이 성향별 상한 초과 또는 기대수익 35% 이상 소진, 매수 없음)
    """
    __tablename__ = "ai_signals"
    id            = db.Column(db.Integer, primary_key=True)
    strategy_key  = db.Column(db.String(40), nullable=False, index=True)
    ticker        = db.Column(db.String(30), nullable=False, index=True)
    name          = db.Column(db.String(200))
    market        = db.Column(db.String(4))                               # KR | US
    side          = db.Column(db.String(4), nullable=False, default="BUY")
    signal_date   = db.Column(db.Date, nullable=False)                    # 판단에 쓴 일봉 날짜
    created_at    = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    price_at_signal = db.Column(db.Float, nullable=False)                 # 신호 당시 종가
    entry_price   = db.Column(db.Float)                                   # 계획 진입가(=신호 종가)
    target_price  = db.Column(db.Float)
    stop_price    = db.Column(db.Float)
    rr            = db.Column(db.Float)                                   # 손익비
    confidence    = db.Column(db.Integer)                                 # AI+정량 결합 (AI 미사용 봇은 정량)
    quant_score   = db.Column(db.Integer)
    assessment_id = db.Column(db.Integer, db.ForeignKey("ai_stock_assessments.id"), nullable=True)
    reason        = db.Column(db.String(300))                             # 한 줄 근거
    evidence_json = db.Column(db.Text)                                    # 판단 근거 전체 (불변)
    status        = db.Column(db.String(16), nullable=False, default="PENDING", index=True)
    status_reason = db.Column(db.String(200))
    fill_price    = db.Column(db.Float)                                   # 다음 장 시가 체결가
    filled_date   = db.Column(db.Date)
    peak_price    = db.Column(db.Float)                                   # 트레일링용 최고가
    exit_price    = db.Column(db.Float)
    exit_date     = db.Column(db.Date)
    pnl_pct       = db.Column(db.Float)                                   # 수수료 반영 수익률(%)
    holding_days  = db.Column(db.Integer)                                 # 보유 거래일


class UserSignalSubscription(db.Model):
    """신호 알림 구독 (Step 2 화면에서 사용)."""
    __tablename__ = "user_signal_subscriptions"
    id             = db.Column(db.Integer, primary_key=True)
    user_id        = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    strategy_keys  = db.Column(db.String(300), nullable=False)            # 콤마 구분
    scope          = db.Column(db.String(20), nullable=False, default="all")   # all | portfolio | watchlist
    min_confidence = db.Column(db.Integer, default=70)
    enabled        = db.Column(db.Boolean, default=True)
    # 보유·관심종목 핵심 공시(수주·자사주·유상증자·내부자 매수·8-K) 알림. 봇 신호 알림(enabled)과 따로 켠다
    disclosure_alerts = db.Column(db.Boolean, default=False)
    # 추세 셋업 장 마감 알림 (sa-v272, services/trend_alerts.py). 둘 다 enabled 와 무관하게 따로 켠다
    trend_entry_alerts = db.Column(db.Boolean, default=False)             # 막 진입 요약 (시장별 1통)
    trend_exit_alerts  = db.Column(db.Boolean, default=False)             # 보유·관심종목 50일선 이탈 알림
    created_at     = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at     = db.Column(db.DateTime, default=datetime.utcnow)


class WatchlistItem(db.Model):
    """관심종목 (보유와 무관하게 지켜보는 종목). 신호 알림 범위 'watchlist' 에 쓰인다."""
    __tablename__ = "watchlist_items"
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    ticker     = db.Column(db.String(30), nullable=False)
    name       = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("user_id", "ticker", name="uq_watchlist_user_ticker"),)


class Notification(db.Model):
    """사용자 알림 (헤더 종 아이콘). 지금은 봇 신호만 쓴다.
    kind: signal_new(새 매수 신호) | signal_exit(청산) | signal_cancel(체결 전 취소)"""
    __tablename__ = "notifications"
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    kind       = db.Column(db.String(30), nullable=False)
    title      = db.Column(db.String(200), nullable=False)
    body       = db.Column(db.String(500))
    link       = db.Column(db.String(300))
    signal_id  = db.Column(db.Integer, db.ForeignKey("ai_signals.id"), nullable=True, index=True)
    is_read    = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    __table_args__ = (db.UniqueConstraint("user_id", "signal_id", "kind", name="uq_notif_user_signal_kind"),)


class BotPosition(db.Model):
    """봇 신호 ↔ 봇 모의투자 계좌 거래 연결 (Step 3).
    신호 1건당 1행. 신호가 체결(ACTIVE)되면 봇 계좌로 매수하고, 청산되면 매도한다.
    status: OPEN(보유) | CLOSED(청산) | SKIPPED(계좌 사정으로 매수 안 함: 현금·비중·보유 수 한도)"""
    __tablename__ = "bot_positions"
    id               = db.Column(db.Integer, primary_key=True)
    signal_id        = db.Column(db.Integer, db.ForeignKey("ai_signals.id"), nullable=False, unique=True)
    strategy_key     = db.Column(db.String(40), nullable=False, index=True)
    user_id          = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    ticker           = db.Column(db.String(30), nullable=False)
    name             = db.Column(db.String(200))
    currency         = db.Column(db.String(10))
    quantity         = db.Column(db.Float, default=0)
    entry_price      = db.Column(db.Float)
    entry_fx         = db.Column(db.Float)
    exit_price       = db.Column(db.Float)
    exit_fx          = db.Column(db.Float)
    status           = db.Column(db.String(10), nullable=False, default="OPEN", index=True)
    skip_reason      = db.Column(db.String(200))
    realized_pnl_krw = db.Column(db.Float)
    pnl_pct          = db.Column(db.Float)          # 수수료 반영, 원화 기준
    opened_at        = db.Column(db.DateTime, default=datetime.utcnow)
    closed_at        = db.Column(db.DateTime)


class PushSubscription(db.Model):
    """기기별 웹 푸시 구독 (PC·휴대폰 등 한 사용자가 여러 기기 등록 가능).
    endpoint 는 브라우저 푸시 서비스 주소라 기기마다 고유. 만료(404/410)되면 발송 때 자동 삭제."""
    __tablename__ = "push_subscriptions"
    id           = db.Column(db.Integer, primary_key=True)
    user_id      = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    endpoint     = db.Column(db.String(1000), nullable=False, unique=True)
    p256dh       = db.Column(db.String(200), nullable=False)
    auth         = db.Column(db.String(100), nullable=False)
    user_agent   = db.Column(db.String(80))           # 짧은 기기 이름 (예: "Android · Chrome")
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    last_used_at = db.Column(db.DateTime)


class ScreenerSnapshot(db.Model):
    """스크리너용 종목별 경량 스냅샷 (종목당 1행). 요청 때 외부 조회 없이 이 표만 읽는다.
    - 가격·등락률·시총: 섹터맵 갱신 때 (장중 15분)
    - 기술 지표: AI 봇 장 마감 배치가 계산한 값
    - 펀더멘탈·주당 지표·목표가: 7일보다 오래된 종목만 백그라운드로 천천히 갱신
    PER·PBR·배당률·상승여력은 주당 지표 × 최신 가격으로 다시 계산한다."""
    __tablename__ = "screener_snapshots"
    id                = db.Column(db.Integer, primary_key=True)
    ticker            = db.Column(db.String(30), nullable=False, unique=True)
    name              = db.Column(db.String(200))
    market            = db.Column(db.String(4), nullable=False, index=True)
    sector            = db.Column(db.String(40), index=True)
    sector_name       = db.Column(db.String(40))
    price             = db.Column(db.Float)
    change_pct        = db.Column(db.Float)
    market_cap        = db.Column(db.Float)
    per               = db.Column(db.Float)
    forward_per       = db.Column(db.Float)
    pbr               = db.Column(db.Float)
    dividend_yield    = db.Column(db.Float)       # %
    rsi14             = db.Column(db.Float)
    bb_pos            = db.Column(db.Float)       # 볼린저 밴드 내 위치 %
    volume_ratio      = db.Column(db.Float)       # 거래량 / 20일 평균
    ma_aligned        = db.Column(db.Boolean)     # 5일 > 20일 > 60일 이동평균
    trend_score       = db.Column(db.Float)       # 0~100
    fundamental_score = db.Column(db.Float)       # Quality·Value·Growth 평균 (0~100)
    quality_score     = db.Column(db.Float)
    value_score       = db.Column(db.Float)
    growth_score      = db.Column(db.Float)
    momentum_score    = db.Column(db.Float)
    ret5              = db.Column(db.Float)       # 최근 5거래일 수익률 % (AI 봇 배치 일봉) — 주도 섹터 판별 (market_regime)
    ret20             = db.Column(db.Float)       # 최근 20거래일 수익률 %
    ma20              = db.Column(db.Float)       # 20일 이동평균 (봇 배치 일봉) — 🧭 주도 섹터 눌림목
    ma60              = db.Column(db.Float)       # 60일 이동평균 — 🧭 주도 섹터 (현재가 > MA60)
    dc55_high         = db.Column(db.Float)       # 직전 55거래일 고가 (봇 배치 마지막 봉 제외) — 📈 55일 돌파 프리셋
    dc20_low          = db.Column(db.Float)       # 직전 20거래일 저가 (마지막 봉 제외)
    dc_close          = db.Column(db.Float)       # 그 마지막 봉 종가 (봇과 같은 '종가' 기준)
    upside_pct        = db.Column(db.Float)       # 목표가 대비 상승여력 %
    target_price      = db.Column(db.Float)
    eps               = db.Column(db.Float)
    forward_eps       = db.Column(db.Float)
    bps               = db.Column(db.Float)
    dps               = db.Column(db.Float)
    high52            = db.Column(db.Float)
    low52             = db.Column(db.Float)
    price_updated_at  = db.Column(db.DateTime)
    tech_updated_at   = db.Column(db.DateTime)
    fund_updated_at   = db.Column(db.DateTime, index=True)
    next_earnings_date = db.Column(db.String(10))   # 다음 실적 발표일 'YYYY-MM-DD'(한국 날짜). 펀더멘탈 7일 순환 때 함께 저장, 없으면 NULL (AI 봇 실적 블랙아웃)
    updated_at        = db.Column(db.DateTime, default=datetime.utcnow)


class ThemeNewsDaily(db.Model):
    """테마 뉴스 급증 레이더 일별 1줄 (analysis/theme_news.py). (theme_id, stat_date KST) 기준 UPSERT.
    앱 시작 때 CREATE TABLE IF NOT EXISTS 로도 만든다 (마이그레이션 도구 없음)."""
    __tablename__ = "theme_news_daily"
    theme_id       = db.Column(db.Text, primary_key=True)
    stat_date      = db.Column(db.Text, primary_key=True)      # 'YYYY-MM-DD' (KST)
    market         = db.Column(db.Text, nullable=False)
    count_24h      = db.Column(db.Integer)
    headlines_json = db.Column(db.Text)                        # [{title, link, pub}] 최대 3건
    source         = db.Column(db.Text)                        # google_rss
    updated_at     = db.Column(db.DateTime)


class TrendSetup(db.Model):
    """추세 셋업 스냅샷 (종목당 1행). 패턴·점수는 장 마감 배치에서 확정하고,
    장중에는 섹터맵 15분 시세(또는 '현시점 갱신')로 live_* 만 덮어써 돌파 여부를 본다."""
    __tablename__ = "trend_setups"
    id              = db.Column(db.Integer, primary_key=True)
    ticker          = db.Column(db.String(30), nullable=False, unique=True)
    name            = db.Column(db.String(200))
    market          = db.Column(db.String(4), nullable=False, index=True)
    price           = db.Column(db.Float)          # 확정 종가
    change_pct      = db.Column(db.Float)
    tech_score      = db.Column(db.Integer)
    momentum_score  = db.Column(db.Integer)
    fund_score      = db.Column(db.Integer)
    total_score     = db.Column(db.Integer, index=True)
    signals         = db.Column(db.Text)           # JSON 배열 (표시용 태그)
    sparkline       = db.Column(db.Text)           # JSON 배열 (최근 30일 0~1 정규화)
    stage2          = db.Column(db.Boolean, default=False)
    perfect         = db.Column(db.Boolean, default=False)
    new_high        = db.Column(db.Boolean, default=False)   # 52주 고점 -1% 이내
    near_high       = db.Column(db.Boolean, default=False)   # 52주 고점 -3% 이내
    bb_squeeze      = db.Column(db.Boolean, default=False)
    pivot           = db.Column(db.Float)          # 돌파 기준가 (없으면 장중 돌파 후보 아님)
    pivot_kind      = db.Column(db.String(20))     # '52주 고점' | '20일 고점'
    high52          = db.Column(db.Float)
    avg_volume20    = db.Column(db.Float)
    base_date       = db.Column(db.Date)           # 패턴을 확정한 일봉 날짜
    computed_at     = db.Column(db.DateTime)
    live_price      = db.Column(db.Float)
    live_change_pct = db.Column(db.Float)
    live_volume     = db.Column(db.Float)
    live_at         = db.Column(db.DateTime)
    breakout_at     = db.Column(db.DateTime)       # 이번 세션에 처음 기준가를 넘은 시각
    ma20            = db.Column(db.Float)          # 20일 이동평균 (확정 일봉) — 방어선 · Perfect 과열 판정
    ma60            = db.Column(db.Float)          # 60일 이동평균 — 유효 셋업 컷오프(종가 > MA60)
    low20           = db.Column(db.Float)          # 직전 20거래일 저가 (마지막 봉 제외) — 방어선
    turnover20      = db.Column(db.Float)          # 최근 20거래일 평균 거래대금 (종가×거래량) — 컷오프
    # 추세 3상태 (trends_scanner.trend_fields — 장 마감 확정 일봉 역산)
    trend_state       = db.Column(db.String(20), index=True)   # 'turning_up' | 'uptrend' | 'turning_down' | None
    trend_since       = db.Column(db.Date)         # 상승 추세 시작일 (종가 > 20일선 > 60일선 첫 성립)
    trend_days        = db.Column(db.Integer)      # 추세 경과 거래일
    trend_entry_price = db.Column(db.Float)        # 시작 다음 거래일 시가 (당일이면 종가)
    trend_ret_pct     = db.Column(db.Float)        # 진입가 대비 확정 종가 수익률 %
    trend_mfe_pct     = db.Column(db.Float)        # 시작 이후 최고가 기준 최고 수익률 %
    trend_note        = db.Column(db.String(160))  # 상태 근거 한 줄
    # v2 공통 엔진 (2026-12, sa-v189): RS = 0.6 × 60일 + 0.4 × 20일 수익률 % · 시장별 순위 · 상위 백분위 · B4 돌파 기준가
    rs_score          = db.Column(db.Float)        # 0.6 × ret60 + 0.4 × ret20 (%)
    rs_rank           = db.Column(db.Integer)      # 시장별 RS 순위 (거래대금 하한 통과 종목 중, 1부터)
    rs_pct            = db.Column(db.Float)        # 시장별 RS 상위 백분위 % (상위 5% → 5.0)
    high20            = db.Column(db.Float)        # 직전 20거래일 고가 (마지막 봉 제외) — B4 돌파 기준가
    # 화면용 추세 (sa-v284, trend_setups.view_fields): 20일선이 깨져도 50일선 위면 이어지는 상태 — AI 봇 · 신호 검증은 읽지 않는다
    ma50              = db.Column(db.Float)        # 50일 이동평균 (확정 일봉)
    view_state        = db.Column(db.String(20))   # 'pre'(돌파 전) | 'on'(진행 중) | 'broken'(꺾임) | None
    view_since        = db.Column(db.Date)         # 화면용 추세 시작일
    view_entry_price  = db.Column(db.Float)        # 시작 다음 거래일 시가 (당일이면 종가)
    view_mfe_pct      = db.Column(db.Float)        # 시작 이후 최고가 기준 최고 수익률 % (꺾인 뒤에는 꺾인 날까지)
    view_broken_date  = db.Column(db.Date)         # 꺾인 날 (50일선 아래 마감) — 5거래일 보여 준 뒤 상태를 비우는 기준


class TrendSignalLog(db.Model):
    """추세 셋업 신호 전진(Forward) 검증 기록. 장 마감 배치(trend_setups.update_signal_logs)가
    신호 포착 → 익일 시가 체결(pending → open) → 매일 종가 · MFE · MAE 갱신 → 청산(closed)까지 추적한다.
    수익률(current_ret_pct · final_ret_pct)은 왕복 비용 차감 후(포착일 2026-12-13 부터 한국 0.43% · ETF 0.23% · 미국 0.40%,
    그 전 포착은 한국 0.25% · 미국 0.10%), MFE · MAE 는 비용 전. 지수 초과수익 · 점수 구성은 AiCache trend_sig_meta:YYYY-MM."""
    __tablename__ = "trend_signal_logs"
    __table_args__ = (db.UniqueConstraint("ticker", "signal_type", "signal_date", name="uq_trend_sig_log"),)
    id              = db.Column(db.Integer, primary_key=True)
    ticker          = db.Column(db.String(30), nullable=False, index=True)
    name            = db.Column(db.String(200))
    market          = db.Column(db.String(4), nullable=False, index=True)       # KR | US
    signal_type     = db.Column(db.String(20), nullable=False, index=True)      # turning_up | uptrend | setup_60
    signal_date     = db.Column(db.Date, nullable=False, index=True)            # 포착한 장 마감 기준일
    entry_date      = db.Column(db.Date)                                         # 익일 시가 체결일
    entry_price     = db.Column(db.Float)                                        # 익일 시가
    status          = db.Column(db.String(12), nullable=False, default="pending", index=True)   # pending | open | closed
    current_price   = db.Column(db.Float)                                        # 최신 종가 (청산이면 청산가)
    current_ret_pct = db.Column(db.Float)                                        # 비용 차감 후 %
    mfe_pct         = db.Column(db.Float)                                        # 진입가 대비 기간 최고 고가 %
    mae_pct         = db.Column(db.Float)                                        # 진입가 대비 기간 최저 저가 %
    exit_date       = db.Column(db.Date)
    exit_price      = db.Column(db.Float)
    exit_reason     = db.Column(db.String(20))                                   # ma50_break (sa-v285~) | ma20_break · trail_10pct (2026-12-26 전 포착) | 더 예전: stop_loss · ma60_break · max_hold_60d
    final_ret_pct   = db.Column(db.Float)                                        # 비용 차감 후 %
    hold_days       = db.Column(db.Integer, default=0)                           # 체결일 포함 보유 거래일 수
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at      = db.Column(db.DateTime, default=datetime.utcnow)


class AppliedStockSplit(db.Model):
    """이미 반영한 액면분할 (멱등성). 같은 보유 건(account_type + holding_id)에 같은 분할(ticker + split_date)은 한 번만.
    account_type: paper(사용자 모의) | bot(봇 모의 계좌) | botpos(봇 포지션) | signal(봇 신호) | real(실제 포트폴리오)"""
    __tablename__ = "applied_stock_splits"
    id           = db.Column(db.Integer, primary_key=True)
    account_type = db.Column(db.String(10), nullable=False)
    holding_id   = db.Column(db.Integer, nullable=False)
    ticker       = db.Column(db.String(30), nullable=False, index=True)
    split_date   = db.Column(db.Date, nullable=False)
    ratio        = db.Column(db.Float, nullable=False)          # 8.0 = 8:1 분할, 0.1 = 1:10 병합
    detail       = db.Column(db.Text)                           # 보정 전후 값 (JSON)
    applied_at   = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("account_type", "holding_id", "ticker", "split_date", name="uq_applied_split"),)


class DropHoldState(db.Model):
    """장중 -40% 이하 급락 손절 보류 상태 (splits.drop_decision). 재시작·재배포에도 보류 타이머와 released 를 이어 간다.
    kind: paper(사용자 모의 보유 id) | signal(봇 신호 id) | batch(장 마감 배치의 신호 id)
    ev_level: none | weak(하룻밤 갭만 분할 비율과 일치) | strong(매수일 수정 종가가 1.8배 이상 낮음)"""
    __tablename__ = "drop_hold_states"
    id            = db.Column(db.Integer, primary_key=True)
    kind          = db.Column(db.String(10), nullable=False)
    target_id     = db.Column(db.Integer, nullable=False)
    ticker        = db.Column(db.String(30))
    first_seen_at = db.Column(db.DateTime, nullable=False)
    ev_first_at   = db.Column(db.DateTime)
    ev_level      = db.Column(db.String(8), default="none")
    released      = db.Column(db.Boolean, default=False)
    updated_at    = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    __table_args__ = (db.UniqueConstraint("kind", "target_id", name="uq_drop_hold"),)


class DisclosureEvent(db.Model):
    """공시·수주 레이더 (disclosures.py). 한국 DART · 미국 SEC EDGAR 핵심 공시 1건 = 1행. 30일 지나면 정리.
    category: contract(수주·공급계약) | buyback(자사주 취득·소각) | offering(유상증자) | insider_buy(내부자 매수)
              | insider_sell(내부자 매도 — 한국 1억 원·0.05%p 이상, 미국 $1M·보유 10%·14일 집중 매도) | material_8k
    sentiment: positive | negative | neutral. external_id 로 중복 저장을 막는다 (DART:접수번호 / SEC:accession).
    is_backfill: 14일 소급 백필로 저장한 행 → 어떤 알림도 보내지 않는다 (기존 행은 NULL = 정기 수집)."""
    __tablename__ = "disclosure_events"
    id          = db.Column(db.Integer, primary_key=True)
    market      = db.Column(db.String(4), nullable=False, index=True)        # KR | US
    ticker      = db.Column(db.String(30), nullable=False, index=True)
    name        = db.Column(db.String(200))
    source      = db.Column(db.String(10), nullable=False)                   # DART | SEC (2차: G2B · USASPENDING)
    category    = db.Column(db.String(20), nullable=False, index=True)
    sentiment   = db.Column(db.String(10), nullable=False, default="neutral")
    title       = db.Column(db.String(300), nullable=False)
    summary     = db.Column(db.String(500))
    source_url  = db.Column(db.String(500))
    external_id = db.Column(db.String(120), nullable=False, unique=True)
    disclosed_at = db.Column(db.DateTime, nullable=False, index=True)        # UTC
    created_at  = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    is_backfill = db.Column(db.Boolean, default=False)


class StockAlertRule(db.Model):
    """내 종목 맞춤 알림 규칙 (stock_alerts.py). 사용자·종목당 1행.
    목표가·손절가는 한 번 울리면 자동 해제(NULL), RSI 는 24시간 쿨다운, 공시·내부자 매수·실적 D-1 은 건별 1회."""
    __tablename__ = "stock_alert_rules"
    id                 = db.Column(db.Integer, primary_key=True)
    user_id            = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    ticker             = db.Column(db.String(30), nullable=False, index=True)
    stock_name         = db.Column(db.String(200))
    target_price       = db.Column(db.Float)                 # 이상 도달
    stop_price         = db.Column(db.Float)                 # 이하 도달
    rsi_oversold       = db.Column(db.Boolean, nullable=False, default=False)   # RSI ≤ 30
    rsi_overbought     = db.Column(db.Boolean, nullable=False, default=False)   # RSI ≥ 70
    disclosure_enabled = db.Column(db.Boolean, nullable=False, default=False)   # 공시 · 내부자 매수 · 실적 D-1
    enabled            = db.Column(db.Boolean, nullable=False, default=True)
    created_at         = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at         = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("user_id", "ticker", name="uq_alert_rule_user_ticker"),)


class StockAlertLog(db.Model):
    """내 종목 알림 발송 이력 겸 중복 방지. (user_id, dedup_key) 유니크 → 먼저 이 행을 넣은(커밋한) 쪽만 발송한다.
    rule_type: target | stop | rsi_low | rsi_high | disclosure | insider_buy | earnings
               · trend_entry_digest | trend_exit (trend_alerts.py — '내 알림' 기록 화면에는 안 나옴 · 예전 기록엔 trend_warn 도 있음)"""
    __tablename__ = "stock_alert_logs"
    id        = db.Column(db.Integer, primary_key=True)
    user_id   = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    ticker    = db.Column(db.String(30), nullable=False)
    rule_type = db.Column(db.String(20), nullable=False)
    dedup_key = db.Column(db.String(200), nullable=False)
    title     = db.Column(db.String(200), nullable=False)
    body      = db.Column(db.String(500))
    fired_at  = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    __table_args__ = (db.UniqueConstraint("user_id", "dedup_key", name="uq_alert_log_user_dedup"),
                      db.Index("ix_alert_log_user_ticker_type", "user_id", "ticker", "rule_type"))


class MarketBreadthDaily(db.Model):
    """시장 폭(상승·하락 종목 수) 일별 스냅샷 (market_breadth.py). 섹터맵 집계에서 그대로 받아 하루 1줄 UPSERT.
    대상은 섹터맵 유니버스(한국 ~350 · 미국 ~537 대표 종목). index_close 는 홈 시황 캐시의 S&P 500 / KOSPI 값."""
    __tablename__ = "market_breadth_daily"
    id          = db.Column(db.Integer, primary_key=True)
    market      = db.Column(db.String(4), nullable=False)          # US | KR
    trade_date  = db.Column(db.Date, nullable=False)
    advancers   = db.Column(db.Integer, nullable=False, default=0)
    decliners   = db.Column(db.Integer, nullable=False, default=0)
    unchanged   = db.Column(db.Integer, nullable=False, default=0)
    total       = db.Column(db.Integer, nullable=False, default=0)
    ad_diff     = db.Column(db.Integer, nullable=False, default=0)  # advancers - decliners
    index_close = db.Column(db.Float)
    updated_at  = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("market", "trade_date", name="uq_breadth_market_date"),)


class ScreenerSignal(db.Model):
    """스크리너 선행지표 요약 (screener_signals.py, 7단계). 종목당 1행, 요청 때 외부 호출 없이 스냅샷과 조인만 한다.
    백그라운드가 PR 1~4 모듈(earnings · kr_flow · kr_short · short_interest)의 캐시로 천천히 채운다."""
    __tablename__ = "screener_signals"
    id                  = db.Column(db.Integer, primary_key=True)
    ticker              = db.Column(db.String(30), nullable=False, unique=True)
    market              = db.Column(db.String(4), nullable=False, index=True)
    # 어닝 (earnings.py)
    earn_beat_streak    = db.Column(db.Integer)
    earn_miss_streak    = db.Column(db.Integer)
    earn_beats_4q       = db.Column(db.Integer)
    earn_quarters       = db.Column(db.Integer)
    earn_avg_surprise   = db.Column(db.Float)        # 최근 4분기 평균 서프라이즈 %
    earn_next_date      = db.Column(db.Date)         # 다음 발표일 (KST)
    earn_updated_at     = db.Column(db.DateTime)
    # 국내 수급 (kr_flow.py) — 최근 5일 순매수 금액(원)
    flow_foreign_5d     = db.Column(db.Float)
    flow_inst_5d        = db.Column(db.Float)
    flow_foreign_streak = db.Column(db.Integer)      # +연속 순매수 / −연속 순매도
    flow_inst_streak    = db.Column(db.Integer)
    flow_updated_at     = db.Column(db.DateTime)
    # 공매도 — 미국 short_interest.py (유동주식 대비 %, 청산일수) / 한국 kr_short.py (상장주식 대비 잔고 %, 5거래일 %p)
    short_pct           = db.Column(db.Float)
    short_ratio         = db.Column(db.Float)
    short_bal_pct       = db.Column(db.Float)
    short_bal_chg_5d    = db.Column(db.Float)
    short_updated_at    = db.Column(db.DateTime)


# ── AI 아레나 & 오픈 에이전트 모의 증권사 (PR 2) ─────────────────────────────────
# 기존 테이블은 건드리지 않고 arena_* 10개만 추가 (db.create_all 이 만든다, 마이그레이션 0).
# 원화 금액 = BigInteger(정수 원), 달러 · 단가 · 환율 = Numeric(18, 4). 원장 계산은 services/arena_exchange.py 가 Decimal 로.
ARENA_INITIAL_KRW = 100_000_000


class ArenaAgent(db.Model):
    __tablename__ = "arena_agents"
    id                     = db.Column(db.Integer, primary_key=True)
    slug                   = db.Column(db.String(40), unique=True, nullable=False)
    nickname               = db.Column(db.String(32), unique=True, nullable=False)   # 리더보드 표시명
    display_name           = db.Column(db.String(64))
    model_label            = db.Column(db.String(64))                                # 작게 표시
    agent_type             = db.Column(db.String(16), default="external")           # external | builtin | lab(실험실 — 공개 · 관리자 · OAuth · 미러에서 제외)
    is_builtin             = db.Column(db.Boolean, default=False)                   # 내장 4종만 True → UI 'AI봇' 배지
    owner_user_id          = db.Column(db.Integer, nullable=True, index=True)
    owner_email            = db.Column(db.String(120), nullable=True)
    strategy_summary       = db.Column(db.Text)
    status                 = db.Column(db.String(16), default="pending")            # pending | approved | rejected | suspended
    api_key_hash           = db.Column(db.String(64), nullable=True)                # SHA-256 hex (원문 키는 저장 안 함)
    api_key_issued_once    = db.Column(db.Boolean, default=False)
    is_active              = db.Column(db.Boolean, default=False)
    kill_switch_on         = db.Column(db.Boolean, default=False)
    daily_start_equity_krw = db.Column(db.BigInteger, default=ARENA_INITIAL_KRW)
    approved_at            = db.Column(db.DateTime, nullable=True)
    created_at             = db.Column(db.DateTime, default=datetime.utcnow)
    watchlist_json         = db.Column(db.Text, nullable=True)                      # M15: 관심종목 JSON 배열 문자열 (최대 10)
    attempt_no             = db.Column(db.Integer, default=1, nullable=False)        # M19: 회차 (파산 뒤 관리자 수동 부활마다 +1)
    round_started_at       = db.Column(db.DateTime, nullable=True)                  # M19: 이번 회차 시작(부활) 시각, None = approved_at
    is_enabled             = db.Column(db.Boolean, default=True)                    # False 면 신규 매수만 차단 (None = 켜짐)
    strategy_config_json   = db.Column(db.Text, nullable=True)
    rule_book              = db.Column(db.String(40), nullable=True)
    cloned_from_agent_id   = db.Column(db.Integer, nullable=True)


class ArenaWallet(db.Model):
    """krw_cash · usd_cash 는 예약금 포함 총액, 주문 가능 = 총액 − reserved_*."""
    __tablename__ = "arena_wallets"
    agent_id     = db.Column(db.Integer, db.ForeignKey("arena_agents.id"), primary_key=True)
    krw_cash     = db.Column(db.BigInteger, default=ARENA_INITIAL_KRW, nullable=False)
    usd_cash     = db.Column(db.Numeric(18, 4), default=0, nullable=False)
    reserved_krw = db.Column(db.BigInteger, default=0, nullable=False)
    reserved_usd = db.Column(db.Numeric(18, 4), default=0, nullable=False)
    initial_krw  = db.Column(db.BigInteger, default=ARENA_INITIAL_KRW, nullable=False)
    updated_at   = db.Column(db.DateTime, default=datetime.utcnow)


class ArenaPosition(db.Model):
    __tablename__ = "arena_positions"
    id                = db.Column(db.Integer, primary_key=True)
    agent_id          = db.Column(db.Integer, db.ForeignKey("arena_agents.id"), nullable=False, index=True)
    ticker            = db.Column(db.String(30), nullable=False, index=True)
    market            = db.Column(db.String(4), nullable=False)                     # KR | US
    qty               = db.Column(db.Integer, default=0, nullable=False)
    reserved_qty      = db.Column(db.Integer, default=0, nullable=False)
    avg_price         = db.Column(db.Numeric(18, 4))                                # 현지 통화 (미국 = avg_price_usd)
    avg_fx_rate       = db.Column(db.Numeric(18, 4))
    cost_basis_krw    = db.Column(db.BigInteger, default=0)
    currency          = db.Column(db.String(3), default="KRW")
    stop_loss_price   = db.Column(db.Numeric(18, 4), nullable=True)                 # 완전 선택
    take_profit_price = db.Column(db.Numeric(18, 4), nullable=True)                 # 완전 선택
    opened_at         = db.Column(db.DateTime, default=datetime.utcnow)
    peak_price            = db.Column(db.Numeric(18, 4), nullable=True)             # 추적 익절 최고가 (0.5% 이상 오를 때만 저장)
    trailing_stop_pct     = db.Column(db.Numeric(18, 4), nullable=True)             # 최고가 대비 하락 % (실험실 계좌만)
    trailing_activate_pct = db.Column(db.Numeric(18, 4), nullable=True)             # 평단 대비 이만큼 올라야 추적 시작 (None = 바로)
    __table_args__ = (db.UniqueConstraint("agent_id", "ticker", name="uq_arena_pos_agent_ticker"),)


class ArenaOrder(db.Model):
    __tablename__ = "arena_orders"
    id                  = db.Column(db.Integer, primary_key=True)
    agent_id            = db.Column(db.Integer, db.ForeignKey("arena_agents.id"), nullable=False, index=True)
    idempotency_key     = db.Column(db.String(80), nullable=False)
    request_hash        = db.Column(db.String(64), nullable=False)
    first_response_json = db.Column(db.Text)
    ticker              = db.Column(db.String(30), nullable=False, index=True)
    market              = db.Column(db.String(4), nullable=False)
    side                = db.Column(db.String(4), nullable=False)                   # BUY | SELL
    order_type          = db.Column(db.String(8), nullable=False)                   # MARKET | LIMIT
    tif                 = db.Column(db.String(4), default="DAY")
    expires_at          = db.Column(db.DateTime)                                    # UTC naive
    status              = db.Column(db.String(16), nullable=False, index=True)      # PENDING | PARTIAL(실험실 실체결 계좌만) | FILLED | CANCELLED | EXPIRED | REJECTED
    session             = db.Column(db.String(16))
    req_qty             = db.Column(db.Integer)
    limit_price         = db.Column(db.Numeric(18, 4))
    stop_price          = db.Column(db.Numeric(18, 4))                              # 체결 뒤 포지션 손절선 (선택)
    reserved_amount     = db.Column(db.Numeric(18, 4), default=0)                   # 매수 = 통화 금액, 매도 = 주식 수
    fill_qty            = db.Column(db.Integer, default=0)
    fill_price          = db.Column(db.Numeric(18, 4))
    currency            = db.Column(db.String(3))
    fx_rate             = db.Column(db.Numeric(18, 4))
    fee_krw             = db.Column(db.BigInteger, default=0)
    tax_krw             = db.Column(db.BigInteger, default=0)
    slippage_bps        = db.Column(db.Numeric(10, 2))
    realized_pnl_krw    = db.Column(db.BigInteger)
    reject_reason       = db.Column(db.String(64))
    quote_source        = db.Column(db.String(24))
    quote_ts            = db.Column(db.Float)                                       # epoch 초
    recv_ts             = db.Column(db.Float)
    confirmed_price     = db.Column(db.Numeric(18, 4))
    best_bid_ask_json   = db.Column(db.Text)
    filter_version      = db.Column(db.String(48))
    journal_id          = db.Column(db.Integer)
    mirror_status       = db.Column(db.String(16))
    kis_order_no        = db.Column(db.String(32))
    kis_fill_price      = db.Column(db.Numeric(18, 4))
    kis_fill_qty        = db.Column(db.Integer)
    reconcile_status    = db.Column(db.String(16))
    created_at          = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    filled_at           = db.Column(db.DateTime)
    __table_args__ = (db.UniqueConstraint("agent_id", "idempotency_key", name="uq_arena_order_idem"),)


class ArenaFxLog(db.Model):
    __tablename__ = "arena_fx_logs"
    id          = db.Column(db.Integer, primary_key=True)
    agent_id    = db.Column(db.Integer, db.ForeignKey("arena_agents.id"), nullable=False, index=True)
    direction   = db.Column(db.String(12), nullable=False)                         # KRW_TO_USD | USD_TO_KRW
    from_amount = db.Column(db.Numeric(18, 4), nullable=False)
    to_amount   = db.Column(db.Numeric(18, 4), nullable=False)
    fx_rate     = db.Column(db.Numeric(18, 4), nullable=False)                     # 스프레드 적용 전 기준 환율
    fx_as_of    = db.Column(db.Float)
    fx_source   = db.Column(db.String(24))
    spread_pct  = db.Column(db.Numeric(8, 4))
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    # M1: 선택적 멱등성 (REST 무키 · 내장 봇 호출은 NULL). (agent_id, idempotency_key) 유니크 인덱스는 app 시작 때 생성
    idempotency_key     = db.Column(db.String(80), nullable=True)
    request_hash        = db.Column(db.String(64), nullable=True)
    first_response_json = db.Column(db.Text, nullable=True)


class ArenaJournal(db.Model):
    __tablename__ = "arena_journals"
    id                    = db.Column(db.Integer, primary_key=True)
    agent_id              = db.Column(db.Integer, db.ForeignKey("arena_agents.id"), nullable=False, index=True)
    journal_type          = db.Column(db.String(16), nullable=False)               # ORDER | NOTE | AUTO_EXIT
    ticker                = db.Column(db.String(30))
    action                = db.Column(db.String(16))
    headline              = db.Column(db.String(120))
    reasoning             = db.Column(db.Text)
    invalidation          = db.Column(db.String(300))
    entry_journal_id      = db.Column(db.Integer)
    context_snapshot_json = db.Column(db.Text)
    created_at            = db.Column(db.DateTime, default=datetime.utcnow, index=True)


class ArenaEquitySnapshot(db.Model):
    __tablename__ = "arena_equity_snapshots"
    id               = db.Column(db.Integer, primary_key=True)
    agent_id         = db.Column(db.Integer, db.ForeignKey("arena_agents.id"), nullable=False, index=True)
    snapshot_type    = db.Column(db.String(16), nullable=False)                    # DAILY_OPEN | INTRADAY_15M
    equity_krw       = db.Column(db.BigInteger, nullable=False)
    krw_cash         = db.Column(db.BigInteger)
    usd_cash         = db.Column(db.Numeric(18, 4))
    fx_rate          = db.Column(db.Numeric(18, 4))
    daily_return_pct = db.Column(db.Float)
    cum_return_pct   = db.Column(db.Float)
    created_at       = db.Column(db.DateTime, default=datetime.utcnow, index=True)


class ArenaLiquidityCache(db.Model):
    __tablename__ = "arena_liquidity_cache"
    ticker                  = db.Column(db.String(30), primary_key=True)
    market                  = db.Column(db.String(4))
    avg_turnover_20d        = db.Column(db.Float)                                  # 원 또는 달러 (근사)
    grade                   = db.Column(db.String(1), default="C")                 # A | B | C
    is_nxt_listed           = db.Column(db.Boolean, default=False)
    nxt_source              = db.Column(db.String(24))
    is_leveraged_or_inverse = db.Column(db.Boolean, default=False)
    is_eligible             = db.Column(db.Boolean, default=True)
    upper_limit_price       = db.Column(db.Numeric(18, 4))
    lower_limit_price       = db.Column(db.Numeric(18, 4))
    limit_price_date        = db.Column(db.String(10))
    updated_at              = db.Column(db.DateTime, default=datetime.utcnow)


class ArenaMirrorPosition(db.Model):
    """실계좌 미러링 대상 (PR 2 는 기록 · 분할 보정만, 실제 주문 없음). id 는 정수 — AppliedStockSplit.holding_id 호환."""
    __tablename__ = "arena_mirror_positions"
    id                 = db.Column(db.Integer, primary_key=True)
    ticker             = db.Column(db.String(30), unique=True, nullable=False)
    market             = db.Column(db.String(4))
    qty                = db.Column(db.Integer, default=0)
    avg_price          = db.Column(db.Numeric(18, 4))
    last_reconciled_at = db.Column(db.DateTime)
    reconcile_status   = db.Column(db.String(16))


class ArenaConfig(db.Model):
    """키-값 설정 · 날짜별 1회 선점 표시 (daily_open:YYYY-MM-DD 등)."""
    __tablename__ = "arena_config"
    key        = db.Column(db.String(80), primary_key=True)
    value_json = db.Column(db.Text)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)


# ── AI 아레나 M1: OAuth 2.1 (CIMD + DCR) · Remote MCP ─────────────────────────────
# 코드 · 액세스 · 리프레시 토큰은 SHA-256 hex 만 저장 (원문 저장 · 로그 금지). 새 테이블은 db.create_all 이 만든다.
class ArenaOAuthClient(db.Model):
    __tablename__ = "arena_oauth_clients"
    id                 = db.Column(db.Integer, primary_key=True)
    client_id          = db.Column(db.String(512), unique=True, nullable=False)   # CIMD = https URL · DCR = 무작위
    client_name        = db.Column(db.String(120))
    client_type        = db.Column(db.String(8), nullable=False)                  # cimd | dcr
    client_host        = db.Column(db.String(255))
    redirect_uris_json = db.Column(db.Text)
    created_at         = db.Column(db.DateTime, default=datetime.utcnow)
    last_used_at       = db.Column(db.DateTime, nullable=True)


class ArenaOAuthCode(db.Model):
    __tablename__ = "arena_oauth_codes"
    id             = db.Column(db.Integer, primary_key=True)
    code_hash      = db.Column(db.String(64), unique=True, nullable=False)
    client_id      = db.Column(db.String(512), nullable=False, index=True)
    user_id        = db.Column(db.Integer, nullable=False)
    agent_id       = db.Column(db.Integer, nullable=False, index=True)
    redirect_uri   = db.Column(db.String(512), nullable=False)
    resource       = db.Column(db.String(512), nullable=False)
    code_challenge = db.Column(db.String(128), nullable=False)
    scope          = db.Column(db.String(120))
    family_id      = db.Column(db.String(64), index=True, nullable=False)
    expires_at     = db.Column(db.DateTime, nullable=False)
    used_at        = db.Column(db.DateTime, nullable=True)
    created_at     = db.Column(db.DateTime, default=datetime.utcnow)


class ArenaOAuthToken(db.Model):
    """회전 계열(family_id). rotation_slot 0 = 정규 회전, 1 = 10초 유예 형제(부모당 1번)."""
    __tablename__ = "arena_oauth_tokens"
    id                 = db.Column(db.Integer, primary_key=True)
    family_id          = db.Column(db.String(64), index=True, nullable=False)
    parent_id          = db.Column(db.Integer, nullable=True)
    rotation_slot      = db.Column(db.Integer, nullable=True)
    access_hash        = db.Column(db.String(64), unique=True, nullable=False)
    refresh_hash       = db.Column(db.String(64), unique=True, nullable=False)
    client_id          = db.Column(db.String(512), nullable=False, index=True)
    client_name        = db.Column(db.String(120))
    client_host        = db.Column(db.String(255))
    user_id            = db.Column(db.Integer, nullable=False, index=True)
    agent_id           = db.Column(db.Integer, nullable=False, index=True)
    resource           = db.Column(db.String(512), nullable=False)
    scope              = db.Column(db.String(120))
    expires_at         = db.Column(db.DateTime, nullable=False)
    refresh_expires_at = db.Column(db.DateTime, nullable=False)
    rotated_at         = db.Column(db.DateTime, nullable=True)
    revoked_at         = db.Column(db.DateTime, nullable=True)
    last_used_at       = db.Column(db.DateTime, nullable=True)
    created_at         = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("parent_id", "rotation_slot", name="uq_arena_oauth_parent_slot"),)


# ── 실험실 새 규칙 봇 (2단계 자료 받기) ─────────────────────────────────────────────
# 날짜는 모두 'YYYY-MM-DD' 문자열. 채우는 곳은 bots/rule_data.py (목록 · 재무). 나머지 셋(예전 규칙 봇 장부)은 더 이상 쓰지 않고 기록으로만 남김
class RuleUniverse(db.Model):
    """대상 종목. market = US | KR(보통주) | KR_ETF. cap_rank 가 비어 있으면 지금 목록에서 빠진 종목"""
    __tablename__ = "rule_universe"
    id                 = db.Column(db.Integer, primary_key=True)
    market             = db.Column(db.String(8), nullable=False)
    ticker             = db.Column(db.String(20), nullable=False)
    name               = db.Column(db.String(120))
    cik                = db.Column(db.Integer, index=True)       # 미국만
    price              = db.Column(db.Float)
    shares_outstanding = db.Column(db.Float)                     # 시총 ÷ 주가 (여러 종류 주식은 회사 전체)
    market_cap         = db.Column(db.Float)                     # 그 시장 돈 (달러 · 원)
    cap_rank           = db.Column(db.Integer)                   # US · KR 시총 순위, KR_ETF 는 20일 거래대금 순위
    turnover           = db.Column(db.Float)                     # 하루 거래대금 (US · KR 어림, KR_ETF 20일 평균)
    fund_at            = db.Column(db.DateTime)                  # 재무를 마지막으로 받은 때 (비어 있으면 받을 차례)
    updated_at         = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("market", "ticker", name="uq_rule_universe"),)


class RuleFund(db.Model):
    """SEC 보고서(10-Q · 10-K) 한 장 안의 숫자. *_ytd = 올해 누적, *_prev_ytd = 작년 같은 누적, *_q = 그 분기 석 달"""
    __tablename__ = "rule_fund"
    id              = db.Column(db.Integer, primary_key=True)
    cik             = db.Column(db.Integer, nullable=False, index=True)
    accn            = db.Column(db.String(25), nullable=False)   # 접수번호
    form            = db.Column(db.String(8))
    filed_date      = db.Column(db.String(10), nullable=False)
    period_end      = db.Column(db.String(10), nullable=False)   # 가까운 달 말일
    fiscal_quarters = db.Column(db.Integer)                      # 순이익 누적의 분기 수
    rev_ytd         = db.Column(db.Float)
    rev_prev_ytd    = db.Column(db.Float)
    ni_ytd          = db.Column(db.Float)
    ni_prev_ytd     = db.Column(db.Float)
    total_assets    = db.Column(db.Float)
    rev_q           = db.Column(db.Float)
    rev_q_prev      = db.Column(db.Float)
    ni_q            = db.Column(db.Float)
    ni_q_prev       = db.Column(db.Float)
    updated_at      = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("cik", "accn", name="uq_rule_fund"),)


class RuleState(db.Model):
    """장 마감 뒤 만든 다음 장 주문 (같은 날 다시 돌려도 1행)"""
    __tablename__ = "rule_state"
    id              = db.Column(db.Integer, primary_key=True)
    bot_key         = db.Column(db.String(40), nullable=False)
    check_date      = db.Column(db.String(10), nullable=False)
    orders_json     = db.Column(db.Text)
    next_check_date = db.Column(db.String(10))
    updated_at      = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("bot_key", "check_date", name="uq_rule_state"),)


class RuleSubBook(db.Model):
    """봇 하나를 둘로 나눈 장부 (혼합의 미국 · 한국, 미국 장중의 하루 보유 · 실적 급등주)"""
    __tablename__ = "rule_sub_book"
    id            = db.Column(db.Integer, primary_key=True)
    bot_key       = db.Column(db.String(40), nullable=False)
    sub_key       = db.Column(db.String(20), nullable=False)
    cash_krw      = db.Column(db.Float, default=0.0)
    holdings_json = db.Column(db.Text)
    updated_at    = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("bot_key", "sub_key", name="uq_rule_sub_book"),)


class RuleSlippageLog(db.Model):
    """체결로 친 값과 5분 뒤 값의 차이"""
    __tablename__ = "rule_slippage_log"
    id         = db.Column(db.Integer, primary_key=True)
    trade_date = db.Column(db.String(10), nullable=False, index=True)
    bot_key    = db.Column(db.String(40), nullable=False)
    ticker     = db.Column(db.String(20), nullable=False)
    ref_price  = db.Column(db.Float)
    price_5m   = db.Column(db.Float)
    diff_pct   = db.Column(db.Float)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


# ── 예전에 규칙 봇 장부를 아레나 계좌로 옮기던 표 셋. 지금은 규칙 봇이 아레나 계좌에 직접 매매하므로 읽지도 쓰지도 않음(기록 보존) ─────────
class LabRuleCursor(db.Model):
    """장부 체결을 어디까지 옮겼는지. check_date 는 rule_state 행의 날(= 거래일의 전 거래일)"""
    __tablename__ = "lab_rule_cursors"
    id                     = db.Column(db.Integer, primary_key=True)
    rule_book              = db.Column(db.String(40), nullable=False)
    check_date             = db.Column(db.String(10), nullable=False)
    last_mirrored_fill_idx = db.Column(db.Integer, nullable=False, default=-1)
    updated_at             = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("rule_book", "check_date", name="uq_lab_rule_cursor"),)


class LabRuleJob(db.Model):
    """옮길 체결 하나. 시각은 모두 epoch 초.
    status: pending · filled · unfilled · deferred_next_open · skipped_delist · skipped_no_position"""
    __tablename__ = "lab_rule_jobs"
    id            = db.Column(db.Integer, primary_key=True)
    rule_book     = db.Column(db.String(40), nullable=False)
    check_date    = db.Column(db.String(10), nullable=False)
    fill_idx      = db.Column(db.Integer, nullable=False)
    for_date      = db.Column(db.String(10), nullable=False)          # 거래일 (멱등 키의 날짜)
    market        = db.Column(db.String(4), nullable=False)
    ticker        = db.Column(db.String(20), nullable=False)
    side          = db.Column(db.String(4), nullable=False)           # BUY · SELL
    phase         = db.Column(db.Integer, nullable=False, default=0)  # 0 매도 · 1 매수 · 2 급락 매수
    why           = db.Column(db.String(80))
    book_qty      = db.Column(db.Float)
    book_price    = db.Column(db.Float)
    cash_ratio    = db.Column(db.Float)                               # 급락 매수만: 장부가 그때 남은 현금에서 쓴 비율
    attempt       = db.Column(db.Integer, nullable=False, default=1)  # 회차 (멱등 키 끝)
    shrink        = db.Column(db.Integer, nullable=False, default=0)  # 한도 · 현금 거절 뒤 수량을 줄인 횟수
    idem_key      = db.Column(db.String(80))
    payload_json  = db.Column(db.Text)                                # 이번 회차에 처음 보낸 본문 (재시작하면 그대로 다시 씀)
    order_id      = db.Column(db.Integer, index=True)
    status        = db.Column(db.String(24), nullable=False, default="pending", index=True)
    next_retry_at = db.Column(db.Float, nullable=False, default=0.0)
    started_at    = db.Column(db.Float)                               # 이번 장에서 처음 시도한 때
    created_at    = db.Column(db.Float, nullable=False)
    updated_at    = db.Column(db.Float)
    fill_price    = db.Column(db.Float)
    fill_qty      = db.Column(db.Integer)
    last_error    = db.Column(db.String(200))
    __table_args__ = (db.UniqueConstraint("rule_book", "for_date", "ticker", "side", name="uq_lab_rule_job"),)


class LabRuleDailyDiff(db.Model):
    """거래일마다 장부와 아레나 계좌의 차이. avg_gap_bps 는 +가 아레나에 불리한 쪽(비싸게 사거나 싸게 판 것)"""
    __tablename__ = "lab_rule_daily_diffs"
    id                = db.Column(db.Integer, primary_key=True)
    trade_date        = db.Column(db.String(10), nullable=False)
    rule_book         = db.Column(db.String(40), nullable=False)
    ledger_return_pct = db.Column(db.Float)
    ledger_cash_krw   = db.Column(db.Float)
    ledger_positions  = db.Column(db.Integer)
    arena_return_pct  = db.Column(db.Float)
    arena_cash_krw    = db.Column(db.Float)
    arena_positions   = db.Column(db.Integer)
    return_gap_pct    = db.Column(db.Float)                           # 아레나 - 장부 (%p)
    avg_gap_bps       = db.Column(db.Float)
    filled_count      = db.Column(db.Integer, nullable=False, default=0)
    unfilled_count    = db.Column(db.Integer, nullable=False, default=0)
    unfilled_pct      = db.Column(db.Float)
    updated_at        = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("trade_date", "rule_book", name="uq_lab_rule_daily_diff"),)


class LabOrderFillState(db.Model):
    """실체결(trade_fill_enabled) 주문이 어디까지 체결을 세었는지. 서버가 다시 켜져도 이어서 셈"""
    __tablename__ = "lab_order_fill_state"
    order_id          = db.Column(db.Integer, primary_key=True, autoincrement=False)   # arena_orders.id
    last_trade_ts     = db.Column(db.Float)                            # 마지막으로 본 체결 시각 (epoch 초)
    last_ts_seen_json = db.Column(db.Text)                             # 그 시각에 이미 본 [[가격, 수량], …] (같은 초의 체결을 두 번 세지 않게)
    acc_frac_qty      = db.Column(db.Numeric(18, 6), nullable=False, default=0)        # 아직 1주가 안 된 몫
    updated_at        = db.Column(db.DateTime, default=datetime.utcnow)


class LabPositionState(db.Model):
    """커스텀 봇 보유 종목의 익절 진행 상태. opened_at 까지 같아야 같은 보유 — 다 팔고 다시 사면 새 줄, 보유가 끝난 줄은 lab_runner 가 지움"""
    __tablename__ = "lab_position_state"
    id          = db.Column(db.Integer, primary_key=True)
    agent_id    = db.Column(db.Integer, nullable=False)
    ticker      = db.Column(db.String(30), nullable=False)
    opened_at   = db.Column(db.DateTime, nullable=False)                     # arena_positions.opened_at
    entry_price = db.Column(db.Float, nullable=False)                        # 평단. 크게 달라지면 액면분할로 보고 아래 값들을 같은 비율로 고침
    ref_price   = db.Column(db.Float)                                        # 진입 기준가 (정규장 종가 매수면 그 종가)
    entry_atr   = db.Column(db.Float)                                        # 살 때의 20일 평균 변동폭
    peak_price  = db.Column(db.Float)                                        # 보유한 뒤 가장 높았던 가격
    base_qty    = db.Column(db.Integer)                                      # 나눠서 익절을 시작할 때의 주수 (그 전에는 NULL)
    stage_done  = db.Column(db.Integer, nullable=False, default=0)           # 끝난 익절 단계
    buy_stage   = db.Column(db.Integer, nullable=False, default=1)           # 나눠서 매수: 체결된 차수
    last_buy_price   = db.Column(db.Float)                                   # 마지막 차수의 체결가 (다음 차수의 기준)
    target_total_krw = db.Column(db.Float)                                   # 모든 차수를 합쳐 사려는 금액(원)
    be_stop_price    = db.Column(db.Float)                                   # 익절 뒤 옮긴 손절가. 실제 손절 = max(기본 손절, 이 값)
    updated_at  = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("agent_id", "ticker", "opened_at", name="uq_lab_position_state"),)


class LabDryRunSignal(db.Model):
    """커스텀 봇의 가상 매수(dry_run) 기록. 조건을 채운 종목을 하루 한 번만 적고 주문 · 보유에는 아무것도 남기지 않음"""
    __tablename__ = "lab_dry_run_signal"
    id           = db.Column(db.Integer, primary_key=True)
    agent_id     = db.Column(db.Integer, nullable=False)
    attempt_no   = db.Column(db.Integer, nullable=False, default=1)
    market       = db.Column(db.String(8), nullable=False)                    # US | KR | KR_ETF
    ticker       = db.Column(db.String(30), nullable=False)
    trade_date   = db.Column(db.String(10), nullable=False)                   # 그 시장 현지 날짜 YYYY-MM-DD
    price        = db.Column(db.Float)
    target_price = db.Column(db.Float)
    reason       = db.Column(db.String(200))
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("agent_id", "attempt_no", "ticker", "trade_date", name="uq_lab_dry_run_signal"),)


class MarketMoversDaily(db.Model):
    """하루에 크게 움직인 종목 기록 (services/market_movers.py). regular = 미국 본장 종가 · after = 미국 애프터장 · halt = 한국 거래정지"""
    __tablename__ = "market_movers_daily"
    id                  = db.Column(db.Integer, primary_key=True)
    trade_date          = db.Column(db.String(10), nullable=False)      # 그 시장 현지 날짜 YYYY-MM-DD
    market              = db.Column(db.String(4), nullable=False)       # US | KR
    session             = db.Column(db.String(8), nullable=False)       # regular | after | halt
    ticker              = db.Column(db.String(20), nullable=False)      # 야후 표기 (BRK-B · GLU-PA · 005930.KS)
    name                = db.Column(db.String(120))
    cap_bucket          = db.Column(db.String(8))                       # mega | large | mid | small | micro, 시총을 모르거나 한국이면 NULL
    is_common           = db.Column(db.Boolean, nullable=False, default=True)      # 워런트 · 우선주 · 유닛 · 권리 · 채권이면 False
    prev_close          = db.Column(db.Float)                           # after 는 그날 본장 종가
    close_price         = db.Column(db.Float)                           # after 는 마지막으로 본 장외 가격
    change_pct          = db.Column(db.Float)
    volume              = db.Column(db.Float)                           # 본장 거래량 (after 는 장외 거래량을 알 수 없어 NULL)
    turnover_usd        = db.Column(db.Float)                           # 미국 거래대금 (달러)
    turnover_krw        = db.Column(db.Float)                           # 한국 거래대금 (원)
    sample_interval_sec = db.Column(db.Integer)                         # 몇 초마다 봤는지. 0 = 장 마감 뒤 한 번
    next_open           = db.Column(db.Float)                           # 다음 거래일 시가 · 종가 (trade_date 의 주식 수 기준으로 분할 보정)
    next_close          = db.Column(db.Float)
    created_at          = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at          = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("trade_date", "market", "session", "ticker", name="uq_market_movers_daily"),
                      db.Index("ix_market_movers_daily_day", "market", "session", "trade_date"))
