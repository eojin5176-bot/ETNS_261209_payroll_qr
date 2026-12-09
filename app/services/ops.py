"""고객사 운영 관리 — 급여 일정·진행 현황, 인사 변동 반영 확인, 기준·특이사항과 변경 이력.

- 진행 단계는 따로 입력하지 않고 데이터로 판단한다
  (자료 수령 → 비교·검수 → 이상 처리 → 검토·확정 → 명세서 송부).
- 인사 변동(입사·퇴사·휴직·복직)은 급여 데이터와 맞춰 '반영됨 / 미반영 / 대기'를 자동 판정한다.
"""
import calendar
from datetime import date, datetime

from flask import current_app
from sqlalchemy import func, select

from ..extensions import db
from ..models import (AnalysisRun, Anomaly, AuditReport, ChangeLog, Client, ClientNote, ClientPeriod,
                      ClientSchedule, Employee, HrEvent, MailLog, PayPeriod, PayrollLine, PayrollSnapshot)

STEPS = ["자료 수령", "비교·검수", "이상 처리", "검토·확정", "명세서 송부"]
EVENT_TYPES = ["입사", "퇴사", "휴직", "복직"]
NOTE_CATEGORIES = ["산정 기준", "수당 기준", "공제 기준", "업무 특이사항"]
SUBMIT_ALERT_DAYS = 3  # 자료 제출 기한 며칠 전부터 알림
PAY_ALERT_DAYS = 7  # 지급일 며칠 전부터 알림


def today():
    from .policies import today as t
    return t()


# ── 급여 일정 ──────────────────────────────────────────────
def schedule(code):
    s = db.session.get(ClientSchedule, code)
    if not s:
        s = ClientSchedule(client_code=code, submit_day=10, pay_day=25, pay_next_month=False)
        db.session.add(s)
        db.session.flush()
    return s


def _day(y, m, d):
    return date(y, m, min(d, calendar.monthrange(y, m)[1]))


def due_dates(s, period):
    """급여 월의 자료 제출 기한과 지급일."""
    y, m = period.year, period.month
    submit = _day(y, m, s.submit_day or 10)
    if s.pay_next_month:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return submit, _day(y, m, s.pay_day or 25)


def day_text(d):
    """D-3 / D-day / 3일 지남."""
    n = (d - today()).days
    return "D-day" if n == 0 else (f"D-{n}" if n > 0 else f"{-n}일 지남")


def work_period():
    """기준일이 속한 급여 월 (없으면 가장 최근 급여 월)."""
    t = today()
    p = db.session.scalar(select(PayPeriod).where(PayPeriod.year == t.year, PayPeriod.month == t.month))
    return p or db.session.scalar(select(PayPeriod).order_by(PayPeriod.year.desc(), PayPeriod.month.desc()))


def prev_period(p):
    y, m = (p.year - 1, 12) if p.month == 1 else (p.year, p.month - 1)
    return db.session.scalar(select(PayPeriod).where(PayPeriod.year == y, PayPeriod.month == m))


