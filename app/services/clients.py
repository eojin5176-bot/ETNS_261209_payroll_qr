"""고객사(급여 업무를 맡긴 기업)와 담당자 배정.

- 직원(Employee)마다 client_code로 소속 고객사를 가진다.
- 담당자(User)는 UserClient로 여러 고객사를 맡을 수 있다.
- 화면에서 고른 고객사는 session["client"]에 기억한다.
"""
from flask import current_app, g, session
from sqlalchemy import func, select, text

from ..extensions import db
from ..models import AuditReport, Client, ClientPeriod, Employee, PayPeriod, PayrollSnapshot, User, UserClient

DEFAULT_CODE = "NXL"


def ensure_default():
    """기본 고객사(넥스트라인) 생성, 소속 없는 직원·배정 없는 담당자를 기본 고객사로 정리."""
    if not db.session.get(Client, DEFAULT_CODE):
        db.session.add(Client(code=DEFAULT_CODE, name=current_app.config["CLIENT_NAME"]))
        db.session.flush()
    db.session.execute(text("UPDATE employees SET client_code = :c WHERE client_code IS NULL"), {"c": DEFAULT_CODE})
    if not db.session.scalar(select(func.count(UserClient.id))):
        for u in db.session.scalars(select(User)):
            db.session.add(UserClient(user_id=u.id, client_code=DEFAULT_CODE))
    # 예전(고객사 구분 전) 리포트 → 기본 고객사 리포트로, 확정 리포트는 고객사 확정 기록 생성
    db.session.execute(text("UPDATE audit_reports SET client_code = :c WHERE client_code IS NULL"), {"c": DEFAULT_CODE})
    db.session.execute(text("UPDATE uploads SET client_code = :c WHERE client_code IS NULL"), {"c": DEFAULT_CODE})
    for r in db.session.scalars(select(AuditReport).where(AuditReport.status == "확정")):
        if not is_confirmed(r.period_id, r.client_code):
            db.session.add(ClientPeriod(period_id=r.period_id, client_code=r.client_code,
                                        confirmed_at=r.approved_at, confirmed_by=r.approved_by))
    db.session.flush()
    for p in db.session.scalars(select(PayPeriod)):
        sync_period_status(p)
    db.session.commit()


def is_confirmed(period_id, code):
    return bool(code) and db.session.scalar(select(func.count(ClientPeriod.id)).where(
        ClientPeriod.period_id == period_id, ClientPeriod.client_code == code)) > 0


def confirm(period, code, user, when):
    if not is_confirmed(period.id, code):
        db.session.add(ClientPeriod(period_id=period.id, client_code=code, confirmed_at=when, confirmed_by=user))
        db.session.flush()
    sync_period_status(period)


def clients_with_data(period_id):
    return set(db.session.scalars(select(Employee.client_code).join(
        PayrollSnapshot, PayrollSnapshot.emp_no == Employee.emp_no).where(PayrollSnapshot.period_id == period_id)
        .distinct()))


def sync_period_status(period):
    """급여 월 전체 상태: 데이터가 있는 모든 고객사가 확정되면 '확정'."""
    have = clients_with_data(period.id)
    done = set(db.session.scalars(select(ClientPeriod.client_code).where(ClientPeriod.period_id == period.id)))
    if have and have <= done:
        if period.status != "확정":
            period.status = "확정"
    elif period.status == "확정":
        period.status = "검수중"


def client_of(emp_no):
    e = db.session.get(Employee, emp_no)
    return e.client_code if e else None


def scope_for(code):
    """고객사 직원 사번 집합 (code가 없으면 None = 전체)."""
    return emp_nos(code) if code else None


def my_clients(user):
    """담당 고객사 목록."""
    codes = set(db.session.scalars(select(UserClient.client_code).where(UserClient.user_id == user.id)))
    q = select(Client).where(Client.active.is_(True))
    rows = sorted(db.session.scalars(q).all(), key=lambda c: (c.code != DEFAULT_CODE, c.name))
    if codes:  # 배정이 없으면 전체 고객사를 볼 수 있음
        rows = [c for c in rows if c.code in codes]
    return rows


def upload_client_code():
    """업로드로 새로 생기는 직원의 소속: 화면에서 고른 고객사, 없으면 기본 고객사."""
    try:
        return g.get("upload_client") or session.get("client") or DEFAULT_CODE
    except RuntimeError:  # 요청 밖(명령줄 실행 등)
        return DEFAULT_CODE


def current_client(user):
    mine = my_clients(user)
    code = session.get("client")
    cur = next((c for c in mine if c.code == code), None) or (mine[0] if mine else None)
    if cur:
        session["client"] = cur.code
    return cur


def select_client(user, code):
    if any(c.code == code for c in my_clients(user)):
        session["client"] = code
        return True
    return False


def emp_nos(code):
    return set(db.session.scalars(select(Employee.emp_no).where(Employee.client_code == code)))


def client_name_of(emp_no):
    e = db.session.get(Employee, emp_no)
    c = db.session.get(Client, e.client_code) if e and e.client_code else None
    return c.name if c else current_app.config["CLIENT_NAME"]


def next_code():
    n = db.session.scalar(select(func.count(Client.code))) or 0
    while True:
        n += 1
        code = f"C{n:03d}"
        if not db.session.get(Client, code):
            return code


def client_name_of_code(code):
    c = db.session.get(Client, code) if code else None
    return c.name if c else ""
