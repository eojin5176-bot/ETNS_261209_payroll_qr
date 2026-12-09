"""시연용 — 고객사 급여 일정, 인사 변동, 기준·특이사항과 변경 이력.

시연 기준일(2025-12-18)에 맞춰 마감 임박·지급일 경과·인사 미반영 사례가 보이도록 만든다.
모두 가상 데이터이며 시연용 DB에만 넣는다 (python manage.py demo).
"""
from datetime import datetime

from sqlalchemy import select

from app.extensions import db
from app.models import (Anomaly, AuditReport, Cause, ChangeLog, Client, ClientNote, Employee, HrEvent, PayPeriod,
                        PayrollLine, PayrollSnapshot, ReportHistory, Variance)
from app.services import clients as CL
from app.services import ops as O

ADMIN = "급여관리자"

# 고객사: (자료 제출일, 지급일, 다음 달 지급, 고객사 담당)
SCHEDULES = {
    "NXL": (15, 25, False, "인재성장팀 박인사 과장"),
    "D01": (10, 20, False, "총무팀 이급여 대리"),
    "D02": (18, 25, False, "경영지원팀 최정산 주임"),
    "D03": (20, 10, True, "인사팀 정보상 차장"),
    "D04": (5, 31, False, "관리팀 한노무 과장"),
    "D05": (12, 24, False, "경영지원팀 오재무 대리"),
}

NOTES = {
    "NXL": [
        ("산정 기준", "기본급", "계약 연봉 ÷ 12 에서 고정수당을 뺀 금액", "2025-01"),
        ("산정 기준", "연장근로수당", "(기본급 ÷ 209) × 1.5 × 초과근무시간 — 초과근무시간은 인사팀 근태 자료 기준", "2025-01"),
        ("산정 기준", "결근 공제", "기본급 ÷ 21 × 결근일수", "2025-01"),
        ("수당 기준", "교통비", "정규직·계약직에게 고정 지급, 파견직은 지급하지 않음", "2025-01"),
        ("수당 기준", "영업 인센티브", "영업본부 직원에게만 지급 (실적 확정 후 다음 달 반영)", "2025-01"),
        ("수당 기준", "명절 상여", "1월(설)·9월(추석)에 지급 — 해당 월에 상여 0원이면 누락 의심", "2025-01"),
        ("공제 기준", "4대보험", "정부 고시 요율 적용 — '세법·정책 변경' 메뉴의 요율과 자동 연동", "2025-01"),
        ("공제 기준", "지방소득세", "소득세의 10%", "2025-01"),
        ("업무 특이사항", "자료 제출 방식", "매달 15일까지 인사팀이 급여·근태 엑셀 2종을 메일로 보냄", "2025-10"),
        ("업무 특이사항", "12월 연말정산", "12월 급여 자료와 함께 연말정산 사전 자료(부양가족 변동)를 요청할 것", "2025-12"),
    ],
    "D01": [("업무 특이사항", "지급일 주말 처리", "20일이 주말·공휴일이면 직전 영업일에 지급", "2025-01"),
            ("수당 기준", "식대", "월 20만 원 (비과세)", "2025-01")],
    "D02": [("업무 특이사항", "자료 지연 잦음", "제출 기한 2일 전에 담당자에게 미리 연락할 것", "2025-06")],
    "D03": [("산정 기준", "익월 지급", "당월 급여를 다음 달 10일에 지급 — 퇴사자 정산 시 주의", "2025-01")],
    "D04": [("업무 특이사항", "말일 지급", "자료는 5일까지 엑셀로 받음, 말일 지급", "2025-01"),
            ("공제 기준", "사내 대출 상환", "대상자 3명 매달 공제 — 명단은 고객사가 매달 보내 줌", "2025-04")],
    "D05": [("수당 기준", "자격 수당", "기사 자격 보유자 월 5만 원", "2025-03")],
}

# 변경 이력 예시 (과거 날짜)
HISTORY = [
    ("NXL", "급여 일정", "넥스트라인(주)", "수정", "자료 제출 10일까지 · 지급 25일", "자료 제출 15일까지 · 지급 25일",
     "고객사 요청 — 근태 마감이 늦어짐", "2025-09-29 10:12"),
    ("NXL", "기준·특이사항", "자료 제출 방식", "등록", "", "[업무 특이사항] 자료 제출 방식: 매달 15일까지 인사팀이 급여·근태 엑셀 2종을 메일로 보냄 (적용 2025-10~)",
     "일정 변경에 맞춰 등록", "2025-09-29 10:15"),
    ("NXL", "기준·특이사항", "영업 인센티브", "수정", "[수당 기준] 영업 인센티브: 영업본부 직원에게만 지급",
     "[수당 기준] 영업 인센티브: 영업본부 직원에게만 지급 (실적 확정 후 다음 달 반영)", "고객사 인센티브 규정 개정", "2025-11-04 14:30"),
    ("D04", "기준·특이사항", "사내 대출 상환", "등록", "", "[공제 기준] 사내 대출 상환: 대상자 3명 매달 공제 (적용 2025-04~)",
     "고객사 신규 제도", "2025-03-27 09:40"),
]

