"""Flask 앱 팩토리."""
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import Flask, render_template

from .config import BASE_DIR, Config
from .extensions import csrf, db, login_manager


def create_app(config_overrides=None):
    app = Flask(__name__, instance_path=str(BASE_DIR / "instance"))
    app.config.from_object(Config)
    app.config["BASE_DIR"] = BASE_DIR
    if config_overrides:
        app.config.update(config_overrides)
        if "DB_PATH" in config_overrides:
            app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{Path(config_overrides['DB_PATH']).as_posix()}"
            app.config["DB_PATH"] = Path(config_overrides["DB_PATH"])

    for d in (app.config["OUTPUT_DIR"], app.config["BACKUP_DIR"], BASE_DIR / "instance"):
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:  # 웹 배포(읽기 전용 디스크) — 쓰기는 /tmp 사용
            pass

    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "로그인이 필요합니다."

    from . import models  # noqa: F401
    from .models import User

    @login_manager.user_loader
    def load_user(uid):
        return db.session.get(User, int(uid))

    from .views import register_blueprints
    register_blueprints(app)

    @app.before_request
    def _pick_client():
        """어느 화면에서든 ?client=코드 로 담당 고객사를 바꾼다 (왼쪽 메뉴의 고객사 선택 칸)."""
        from flask import redirect, request
        from flask_login import current_user
        code = request.args.get("client")
        if (request.method == "GET" and code and current_user.is_authenticated
                and not (request.endpoint or "").startswith(("static", "employee."))):
            from urllib.parse import urlencode

            from .services.clients import select_client
            select_client(current_user, code)
            rest = {k: v for k, v in request.args.items() if k != "client"}
            return redirect(request.path + ("?" + urlencode(rest) if rest else ""))

    from .services.engine import won

    @app.template_filter("won")
    def _won(v):
        return won(v)

    @app.template_filter("num")
    def _num(v):
        try:
            return f"{int(round(v)):,}"
        except (TypeError, ValueError):
            return "-"

    @app.template_filter("signed")
    def _signed(v):
        try:
            v = int(round(v))
        except (TypeError, ValueError):
            return "-"
        return f"▲ {v:,}" if v > 0 else (f"▼ {abs(v):,}" if v < 0 else "0")

    @app.template_filter("fromjson")
    def _fromjson(v):
        import json
        try:
            return json.loads(v or "{}")
        except ValueError:
            return {}

    @app.template_filter("pct")
    def _pct(v):
        return "-" if v is None else f"{v * 100:+.1f}%"

    @app.context_processor
    def _brand():
        from flask import url_for
        from flask import request
        from flask_login import current_user
        custom = (Path(app.static_folder) / "brand" / "logo.png").exists()
        client, mine = app.config["CLIENT_NAME"], []
        if current_user.is_authenticated and not (request.endpoint or "").startswith(("static", "employee.")):
            from .services.clients import current_client, my_clients
            mine = my_clients(current_user)
            cur = current_client(current_user)
            client = cur.name if cur else client
        return {"my_clients": mine, "brand": dict(company=app.config["COMPANY_NAME"], client=client, custom=custom,
                              logo=url_for("static", filename="brand/logo.png" if custom else "brand/etners-mark.png"))}

    @app.context_processor
    def _urgent():
        from flask import request
        from flask_login import current_user
        if not current_user.is_authenticated or (request.endpoint or "").startswith(("static", "employee.")):
            return {}
        from .services.clients import current_client
        from .services.summary import urgent_items
        cur = current_client(current_user)
        items = urgent_items(current_user.role, cur)
        from flask import url_for
        if current_user.role in ("ADMIN", "REVIEWER"):
            from .services import ops as O
            from .services.clients import my_clients
            dl = O.deadline_alerts(my_clients(current_user))
            for lvl in ("high", "warn"):
                got = [d for d in dl if d[0] == lvl]
                if got:
                    items.insert(0, dict(level=lvl, count=len(got), area="schedule",
                                         overdue=any("지났" in d[3] for d in got),
                                         title="⏰ 지급일·제출 기한 " + ("임박·지남 — 확정 전" if lvl == "high" else "다가옴"),
                                         desc=" / ".join(f"{n} {p.month}월: {m}" for _, n, p, m in got[:3])
                                              + (f" 외 {len(got) - 3}건" if len(got) > 3 else ""),
                                         link=url_for("ops.schedule")))
            if cur:
                un = O.unreflected_count(cur.code)
                if un:
                    items.append(dict(level="high", count=un, area="hr", title="👥 급여에 반영되지 않은 인사 변동",
                                      desc="퇴사 후 급여 지급, 휴직인데 기본급 그대로 등 — 지급 전에 확인하세요",
                                      link=url_for("ops.hr", state="미반영")))
        from .services.policies import alerts
        pol = alerts(current_user)
        new = [a for a in pol if not a["read"]]
        if new:
            first = new[0]["p"]
            items.append(dict(level="warn", count=len(new), area="policy", title="📢 확인하지 않은 급여 기준 변경",
                              desc=f"가장 가까운 것: {first.title} ({first.effective_date:%Y-%m-%d} 시행) — "
                                   "급여 계산 기준을 바꿔야 하는지 확인하세요",
                              link=url_for("policy.index")))
        # 지급일이 이미 지난 건(빨강) → 높음 → 처리 대기 순
        items.sort(key=lambda it: (not it.get("overdue"), it["level"] != "high"))
        badge, overdue = {}, set()
        for it in items:
            badge[it["area"]] = badge.get(it["area"], 0) + it["count"]
            if it.get("overdue"):
                overdue.add(it["area"])
        return {"urgent": items, "urgent_badge": badge, "urgent_overdue": overdue, "policy_alerts": pol}

    @app.errorhandler(403)
    def _403(e):
        return render_template("error.html", code=403, message="이 화면을 볼 권한이 없습니다."), 403

    @app.errorhandler(404)
    def _404(e):
        return render_template("error.html", code=404, message="요청한 화면을 찾을 수 없습니다."), 404

    with app.app_context():
        db.create_all()
        _migrate(db)
        if not app.config.get("TESTING"):
            daily_backup(app)
    return app


