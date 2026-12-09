"""관리 명령 모음.

  python manage.py init            DB 생성 + 기본 데이터 + 초기 계정 (+ .env 자동 생성)
  python manage.py load-sample     넥스트라인 실습 엑셀 4종 적재
  python manage.py analyze 2025-11 [2025-10]   비교·검수 실행
  python manage.py demo            시연용 DB(instance/payroll_demo.db)를 복사해 이상 데이터 주입
  python manage.py reseed          seeds/*.csv의 항목 설명·규칙·문구를 DB에 다시 반영
  python manage.py reset-password <아이디>      비밀번호 재설정 (새 값은 .env에 기록)
"""
import secrets
import shutil
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
ENV = BASE / ".env"


def ensure_env():
    """.env가 없으면 만들고, 비어 있는 비밀값을 무작위로 채운다. 값은 화면에 출력하지 않는다."""
    lines = ENV.read_text(encoding="utf-8").splitlines() if ENV.exists() else \
        (BASE / ".env.example").read_text(encoding="utf-8").splitlines()
    out, changed = [], False
    for ln in lines:
        if "=" in ln and not ln.lstrip().startswith("#"):
            k, v = ln.split("=", 1)
            if not v.strip() or v.strip() == "change-me":
                if k == "SECRET_KEY":
                    v, changed = secrets.token_hex(32), True
                elif k.startswith("INIT_") and k.endswith("_PASSWORD"):
                    v, changed = secrets.token_urlsafe(9), True
            ln = f"{k}={v}"
        out.append(ln)
    if changed or not ENV.exists():
        ENV.write_text("\n".join(out) + "\n", encoding="utf-8")
    return changed


def get_app(demo=False):
    from app import create_app
    over = {"DB_PATH": BASE / "instance" / "payroll_demo.db"} if demo else None
    return create_app(over)


def cmd_init():
    ensure_env()
    import os

    from dotenv import load_dotenv
    load_dotenv(ENV, override=True)
    app = get_app()
    with app.app_context():
        from sqlalchemy import select

        from app.extensions import db
        from app.models import User
        from app.services.seed import seed_master
        n = seed_master()
        print(f"기본 데이터(항목·규칙·문구) {n}건 적재")
        for login_id, name, role, env_key in [("admin", "급여관리자", "ADMIN", "INIT_ADMIN_PASSWORD"),
                                              ("agent", "응대담당자", "AGENT", "INIT_AGENT_PASSWORD"),
                                              ("reviewer", "인재성장팀장", "REVIEWER", "INIT_REVIEWER_PASSWORD")]:
            if db.session.scalar(select(User).where(User.login_id == login_id)):
                continue
            u = User(login_id=login_id, name=name, role=role)
            u.set_password(os.environ[env_key])
            db.session.add(u)
            print(f"계정 생성: {login_id} ({role}) — 비밀번호는 .env의 {env_key} 참고")
        db.session.commit()
    print("초기화 완료")


def cmd_load_sample(demo=False):
    app = get_app(demo)
    with app.app_context():
        from app.services.loader import load_sample_data
        for m in load_sample_data("cli"):
            print(m)


def cmd_analyze(label, prev_label=None, demo=False):
    app = get_app(demo)
    with app.app_context():
        from app.services import summary as S
        from app.services.engine import previous_period, run_analysis
        p = S.period_by_label(label)
        pv = S.period_by_label(prev_label) if prev_label else previous_period(p)
        res = run_analysis(p.id, pv.id, "cli")
        print(f"{label} vs {pv.label}: 변동 {res['variances']}건, 이상·불일치 {res['anomalies']}건, "
              f"원인 {res['causes']}건 ({res['elapsed']}초)")
        for k, v in sorted(res["by_rule"].items()):
            print(f"  {k}: {v}")


def cmd_demo():
    src, dst = BASE / "instance" / "payroll.db", BASE / "instance" / "payroll_demo.db"
    if not src.exists():
        sys.exit("먼저 python manage.py init 과 load-sample 을 실행해 주세요.")
    shutil.copy2(src, dst)
    app = get_app(demo=True)
    with app.app_context():
        sys.path.insert(0, str(BASE / "seeds"))
        from inject_test_anomalies import inject
        for m in inject():
            print(m)
        from demo_clients import demo_client_reports
        for m in demo_client_reports():
            print(m)
        from demo_ops import demo_ops
        for m in demo_ops():
            print(m)
    print(f"시연용 DB 준비 완료: {dst}\n실행: python run.py --demo")


def cmd_reseed(demo=False):
    """seeds/*.csv의 항목 설명·규칙·문구로 DB 설정을 덮어쓴다 (화면에서 고친 내용도 CSV 값으로 돌아감)."""
    app = get_app(demo)
    with app.app_context():
        from app.services.seed import seed_master
        print(f"설정 {seed_master(overwrite=True)}건을 CSV 값으로 갱신했습니다.")


def cmd_reset_password(login_id):
    import os

    from dotenv import load_dotenv
    app = get_app()
    with app.app_context():
        from sqlalchemy import select

        from app.extensions import db
        from app.models import User
        u = db.session.scalar(select(User).where(User.login_id == login_id))
        if not u:
            sys.exit("해당 아이디가 없습니다.")
        key = {"ADMIN": "INIT_ADMIN_PASSWORD", "AGENT": "INIT_AGENT_PASSWORD",
               "REVIEWER": "INIT_REVIEWER_PASSWORD"}[u.role]
        text = ENV.read_text(encoding="utf-8").splitlines()
        text = [f"{key}=" if ln.startswith(key + "=") else ln for ln in text]
        ENV.write_text("\n".join(text) + "\n", encoding="utf-8")
        ensure_env()
        load_dotenv(ENV, override=True)
        u.set_password(os.environ[key])
        db.session.commit()
        print(f"{login_id} 비밀번호를 재설정했습니다 — .env의 {key} 참고")


if __name__ == "__main__":
    args = sys.argv[1:]
    demo = "--demo" in args
    args = [a for a in args if a != "--demo"]
    if not args:
        print(__doc__)
    elif args[0] == "init":
        cmd_init()
    elif args[0] == "load-sample":
        cmd_load_sample(demo)
    elif args[0] == "analyze" and len(args) >= 2:
        cmd_analyze(args[1], args[2] if len(args) > 2 else None, demo)
    elif args[0] == "demo":
        cmd_demo()
    elif args[0] == "reseed":
        cmd_reseed(demo)
    elif args[0] == "reset-password" and len(args) == 2:
        cmd_reset_password(args[1])
    else:
        print(__doc__)
