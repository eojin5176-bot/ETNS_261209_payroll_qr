"""시연용 가상 고객사 + 가상 직원 급여 데이터 생성 (시연용 DB 전용).

- 넥스트라인 직원 중 한 명의 1~12월 급여를 '틀'로 삼아, 금액을 직원마다 0.82~1.18배로 바꿔 만든 가상 인물입니다.
- 실존 인물·기업이 아닙니다. 원본 엑셀(data/)과 운영 DB(payroll.db)는 건드리지 않습니다.
- 4대보험·합계는 바뀐 금액으로 다시 계산해 검수에서 오류로 잡히지 않게 맞춥니다.
"""
import random

from sqlalchemy import func, select

from app.extensions import db
from app.models import (AttendanceMonthly, Client, Employee, EmployeeAllowance, PayrollLine, PayrollSnapshot,
                        User, UserClient)
from app.services.loader import birth6_hash

CLIENTS = [  # 코드, 이름, 인원, 사번 시작, 부서 목록
    ("D01", "한빛물산(주)", 38, 1001, ["경영지원팀", "영업1팀", "영업2팀", "물류팀"]),
    ("D02", "새솔테크(주)", 26, 2001, ["개발1팀", "개발2팀", "기획팀", "경영지원팀"]),
    ("D03", "대성푸드(주)", 32, 3001, ["생산1팀", "생산2팀", "품질관리팀", "영업팀"]),
    ("D04", "미래로지스(주)", 22, 4001, ["운송팀", "창고운영팀", "고객지원팀"]),
    ("D05", "그린바이오(주)", 16, 5001, ["연구소", "생산팀", "경영지원팀"]),
]
SUR = "김이박최정강조윤장임한오서신권황안송류전홍고문양손배백허유남심노하곽성차주우구민진나지엄채원천방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용예봉경"
GIVEN = ["민준", "서연", "도윤", "지우", "하준", "서윤", "은우", "지민", "시우", "수아", "주원", "하은", "예준", "지유", "유준",
         "채원", "건우", "윤서", "현우", "다은", "우진", "소율", "선우", "예린", "연우", "지안", "정우", "수빈", "승현", "가윤",
         "태윤", "나은", "민재", "서진", "준혁", "하린", "지호", "유나", "성민", "다인", "재원", "은서", "동현", "예나", "승우"]
PAY = ("BASE", "FIXED", "OT", "NIGHT", "HOLIDAY", "INCENTIVE", "NEWYEAR", "CHUSEOK", "PERF")
NONTAX = ("MEAL", "TRANS", "CAR")


def _recalc(amt, nontax, orig_tax_base):
    pay = sum(amt.get(k, 0) for k in PAY) - amt.get("ABSENT_DED", 0)
    tax = pay - nontax
    amt["TOTAL_PAY"] = pay
    amt["NP"] = round(min(tax * 0.045, 270_000))
    amt["HI"] = round(tax * 0.03545)
    amt["LTC"] = round(amt["HI"] * 0.1281)
    amt["EI"] = round(tax * 0.009)
    amt["IT"] = round(amt.get("IT", 0) * tax / orig_tax_base) if orig_tax_base > 0 else 0
    amt["LIT"] = amt["IT"] // 10
    amt["TOTAL_DED"] = sum(amt[k] for k in ("NP", "HI", "LTC", "EI", "IT", "LIT"))
    amt["NET"] = amt["TOTAL_PAY"] - amt["TOTAL_DED"]