# NXL 인사 변동 사례: (사번, 종류, 날짜, 메모)
EVENTS = [
    ("EMP0150", "퇴사", "2025-11-30", "자발적 퇴사 — 고객사 통보 11/20"),  # 12월에도 급여가 있음 → 미반영
    ("EMP0180", "휴직", "2025-12-01", "육아휴직 1년 (무급)"),  # 12월 기본급 그대로 → 미반영
    ("EMP0210", "복직", "2025-11-03", "육아휴직 복직"),  # 11월 급여 있음 → 반영됨
    ("EMP0240", "휴직", "2025-12-22", "병가 휴직 3개월"),  # 1월 급여 데이터 없음 → 대기
]


def demo_ops():
    msgs = []
    for code, (sub, pay, nxt, contact) in SCHEDULES.items():
        if db.session.get(Client, code):
            s = O.schedule(code)
            s.submit_day, s.pay_day, s.pay_next_month, s.contact, s.updated_by = sub, pay, nxt, contact, ADMIN
    db.session.query(ClientNote).delete()
    for code, rows in NOTES.items():
        for cat, title, content, eff in rows:
            db.session.add(ClientNote(client_code=code, category=cat, title=title, content=content,
                                      effective_from=eff, updated_by=ADMIN,
                                      updated_at=datetime.strptime(eff, "%Y-%m")))
    db.session.query(ChangeLog).delete()
    for code, target, name, action, before, after, reason, at in HISTORY:
        db.session.add(ChangeLog(client_code=code, target=target, target_name=name, action=action, before=before,
                                 after=after, reason=reason, changed_by=ADMIN,
                                 changed_at=datetime.strptime(at, "%Y-%m-%d %H:%M")))
    db.session.commit()
    msgs.append(f"급여 일정 {len(SCHEDULES)}곳, 기준·특이사항 {sum(map(len, NOTES.values()))}건, 변경 이력 {len(HISTORY)}건")

    # 인사 변동: 인사 자료의 입사일 + 사례 4건
    db.session.query(HrEvent).delete()
    db.session.commit()
    n = sum(O.import_hires(c.code, ADMIN) for c in db.session.scalars(select(Client)))
    for emp_no, typ, d, note in EVENTS:
        e = db.session.get(Employee, emp_no)
        if e:
            db.session.add(HrEvent(client_code=e.client_code, emp_no=emp_no, name=e.name, event_type=typ,
                                   event_date=d, note=note, created_by=ADMIN))
    db.session.flush()
    for emp_no, *_ in EVENTS:
        e = db.session.get(Employee, emp_no)
        if e:
            e.status = O.status_from_events(emp_no) or "재직"
    db.session.commit()
    msgs.append(f"인사 변동: 입사(인사 자료) {n}건 + 사례 {len(EVENTS)}건")

    # 11월: 시연용 고객사(D01~D05)는 확정 (넥스트라인 11월은 이상 건 처리 중이라 미확정 → 지급일 경과 알림 사례)
    p11 = db.session.scalar(select(PayPeriod).where(PayPeriod.year == 2025, PayPeriod.month == 11))
    p12 = db.session.scalar(select(PayPeriod).where(PayPeriod.year == 2025, PayPeriod.month == 12))
    for p, codes, label in ((p11, ["D01", "D02", "D03", "D04", "D05"], "11월"), (p12, ["D05"], "12월")):
        if not p:
            continue
        for c in codes:
            r = db.session.scalar(select(AuditReport).where(AuditReport.period_id == p.id, AuditReport.client_code == c)
                                  .order_by(AuditReport.version.desc()))
            if r and r.status != "확정":
                r.status, r.approved_by, r.approved_at = "확정", "인재성장팀장", datetime.now()
                db.session.add(ReportHistory(report_id=r.id, action="승인·확정", actor="인재성장팀장", comment="시연 데이터"))
                CL.confirm(p, c, "인재성장팀장", r.approved_at)
        msgs.append(f"{label}: {', '.join(codes)} 확정")
    # 12월 새솔테크는 검토 요청 상태 (검토 대기 사례)
    if p12:
        r = db.session.scalar(select(AuditReport).where(AuditReport.period_id == p12.id, AuditReport.client_code == "D02")
                              .order_by(AuditReport.version.desc()))
        if r and r.status == "작성":
            r.status = "검토요청"
            db.session.add(ReportHistory(report_id=r.id, action="검토요청", actor=ADMIN, comment="시연 데이터"))
    # 12월 대성푸드는 아직 자료를 받지 못한 상태 (제출 기한 D-2 알림 사례) — 시연용 고객사 데이터만 지움
    if p12:
        emps = list(CL.emp_nos("D03"))
        for m in (PayrollLine, PayrollSnapshot, Variance, Anomaly, Cause):
            db.session.query(m).filter(m.period_id == p12.id, m.emp_no.in_(emps)).delete(synchronize_session=False)
        for r in db.session.scalars(select(AuditReport).where(AuditReport.period_id == p12.id,
                                                              AuditReport.client_code == "D03")).all():
            db.session.query(ReportHistory).filter(ReportHistory.report_id == r.id).delete()
            db.session.delete(r)
        CL.sync_period_status(p12)
        msgs.append("12월: 대성푸드 자료 미수령 상태로")
    db.session.commit()
    return msgs
