"""시연용 이상 데이터 주입 — 반드시 시연용 DB(payroll_demo.db)에서만 실행됩니다.

원본 엑셀과 운영 DB는 건드리지 않습니다. 대상 월: 2025-11 (전월 2025-10).
주입 내용 (PRD 인수기준 AC3: 중복 2 · 누락 2 · 이상 금액 3):
  중복  D01  EMP0020 — 같은 달 급여 행을 한 번 더 복사
  중복  D02  EMP0021 — 연장근로수당 항목을 한 번 더 입력
  누락  M01  EMP0022 — 11월 급여 데이터 삭제
  누락  M03  EMP0023 — 국민연금 0원
  이상  A01  EMP0024 — 지급합계만 1,000,000원 부풀림
  이상  A03  EMP0025 — 국민연금 300,000원 (상한 초과)
  이상  A08  EMP0026 — 직급 변동 없이 기본급 +500,000원

시연용 가상 직원 추가: EMP0301 김철수 (영업본부 영업1팀 과장, 생년월일 1986-05-17)
  - EMP0013의 1~12월 급여를 복사해 만든 가상 인물입니다 (실존 인물 아님).
  - 2025-11월: 결근 2일 + 초과근무 10시간 증가 + 고정수당(직책·식대 등) 누락 → 급여 변동 이슈 시연용
"""
from flask import current_app
from sqlalchemy import delete, func, insert, select

from app.extensions import db
from app.models import (AttendanceMonthly, Employee, EmployeeAllowance, PayPeriod, PayrollLine,
                        PayrollSnapshot)
from app.services.loader import birth6_hash

TARGET = (2025, 11)


def _snap(period_id, emp):
    return db.session.scalar(select(PayrollSnapshot).where(PayrollSnapshot.period_id == period_id,
                                                           PayrollSnapshot.emp_no == emp))


def _line(snap, code):
    return db.session.scalar(select(PayrollLine).where(PayrollLine.snapshot_id == snap.id,
                                                       PayrollLine.item_code == code))


def inject():
    if not str(current_app.config["DB_PATH"]).endswith("payroll_demo.db"):
        raise SystemExit("안전장치: 시연용 DB(payroll_demo.db)에서만 실행할 수 있습니다.")
    p = db.session.scalar(select(PayPeriod).where(PayPeriod.year == TARGET[0], PayPeriod.month == TARGET[1]))
    if not p:
        raise SystemExit("2025-11 급여 데이터가 없습니다.")
    p.status = "업로드"
    msgs = []

    # D01 — 행 복사
    s = _snap(p.id, "EMP0020")
    new_id = (db.session.scalar(select(func.max(PayrollSnapshot.id))) or 0) + 1
    cols = {c.name: getattr(s, c.name) for c in PayrollSnapshot.__table__.columns if c.name != "id"}
    db.session.execute(insert(PayrollSnapshot), [dict(id=new_id, **cols)])
    lines = db.session.scalars(select(PayrollLine).where(PayrollLine.snapshot_id == s.id)).all()
    db.session.execute(insert(PayrollLine), [dict(snapshot_id=new_id, period_id=p.id, emp_no=ln.emp_no,
                                                  item_code=ln.item_code, amount=ln.amount) for ln in lines])
    msgs.append("[D01 중복] EMP0020 급여 행 복사")

    # D02 — 항목 중복 입력
    s = _snap(p.id, "EMP0021")
    ot = _line(s, "OT")
    db.session.add(PayrollLine(snapshot_id=s.id, period_id=p.id, emp_no="EMP0021", item_code="OT", amount=ot.amount))
    msgs.append("[D02 중복] EMP0021 연장근로수당 이중 입력")

    # M01 — 당월 데이터 삭제
    s = _snap(p.id, "EMP0022")
    db.session.execute(delete(PayrollLine).where(PayrollLine.snapshot_id == s.id))
    db.session.delete(s)
    msgs.append("[M01 누락] EMP0022 11월 급여 삭제")

    # M03 — 국민연금 0원 (합계도 맞춰서 순수 누락 상황 재현)
    s = _snap(p.id, "EMP0023")
    np_ = _line(s, "NP")
    amt = np_.amount
    np_.amount = 0
    _line(s, "TOTAL_DED").amount -= amt
    _line(s, "NET").amount += amt
    s.total_deduct -= amt
    s.net_pay += amt
    msgs.append("[M03 누락] EMP0023 국민연금 0원")

    # A01 — 지급합계만 부풀림
    s = _snap(p.id, "EMP0024")
    _line(s, "TOTAL_PAY").amount += 1_000_000
    s.total_pay += 1_000_000
    msgs.append("[A01 이상] EMP0024 지급합계 +1,000,000원 (항목 합과 불일치)")

    # A03 — 국민연금 상한 초과
    s = _snap(p.id, "EMP0025")
    np_ = _line(s, "NP")
    d = 300_000 - np_.amount
    np_.amount = 300_000
    _line(s, "TOTAL_DED").amount += d
    _line(s, "NET").amount -= d
    s.total_deduct += d
    s.net_pay -= d
    msgs.append("[A03 이상] EMP0025 국민연금 300,000원")

    # A08 — 직급 변동 없이 기본급 인상
    s = _snap(p.id, "EMP0026")
    _line(s, "BASE").amount += 500_000
    _line(s, "TOTAL_PAY").amount += 500_000
    _line(s, "NET").amount += 500_000
    s.total_pay += 500_000
    s.net_pay += 500_000
    msgs.append("[A08 이상] EMP0026 기본급 +500,000원 (직급 변동 없음)")

    msgs.append(add_kim_cheolsu(p))
    msgs.append(add_demo_clients())
    db.session.commit()
    return msgs


