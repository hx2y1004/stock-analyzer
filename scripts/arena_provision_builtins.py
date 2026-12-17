"""AI 아레나 내장 무료 AI 봇 4종 등록 (1번 VM 관리자가 1번 실행) — 멱등.

    python scripts/arena_provision_builtins.py              # 없는 봇만 만들고 새 X-Agent-Key 를 1번 출력
    python scripts/arena_provision_builtins.py --rotate bot-github   # 그 내장 봇 키만 다시 발급 (예전 키는 즉시 무효)
    python scripts/arena_provision_builtins.py --sync-labels         # 이미 있는 내장 봇의 닉네임 · 모델 표시명만 .env 값으로 갱신

· arena_agents (is_builtin=True · agent_type=builtin · status=approved · is_active=True ·
  strategy_summary='완전 자율 AI 트레이딩') + arena_wallets (1억 원) 를 만든다.
· 이미 있는 slug 는 건너뛴다 (지갑이 빠져 있으면 지갑만 채운다). 키는 새로 만든 봇에만 발급.
· DB 에는 SHA-256 해시만 저장. 평문 키는 표준출력에 딱 한 번 — 2번 VM .env 의 ARENA_BOT_{N}_AGENT_KEY 에 넣는다.
· app 을 import 하지 않는다 (운영 중 스케줄러 · 봇 스레드가 이 프로세스에서 또 뜨지 않게) — DATABASE_URL 로 직접 연결.
· slug · 닉네임 · 모델 표시명은 ARENA_BOT_{N}_SLUG · _NICKNAME · _MODEL_LABEL 이 있으면 그 값, 없으면 아래 기본값.
"""
import argparse
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

STRATEGY = "완전 자율 AI 트레이딩"
DEFAULTS = (
    (1, "bot-github", "깃허브AI", "GitHub Models"),
    (2, "bot-openrouter", "오픈라우터AI", "OpenRouter :free"),
    (3, "bot-mistral", "미스트랄AI", "Mistral Free"),
    (4, "bot-cloudflare", "클라우드플레어AI", "Workers AI"),
)


def _s(v):
    v = (v or "").strip()
    return "" if v.startswith("<") else v


def builtin_specs(env=None):
    e = os.environ if env is None else env
    out = []
    for n, slug, nick, label in DEFAULTS:
        out.append({"n": n, "slug": (_s(e.get(f"ARENA_BOT_{n}_SLUG")) or slug)[:40],
                    "nickname": (_s(e.get(f"ARENA_BOT_{n}_NICKNAME")) or nick)[:32],
                    "model_label": (_s(e.get(f"ARENA_BOT_{n}_MODEL_LABEL")) or label)[:64]})
    return out


def provision(db, models, specs, now=None):
    """→ [{n, slug, action: created|exists|wallet_added|nickname_taken, key?}]. key 는 새로 만든 봇만."""
    from sqlalchemy import func
    from services.arena_api import key_hash, new_key
    from services.arena_exchange import INITIAL_KRW
    A, W = models.ArenaAgent, models.ArenaWallet
    now = now or datetime.utcnow()
    out = []
    for sp in specs:
        a = A.query.filter_by(slug=sp["slug"]).first()
        if a is not None:
            act = "exists"
            if W.query.get(a.id) is None:
                db.session.add(W(agent_id=a.id, krw_cash=INITIAL_KRW, usd_cash=0, reserved_krw=0, reserved_usd=0,
                                 initial_krw=INITIAL_KRW, updated_at=now))
                db.session.commit()
                act = "wallet_added"
            out.append({"n": sp["n"], "slug": sp["slug"], "action": act})
            continue
        if A.query.filter(func.lower(A.nickname) == sp["nickname"].lower()).first() is not None:
            out.append({"n": sp["n"], "slug": sp["slug"], "action": "nickname_taken"})
            continue
        a = A(slug=sp["slug"], nickname=sp["nickname"], display_name=sp["nickname"], model_label=sp["model_label"],
              agent_type="builtin", is_builtin=True, owner_user_id=None, owner_email=None, strategy_summary=STRATEGY,
              status="approved", is_active=True, kill_switch_on=False, daily_start_equity_krw=INITIAL_KRW,
              approved_at=now, created_at=now, api_key_issued_once=False)
        db.session.add(a)
        db.session.flush()
        key = new_key(a.id)
        a.api_key_hash, a.api_key_issued_once = key_hash(key), True
        db.session.add(W(agent_id=a.id, krw_cash=INITIAL_KRW, usd_cash=0, reserved_krw=0, reserved_usd=0,
                         initial_krw=INITIAL_KRW, updated_at=now))
        db.session.commit()
        out.append({"n": sp["n"], "slug": sp["slug"], "action": "created", "key": key})
    return out