def progress(code, period):
    """고객사 × 급여 월 진행 단계."""
    emps = select(Employee.emp_no).where(Employee.client_code == code)
    n_data = db.session.scalar(select(func.count()).select_from(PayrollSnapshot).where(
        PayrollSnapshot.period_id == period.id, PayrollSnapshot.emp_no.in_(emps)))
    ran = bool(db.session.scalar(select(func.count(AnalysisRun.id)).where(AnalysisRun.period_id == period.id)))
    open_high = db.session.scalar(select(func.count(Anomaly.id)).where(
        Anomaly.period_id == period.id, Anomaly.emp_no.in_(emps),
        ((Anomaly.severity == "높음") & Anomaly.status.in_(("미확인", "확인중"))) | (Anomaly.status == "수정필요")))
    confirmed = bool(db.session.scalar(select(func.count(ClientPeriod.id)).where(
        ClientPeriod.period_id == period.id, ClientPeriod.client_code == code)))
    report = db.session.scalar(select(AuditReport).where(AuditReport.period_id == period.id,
                                                         AuditReport.client_code == code)
                               .order_by(AuditReport.version.desc()))
    sent = db.session.scalar(select(func.count(func.distinct(MailLog.emp_no))).where(
        MailLog.period_id == period.id, MailLog.status == "성공", MailLog.emp_no.in_(emps)))
    done = [n_data > 0, n_data > 0 and ran, n_data > 0 and ran and not open_high, confirmed, sent > 0]
    for i in range(1, len(done)):  # 앞 단계가 안 끝났으면 뒤 단계도 미완료
        done[i] = done[i] and done[i - 1]
    stage = next((i for i, d in enumerate(done) if not d), len(STEPS))
    detail = ["", "", f"미처리 {open_high}건" if open_high else "",
              ("검토 대기" if report and report.status == "검토요청" else
               ("초안 작성됨" if report else "")) if not confirmed else "",
              f"{sent}명 발송" if sent else ""]
    return dict(done=done, stage=stage, stage_name=STEPS[stage] if stage < len(STEPS) else "완료",
                n_data=n_data, open_high=open_high, confirmed=confirmed, sent=sent, detail=detail)


def board(clients, period):
    rows = []
    for c in clients:
        s = schedule(c.code)
        submit, pay = due_dates(s, period)
        pg = progress(c.code, period)
        t = today()
        alerts = []
        if not pg["done"][0] and (submit - t).days <= SUBMIT_ALERT_DAYS:
            alerts.append(("high" if submit <= t else "warn", f"자료 제출 기한 {day_text(submit)} — 아직 자료를 받지 못함"))
        if not pg["confirmed"] and (pay - t).days <= PAY_ALERT_DAYS:
            alerts.append(("high" if (pay - t).days <= 3 else "warn",
                           f"지급일 {day_text(pay)} — 아직 확정 전 (현재 단계: {pg['stage_name']})"))
        elif pg["confirmed"] and not pg["sent"] and (pay - t).days <= 3:
            alerts.append(("warn", f"지급일 {day_text(pay)} — 명세서를 아직 보내지 않음"))
        notes = db.session.scalar(select(func.count(ClientNote.id)).where(
            ClientNote.client_code == c.code, ClientNote.active.is_(True), ClientNote.category == "업무 특이사항"))
        rows.append(dict(client=c, s=s, submit=submit, pay=pay, submit_txt=day_text(submit), pay_txt=day_text(pay),
                         pg=pg, alerts=alerts, notes=notes))
    rows.sort(key=lambda r: (not r["alerts"], r["pg"]["stage"] >= len(STEPS), r["pay"]))
    return rows


def deadline_alerts(clients):
    """대시보드 '긴급 처리 필요'용 — 기준 월 마감 임박 + 지난달 지급일이 지났는데 미확정."""
    p = work_period()
    if not p:
        return []
    out = []
    for r in board(clients, p):
        for lvl, msg in r["alerts"]:
            out.append((lvl, r["client"].name, p, msg))
    pp = prev_period(p)
    if pp:
        for c in clients:
            _, pay = due_dates(schedule(c.code), pp)
            pg = progress(c.code, pp) if pay < today() else None
            if pg and pg["n_data"] and not pg["confirmed"]:
                out.append(("high", c.name, pp, f"지급일({pay:%m/%d})이 지났는데 아직 확정 전"))
    return out


# ── 인사 변동 ──────────────────────────────────────────────
def _period_of(y, m):
    return db.session.scalar(select(PayPeriod).where(PayPeriod.year == y, PayPeriod.month == m))


def _shift(y, m, k):
    m += k
    while m > 12:
        y, m = y + 1, m - 12
    while m < 1:
        y, m = y - 1, m + 12
    return y, m


def _snap(period, emp_no):
    return db.session.scalar(select(PayrollSnapshot).where(PayrollSnapshot.period_id == period.id,
                                                           PayrollSnapshot.emp_no == emp_no))