NEW_EMP, TEMPLATE_EMP = "EMP0301", "EMP0013"


def add_kim_cheolsu(nov):
    """시연용 가상 직원 김철수 추가 (EMP0013 급여를 복사, 11월에 이슈 발생)."""
    if db.session.get(Employee, NEW_EMP):
        return "[추가] 김철수 이미 있음 — 건너뜀"
    t = db.session.get(Employee, TEMPLATE_EMP)
    db.session.add(Employee(emp_no=NEW_EMP, name="김철수", gender="남", birth_date="1986-05-17",
                            birth6_hash=birth6_hash("860517"), division=t.division, team=t.team, grade=t.grade,
                            position=t.position, hire_date="2016-04-04", employment_type="정규직",
                            annual_salary=t.annual_salary, perf_grade="B", status="재직"))
    allow = {a.item_code: a.amount for a in db.session.scalars(
        select(EmployeeAllowance).where(EmployeeAllowance.emp_no == TEMPLATE_EMP))}
    for code, amt in allow.items():
        db.session.add(EmployeeAllowance(emp_no=NEW_EMP, item_code=code, amount=amt))
    nontax = sum(allow.get(k, 0) for k in ("MEAL", "TRANS", "CAR"))

    next_id = (db.session.scalar(select(func.max(PayrollSnapshot.id))) or 0) + 1
    for s in db.session.scalars(select(PayrollSnapshot).where(PayrollSnapshot.emp_no == TEMPLATE_EMP)).all():
        amt = {ln.item_code: ln.amount for ln in db.session.scalars(
            select(PayrollLine).where(PayrollLine.snapshot_id == s.id))}
        ot_h, absent = s.overtime_h, s.absent_days
        if s.period_id == nov.id:  # 11월 이슈: 결근 2일, 초과근무 +10시간, 고정수당 누락
            absent, ot_h = 2, (s.overtime_h or 0) + 10
            amt["FIXED"] = 0
            amt["OT"] = round(amt["BASE"] / 209 * 1.5 * ot_h)
            amt["ABSENT_DED"] = round(amt["BASE"] / 21 * absent)
            pay = sum(amt[k] for k in ("BASE", "FIXED", "OT", "NIGHT", "HOLIDAY", "INCENTIVE", "NEWYEAR",
                                       "CHUSEOK", "PERF")) - amt["ABSENT_DED"]
            old_tax, tax = amt["TOTAL_PAY"] - nontax, pay - nontax
            amt["TOTAL_PAY"] = pay
            amt["NP"] = round(min(tax * 0.045, 270_000))
            amt["HI"] = round(tax * 0.03545)
            amt["LTC"] = round(amt["HI"] * 0.1281)
            amt["EI"] = round(tax * 0.009)
            amt["IT"] = round(amt["IT"] * tax / old_tax)
            amt["LIT"] = amt["IT"] // 10
            amt["TOTAL_DED"] = sum(amt[k] for k in ("NP", "HI", "LTC", "EI", "IT", "LIT"))
            amt["NET"] = amt["TOTAL_PAY"] - amt["TOTAL_DED"]
        elif amt.get("INCENTIVE", 0) > 30_000:  # 원본 직원과 금액이 똑같지 않게 인센티브만 조금 다르게
            for k, d in (("INCENTIVE", -30_000), ("TOTAL_PAY", -30_000), ("NET", -30_000)):
                amt[k] += d
        db.session.add(PayrollSnapshot(id=next_id, period_id=s.period_id, emp_no=NEW_EMP, name="김철수",
                                       division=s.division, team=s.team, grade=s.grade, position=s.position,
                                       total_pay=amt["TOTAL_PAY"], total_deduct=amt["TOTAL_DED"], net_pay=amt["NET"],
                                       overtime_h=ot_h, late_days=s.late_days, absent_days=absent))
        for code, a in amt.items():
            db.session.add(PayrollLine(snapshot_id=next_id, period_id=s.period_id, emp_no=NEW_EMP,
                                       item_code=code, amount=a))
        next_id += 1
    for a in db.session.scalars(select(AttendanceMonthly).where(AttendanceMonthly.emp_no == TEMPLATE_EMP,
                                                                AttendanceMonthly.source == "HR")).all():
        nov_m = a.year == nov.year and a.month == nov.month
        db.session.add(AttendanceMonthly(source="HR", emp_no=NEW_EMP, year=a.year, month=a.month,
                                         absent_days=2 if nov_m else a.absent_days, late_days=a.late_days,
                                         overtime_h=(a.overtime_h or 0) + 10 if nov_m else a.overtime_h))
    return "[추가] 시연용 가상 직원 EMP0301 김철수 (11월: 결근 2일·초과근무 +10h·고정수당 누락)"


def add_demo_clients():
    """시연용 가상 고객사 5곳 + 직원 급여 데이터 (seeds/demo_clients.py)."""
    from app.services.clients import ensure_default
    from demo_clients import add_demo_clients as _add
    ensure_default()
    return _add()