def add_demo_clients():
    rnd = random.Random(20251209)
    existing_names = set(db.session.scalars(select(Employee.name)))
    admins = db.session.scalars(select(User).where(User.role == "ADMIN")).all()
    # 틀로 쓸 넥스트라인 직원: 12개월 급여가 모두 있고 시연용 이상 데이터를 넣지 않은 사람
    full = db.session.execute(select(PayrollSnapshot.emp_no).group_by(PayrollSnapshot.emp_no)
                              .having(func.count(PayrollSnapshot.id) == 12)).scalars().all()
    pool = sorted(e for e in full if e.startswith("EMP0") and e not in {f"EMP00{n}" for n in range(20, 27)}
                  and e != "EMP0301")
    next_id = (db.session.scalar(select(func.max(PayrollSnapshot.id))) or 0) + 1
    msgs = []
    for code, cname, n, start, teams in CLIENTS:
        if not db.session.get(Client, code):
            db.session.add(Client(code=code, name=cname))
            for u in admins:
                db.session.add(UserClient(user_id=u.id, client_code=code))
        if db.session.scalar(select(func.count(Employee.emp_no)).where(Employee.client_code == code)):
            msgs.append(f"{cname} 직원 이미 있음")
            continue
        for i in range(n):
            tpl_no = rnd.choice(pool)
            t = db.session.get(Employee, tpl_no)
            while True:
                name = rnd.choice(SUR) + rnd.choice(GIVEN)
                if name not in existing_names:
                    existing_names.add(name)
                    break
            emp_no = f"EMP{start + i}"
            f = rnd.uniform(0.82, 1.18)
            y = rnd.randint(1972, 2000)
            birth = f"{y}-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d}"
            team = t.team  # 부서 체계는 틀 직원과 같게 (영업인센티브는 영업본부만 받는 규칙 때문)
            db.session.add(Employee(
                emp_no=emp_no, name=name, gender=rnd.choice("남여"), birth_date=birth,
                birth6_hash=birth6_hash(birth[2:4] + birth[5:7] + birth[8:10]), division=t.division,
                team=team, grade=t.grade, position=t.position, hire_date=f"{rnd.randint(2010, 2024)}-{rnd.randint(1, 12):02d}-01",
                employment_type=t.employment_type, annual_salary=round((t.annual_salary or 0) * f, -4),
                perf_grade=t.perf_grade, status="재직", client_code=code))
            allow = {}
            for a in db.session.scalars(select(EmployeeAllowance).where(EmployeeAllowance.emp_no == tpl_no)):
                allow[a.item_code] = round(a.amount * f, -3)
                db.session.add(EmployeeAllowance(emp_no=emp_no, item_code=a.item_code, amount=allow[a.item_code]))
            nontax = sum(allow.get(k, 0) for k in NONTAX)
            orig_nontax = sum(a.amount for a in db.session.scalars(select(EmployeeAllowance).where(
                EmployeeAllowance.emp_no == tpl_no, EmployeeAllowance.item_code.in_(NONTAX))))
            for s in db.session.scalars(select(PayrollSnapshot).where(PayrollSnapshot.emp_no == tpl_no)).all():
                amt = {ln.item_code: ln.amount for ln in db.session.scalars(
                    select(PayrollLine).where(PayrollLine.snapshot_id == s.id))}
                orig_tax = amt.get("TOTAL_PAY", 0) - orig_nontax
                for k in PAY + ("ABSENT_DED",):
                    if amt.get(k):
                        amt[k] = round(amt[k] * f)
                if amt.get("FIXED") and allow:  # 고정수당 = 세부 수당 합
                    amt["FIXED"] = sum(allow.values())
                _recalc(amt, nontax, orig_tax * f)
                db.session.add(PayrollSnapshot(id=next_id, period_id=s.period_id, emp_no=emp_no, name=name,
                                               division=s.division, team=s.team, grade=s.grade,
                                               position=s.position, total_pay=amt["TOTAL_PAY"],
                                               total_deduct=amt["TOTAL_DED"], net_pay=amt["NET"],
                                               overtime_h=s.overtime_h, late_days=s.late_days, absent_days=s.absent_days))
                for k, v in amt.items():
                    db.session.add(PayrollLine(snapshot_id=next_id, period_id=s.period_id, emp_no=emp_no,
                                               item_code=k, amount=v))
                next_id += 1
            for a in db.session.scalars(select(AttendanceMonthly).where(AttendanceMonthly.emp_no == tpl_no)).all():
                db.session.add(AttendanceMonthly(source=a.source, emp_no=emp_no, year=a.year, month=a.month,
                                                 work_days=a.work_days, absent_days=a.absent_days,
                                                 late_days=a.late_days, avg_late_min=a.avg_late_min,
                                                 overtime_h=a.overtime_h, remote_days=a.remote_days))
        db.session.commit()
        msgs.append(f"{cname} {n}명")
    return "[추가] 시연용 가상 고객사·직원: " + ", ".join(msgs) + " (급여관리자에게 배정)"


def demo_client_reports(user="시연관리자"):
    """시연용 고객사(D01~D05)도 넥스트라인과 같은 달까지 검수 리포트를 확정하고, 나머지 달은 자동 초안을 만든다."""
    from datetime import datetime

    from app.extensions import db
    from app.models import AuditReport, Client, ReportHistory
    from app.services import clients as CL
    from app.services import summary as S
    from app.services.engine import latest_run, previous_period, run_analysis
    from app.services.report import build_excel, report_path, save_report
    from sqlalchemy import select

    codes = [c.code for c in db.session.scalars(select(Client)) if c.code.startswith("D")]
    msgs = []
    for p in S.periods():
        run = latest_run(p.id)
        if not run:
            continue
        nxl_done = CL.is_confirmed(p.id, CL.DEFAULT_CODE)
        todo = [c for c in codes if CL.emp_nos(c) and not CL.is_confirmed(p.id, c)
                and S.period_totals(p.id, CL.emp_nos(c))[0]["count"]]
        if not todo:
            continue
        if p.status == "확정":
            p.status = "검수중"
        run_analysis(p.id, run.prev_period_id, "demo")  # 고객사 데이터까지 포함해 다시 검수
        run = latest_run(p.id)
        for c in todo:
            r, _ = save_report(p, run, c, user, auto=True)
            if nxl_done:
                r.status, r.approved_by, r.approved_at = "확정", user, datetime.now()
                db.session.add(ReportHistory(report_id=r.id, action="승인·확정", actor=user, comment="시연 데이터"))
                CL.confirm(p, c, user, r.approved_at)
                db.session.flush()
                r.file_path = str(build_excel(r, report_path(r)))
        CL.sync_period_status(p)
        db.session.commit()
        msgs.append(f"{p.label}: 고객사 {len(todo)}곳 리포트 {'확정' if nxl_done else '초안'}")
    return msgs