def _base(period, emp_no):
    if not period:
        return None
    return db.session.scalar(select(PayrollLine.amount).where(PayrollLine.period_id == period.id,
                                                              PayrollLine.emp_no == emp_no,
                                                              PayrollLine.item_code == "BASE"))


def check_event(ev):
    """(상태, 설명, 확인한 급여 월) — 상태: 반영됨 / 미반영 / 대기."""
    try:
        d = datetime.strptime(ev.event_date, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return "대기", "날짜 형식을 확인하세요 (YYYY-MM-DD)", None
    if ev.event_type in ("입사", "복직"):
        y, m = (d.year, d.month) if (ev.event_type == "입사" or d.day <= 15) else _shift(d.year, d.month, 1)
    else:  # 퇴사·휴직: 다음 달부터 급여가 없어야/줄어야 함 (1일자 휴직은 그 달부터)
        y, m = (d.year, d.month) if (ev.event_type == "휴직" and d.day == 1) else _shift(d.year, d.month, 1)
    p = _period_of(y, m)
    label = f"{y}년 {m}월"
    if not p:
        return "대기", f"{label} 급여 데이터가 아직 없습니다", None
    s = _snap(p, ev.emp_no)
    if ev.event_type == "입사":
        return (("반영됨", f"{label} 급여에 포함됨", p) if s else
                ("미반영", f"입사했는데 {label} 급여 데이터가 없습니다", p))
    if ev.event_type == "복직":
        return (("반영됨", f"{label} 급여 재개 확인", p) if s and (s.total_pay or 0) > 0 else
                ("미반영", f"복직했는데 {label} 급여가 없습니다", p))
    if ev.event_type == "퇴사":
        return (("미반영", f"퇴사 후인 {label}에도 급여 {s.total_pay or 0:,}원이 있습니다", p) if s else
                ("반영됨", f"{label}부터 급여 없음 확인", p))
    # 휴직: 급여가 없거나 기본급이 휴직 전보다 줄어야 반영
    if not s:
        return "반영됨", f"{label}부터 급여 없음(무급 휴직) 확인", p
    before = _base(_period_of(*_shift(d.year, d.month, -1)), ev.emp_no)
    now_base = _base(p, ev.emp_no)
    if before and now_base is not None and now_base < before:
        return "반영됨", f"{label} 기본급 {before:,} → {now_base:,}원으로 조정됨", p
    return "미반영", f"휴직인데 {label} 기본급이 그대로입니다 ({(now_base or 0):,}원)", p


def events(code):
    rows = db.session.scalars(select(HrEvent).where(HrEvent.client_code == code)
                              .order_by(HrEvent.event_date.desc(), HrEvent.id.desc())).all()
    out = []
    for ev in rows:
        st, msg, p = check_event(ev)
        if ev.done and st == "미반영":
            st, msg = "확인 완료", msg + " — 담당자가 확인 완료 처리"
        out.append(dict(ev=ev, state=st, msg=msg, period=p))
    return out


def unregistered(code, period):
    """급여에서 보이는 변동인데 인사 변동이 등록되지 않은 직원 (전월 대비 생기거나 사라짐)."""
    pp = prev_period(period) if period else None
    if not pp:
        return []
    emps = {e.emp_no: e for e in db.session.scalars(select(Employee).where(Employee.client_code == code))}
    cur = set(db.session.scalars(select(PayrollSnapshot.emp_no).where(PayrollSnapshot.period_id == period.id,
                                                                     PayrollSnapshot.emp_no.in_(list(emps)))))
    prv = set(db.session.scalars(select(PayrollSnapshot.emp_no).where(PayrollSnapshot.period_id == pp.id,
                                                                     PayrollSnapshot.emp_no.in_(list(emps)))))
    lo, hi = f"{pp.year}-{pp.month:02d}-01", f"{period.year}-{period.month:02d}-31"
    evs = db.session.scalars(select(HrEvent).where(HrEvent.client_code == code, HrEvent.event_date >= lo,
                                                   HrEvent.event_date <= hi)).all()
    has = {(e.emp_no, e.event_type) for e in evs}
    out = []
    for emp in sorted(prv - cur):
        if not ({(emp, "퇴사"), (emp, "휴직")} & has):
            e = emps.get(emp)
            out.append(dict(emp=e, kind="퇴사·휴직 미등록?",
                            msg=f"{pp.month}월엔 급여가 있었는데 {period.month}월 급여가 없습니다"))
    for emp in sorted(cur - prv):
        if not ({(emp, "입사"), (emp, "복직")} & has):
            e = emps.get(emp)
            out.append(dict(emp=e, kind="입사·복직 미등록?",
                            msg=f"{period.month}월에 새로 급여가 생겼습니다 (입사일 {e.hire_date if e else '-'})"))
    return out


def import_hires(code, user):
    """인사 마스터의 입사일로 '입사' 변동을 자동 등록 (급여 데이터가 있는 연도만, 이미 있으면 건너뜀)."""
    years = {str(y) for y in db.session.scalars(select(PayPeriod.year).distinct())}
    have = set(db.session.scalars(select(HrEvent.emp_no).where(HrEvent.client_code == code,
                                                               HrEvent.event_type == "입사")))
    n = 0
    for e in db.session.scalars(select(Employee).where(Employee.client_code == code)):
        if e.hire_date and e.hire_date[:4] in years and e.emp_no not in have:
            db.session.add(HrEvent(client_code=code, emp_no=e.emp_no, name=e.name, event_type="입사",
                                   event_date=e.hire_date[:10], source="인사자료", created_by=user))
            n += 1
    db.session.commit()
    return n


def status_from_events(emp_no):
    ev = db.session.scalar(select(HrEvent).where(HrEvent.emp_no == emp_no, HrEvent.event_date <= today().isoformat())
                           .order_by(HrEvent.event_date.desc(), HrEvent.id.desc()))
    if not ev:
        return None
    return {"퇴사": "퇴사", "휴직": "휴직"}.get(ev.event_type, "재직")


def unreflected_count(code):
    return sum(1 for r in events(code) if r["state"] == "미반영")


# ── 기준·특이사항, 변경 이력 ─────────────────────────────────
def log_change(target, target_name, action, before="", after="", client_code=None, reason="", user=""):
    db.session.add(ChangeLog(client_code=client_code, target=target, target_name=target_name, action=action,
                             before=before or "", after=after or "", reason=reason or "", changed_by=user))


def schedule_text(s):
    pay = ("다음 달 " if s.pay_next_month else "") + ("말일" if (s.pay_day or 0) >= 31 else f"{s.pay_day}일")
    sub = "말일" if (s.submit_day or 0) >= 31 else f"{s.submit_day}일"
    return f"자료 제출 {sub}까지 · 지급 {pay}" + (f" · 담당 {s.contact}" if s.contact else "")


def notes(code, include_inactive=False):
    q = select(ClientNote).where(ClientNote.client_code == code)
    if not include_inactive:
        q = q.where(ClientNote.active.is_(True))
    rows = db.session.scalars(q.order_by(ClientNote.category, ClientNote.id)).all()
    return {c: [n for n in rows if n.category == c] for c in NOTE_CATEGORIES}


def history(code=None, limit=100):
    q = select(ChangeLog)
    if code:
        q = q.where((ChangeLog.client_code == code) | ChangeLog.client_code.is_(None))
    return db.session.scalars(q.order_by(ChangeLog.changed_at.desc(), ChangeLog.id.desc()).limit(limit)).all()


def client_names():
    return {c.code: c.name for c in db.session.scalars(select(Client))}


def config_today_note():
    t = current_app.config.get("TODAY")
    return t.strftime("%Y-%m-%d") if t else None