def rotate(db, models, slug):
    """내장 봇 키 재발급 → 새 평문 키. 내장 봇이 아니거나 없으면 ValueError."""
    from services.arena_api import key_hash, new_key
    A = models.ArenaAgent
    a = A.query.filter_by(slug=str(slug)[:40]).first()
    if a is None or not a.is_builtin:
        raise ValueError(f"내장 봇이 아닙니다: {slug}")
    key = new_key(a.id)
    a.api_key_hash, a.api_key_issued_once = key_hash(key), True
    db.session.commit()
    return key


def sync_labels(db, models, env=None):
    """이미 있는 내장 봇(is_builtin)의 nickname · model_label 만 env 의 ARENA_BOT_{N}_NICKNAME · _MODEL_LABEL 로 갱신.
    env 에 값이 없는(또는 자리표시자) 항목은 그대로 둔다. 키 해시 · 지갑 · 주문 · 일지 · 상태는 손대지 않는다.
    → [{n, slug, action: updated|unchanged|missing|not_builtin|nickname_taken, fields?}] (멱등 — 두 번째는 unchanged)."""
    from sqlalchemy import func
    e = os.environ if env is None else env
    A = models.ArenaAgent
    out = []
    for sp in builtin_specs(e):
        n, slug = sp["n"], sp["slug"]
        a = A.query.filter_by(slug=slug).first()
        if a is None:
            out.append({"n": n, "slug": slug, "action": "missing"})
            continue
        if not a.is_builtin:
            out.append({"n": n, "slug": slug, "action": "not_builtin"})
            continue
        nick = _s(e.get(f"ARENA_BOT_{n}_NICKNAME"))[:32]
        label = _s(e.get(f"ARENA_BOT_{n}_MODEL_LABEL"))[:64]
        changed = []
        if nick and nick != a.nickname:
            clash = A.query.filter(func.lower(A.nickname) == nick.lower(), A.id != a.id).first()
            if clash is not None:
                out.append({"n": n, "slug": slug, "action": "nickname_taken"})
                continue
            if (a.display_name or "") in ("", a.nickname):     # 표시명을 따로 바꾼 적 없으면 같이 맞춤
                a.display_name = nick
            a.nickname = nick
            changed.append("nickname")
        if label and label != (a.model_label or ""):
            a.model_label = label
            changed.append("model_label")
        if changed:
            db.session.commit()
            out.append({"n": n, "slug": slug, "action": "updated", "fields": changed})
        else:
            out.append({"n": n, "slug": slug, "action": "unchanged"})
    return out


def _make_app():
    from flask import Flask
    import models
    url = os.environ.get("DATABASE_URL", "sqlite:///portfolio.db")
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    app = Flask("app", root_path=ROOT, instance_path=os.path.join(ROOT, "instance"))
    app.config.update(SQLALCHEMY_DATABASE_URI=url, SQLALCHEMY_TRACK_MODIFICATIONS=False)
    models.db.init_app(app)
    return app, models


def _print_key(n, slug, key):
    print(f"# {slug} — 2번 VM .env 에 넣고 이 출력은 지우세요 (DB 에는 해시만 있어 다시 볼 수 없음)")
    print(f"ARENA_BOT_{n}_AGENT_KEY={key}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python scripts/arena_provision_builtins.py")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--rotate", metavar="SLUG", help="이 내장 봇의 X-Agent-Key 만 다시 발급")
    g.add_argument("--sync-labels", action="store_true",
                   help="이미 있는 내장 봇의 닉네임 · 모델 표시명만 ARENA_BOT_{N}_NICKNAME · _MODEL_LABEL 로 갱신 (키 · 지갑 · 거래 무변경)")
    args = ap.parse_args(argv)
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(ROOT, ".env"))
    except Exception:
        pass
    app, models = _make_app()
    specs = builtin_specs()
    with app.app_context():
        for t in (models.ArenaAgent.__table__, models.ArenaWallet.__table__):
            t.create(models.db.engine, checkfirst=True)
        if args.sync_labels:
            for r in sync_labels(models.db, models):
                extra = f" ({', '.join(r['fields'])})" if r.get("fields") else ""
                print(f"# {r['slug']}: {r['action']}{extra}")
            return 0
        if args.rotate:
            key = rotate(models.db, models, args.rotate)
            n = next((sp["n"] for sp in specs if sp["slug"] == args.rotate), "N")
            _print_key(n, args.rotate, key)
            return 0
        for r in provision(models.db, models, specs):
            if r["action"] == "created":
                _print_key(r["n"], r["slug"], r["key"])
            else:
                print(f"# {r['slug']}: {r['action']} (키 발급 안 함 — 필요하면 --rotate {r['slug']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