def _migrate(db):
    """기존 DB에 새 컬럼 추가 (SQLite는 create_all이 컬럼을 추가하지 않음)."""
    from sqlalchemy import text
    cols = {r[1] for r in db.session.execute(text("PRAGMA table_info(employees)"))}
    if cols and "email" not in cols:
        db.session.execute(text("ALTER TABLE employees ADD COLUMN email VARCHAR(120)"))
        db.session.commit()
    if cols and "client_code" not in cols:
        db.session.execute(text("ALTER TABLE employees ADD COLUMN client_code VARCHAR(10)"))
        db.session.commit()
    ucols = {r[1] for r in db.session.execute(text("PRAGMA table_info(uploads)"))}
    if ucols and "client_code" not in ucols:
        db.session.execute(text("ALTER TABLE uploads ADD COLUMN client_code VARCHAR(10)"))
        db.session.commit()
    rcols = {r[1] for r in db.session.execute(text("PRAGMA table_info(audit_reports)"))}
    for col, ddl in (("client_code", "VARCHAR(10)"), ("auto", "BOOLEAN DEFAULT 0")):
        if rcols and col not in rcols:
            db.session.execute(text(f"ALTER TABLE audit_reports ADD COLUMN {col} {ddl}"))
            db.session.commit()
    from .services.clients import ensure_default
    ensure_default()
    pcols = {r[1] for r in db.session.execute(text("PRAGMA table_info(policy_changes)"))}
    if pcols and "apply_check" not in pcols:
        db.session.execute(text("ALTER TABLE policy_changes ADD COLUMN apply_check BOOLEAN DEFAULT 1"))
        db.session.commit()
    _fix_rule_names(db)
    from .services.policies import seed_policies
    seed_policies()


def daily_backup(app):
    """DB 파일을 하루 1회 backup/ 폴더로 복사하고, 30일 지난 백업은 지운다."""
    src = app.config["DB_PATH"]
    if not src.exists():
        return
    bdir = app.config["BACKUP_DIR"]
    target = bdir / f"{src.stem}_{date.today():%Y%m%d}.db"
    if not target.exists():
        shutil.copy2(src, target)
    limit = datetime.now() - timedelta(days=app.config["BACKUP_KEEP_DAYS"])
    for f in bdir.glob(f"{src.stem}_*.db"):
        if datetime.fromtimestamp(f.stat().st_mtime) < limit:
            f.unlink()


def _fix_rule_names(db):
    """A03·A04 이름을 '세법·정책 변경 요율 기준'으로 (예전 고정 요율 문구일 때만)."""
    from .models import DetectRule
    names = {"A03": ("국민연금 월 상한 270000원 초과", "국민연금이 월 상한(기준소득월액 상한 × 요율)을 넘음"),
             "A04": ("4대보험 재계산 값과 차이 초과 (건강 3.545% / 장기요양 12.81% / 고용 0.9% / 국민연금 4.5%)",
                     "4대보험 재계산 값과 차이 초과 (급여 월의 요율 — 세법·정책 변경 기준)")}
    for code, (old, new) in names.items():
        r = db.session.get(DetectRule, code)
        if r and r.name == old:
            r.name = new
            if code == "A03" and r.threshold == 270000:  # 고정 상한 대신 급여 월 기준 상한 사용
                r.threshold = None
    db.session.commit()
