"""화면·리포트·응대 가이드가 함께 쓰는 조회 함수."""
import json
from collections import Counter

from sqlalchemy import func, or_, select

from ..extensions import db
from ..models import (Anomaly, AttendanceDaily, AuditReport, Cause, CauseTemplate, DetectRule, Employee,
                      EmployeeAllowance, Inquiry, PayItem, PayPeriod, PayrollLine, PayrollSnapshot, Variance)
from .engine import won

SEVERITY_ORDER = {"높음": 0, "중간": 1, "낮음": 2}
CAUSE_NAMES = {"C01": "초과근무 변동", "C02": "결근 공제", "C03": "명절 상여", "C04": "성과급",
               "C05": "영업인센티브", "C06": "승진·직책 변경", "C07": "고정수당 변동",
               "C08": "세금·보험료 연동", "C99": "원인 미상"}


def periods():
    return db.session.scalars(select(PayPeriod).order_by(PayPeriod.year, PayPeriod.month)).all()


def period_by_label(label):
    try:
        y, m = label.split("-")
        return db.session.scalar(select(PayPeriod).where(PayPeriod.year == int(y), PayPeriod.month == int(m)))
    except (ValueError, AttributeError):
        return None


def item_map():
    return {i.code: i for i in db.session.scalars(select(PayItem).order_by(PayItem.sort_order))}


def latest_confirmed_period():
    return db.session.scalar(select(PayPeriod).where(PayPeriod.status == "확정")
                             .order_by(PayPeriod.year.desc(), PayPeriod.month.desc()))


def period_totals(period_id, scope=None):
    """본부별·전사 지급/공제/실수령 합계 (사원별 첫 행 기준). scope: 고객사 직원 사번 집합."""
    q = select(PayrollSnapshot.emp_no, func.min(PayrollSnapshot.id).label("sid")).where(
        PayrollSnapshot.period_id == period_id)
    if scope is not None:
        q = q.where(PayrollSnapshot.emp_no.in_(scope))
    sub = q.group_by(PayrollSnapshot.emp_no).subquery()
    rows = db.session.execute(
        select(PayrollSnapshot.division, func.count(), func.sum(PayrollSnapshot.total_pay),
               func.sum(PayrollSnapshot.total_deduct), func.sum(PayrollSnapshot.net_pay))
        .join(sub, sub.c.sid == PayrollSnapshot.id).group_by(PayrollSnapshot.division)).all()
    by_div = {r[0]: dict(count=r[1], pay=r[2] or 0, ded=r[3] or 0, net=r[4] or 0) for r in rows}
    total = dict(count=sum(v["count"] for v in by_div.values()), pay=sum(v["pay"] for v in by_div.values()),
                 ded=sum(v["ded"] for v in by_div.values()), net=sum(v["net"] for v in by_div.values()))
    return total, by_div


def _in(col, scope):
    return col.in_(scope) if scope is not None else True


def analysis_summary(period, prev, scope=None):
    cur_total, cur_div = period_totals(period.id, scope)
    prv_total, prv_div = period_totals(prev.id, scope) if prev else ({}, {})
    anomalies = db.session.scalars(select(Anomaly).where(Anomaly.period_id == period.id,
                                                         _in(Anomaly.emp_no, scope))).all()
    sev = Counter(a.severity for a in anomalies)
    by_rule = Counter(a.rule_code for a in anomalies)
    by_cat = Counter(a.category for a in anomalies)
    by_status = Counter(a.status for a in anomalies)
    item_diff = db.session.execute(
        select(Variance.item_code, func.sum(Variance.diff)).where(Variance.period_id == period.id,
                                                                   _in(Variance.emp_no, scope))
        .group_by(Variance.item_code)).all()
    causes = Counter(c for (c,) in db.session.execute(
        select(Cause.cause_code).where(Cause.period_id == period.id, _in(Cause.emp_no, scope))))
    c99_emps = db.session.scalar(select(func.count(func.distinct(Cause.emp_no)))
                                 .where(Cause.period_id == period.id, Cause.cause_code == "C99",
                                        _in(Cause.emp_no, scope)))
    divisions = sorted(set(cur_div) | set(prv_div))
    return dict(
        period=period.label, prev=prev.label if prev else None,
        cur=cur_total, prv=prv_total,
        divisions=[dict(name=d, cur=cur_div.get(d, {}).get("pay", 0), prv=prv_div.get(d, {}).get("pay", 0),
                        cur_net=cur_div.get(d, {}).get("net", 0), prv_net=prv_div.get(d, {}).get("net", 0))
                   for d in divisions],
        severity={k: sev.get(k, 0) for k in ["높음", "중간", "낮음"]},
        by_rule=dict(sorted(by_rule.items())), by_category=dict(by_cat), by_status=dict(by_status),
        anomaly_total=len(anomalies),
        item_diff={k: int(v or 0) for k, v in item_diff},
        causes={k: causes.get(k, 0) for k in CAUSE_NAMES},
        c99_emps=c99_emps or 0,
    )


def search_employees(q):
    q = (q or "").strip()
    if not q:
        return []
    conds = [Employee.name.contains(q)]
    digits = "".join(ch for ch in q if ch.isdigit())
    if q.upper().startswith("EMP"):
        conds.append(Employee.emp_no == q.upper())
    elif digits and digits == q:
        conds.append(Employee.emp_no == f"EMP{int(digits):04d}")
    return db.session.scalars(select(Employee).where(or_(*conds)).order_by(Employee.name, Employee.emp_no)
                              .limit(50)).all()


def employee_period_detail(emp_no, period, prev):
    """개인 급여 상세: 항목별 전월·당월, 원인, 이상 탐지."""
    items = item_map()

    def amounts(pid):
        if not pid:
            return {}
        sid = db.session.scalar(select(func.min(PayrollSnapshot.id))
                                .where(PayrollSnapshot.period_id == pid, PayrollSnapshot.emp_no == emp_no))
        if not sid:
            return None
        rows = db.session.execute(select(PayrollLine.item_code, PayrollLine.amount)
                                  .where(PayrollLine.snapshot_id == sid)).all()
        out = {}
        for code, amt in rows:
            out.setdefault(code, amt)
        snap = db.session.get(PayrollSnapshot, sid)
        out["_snap"] = snap
        return out

    cur = amounts(period.id)
    prv = amounts(prev.id) if prev else None
    if cur is None:
        return None
    lines = []
    for code, it in items.items():
        if it.category == "고정세부":
            continue
        a = (prv or {}).get(code, 0) if prv else None
        b = cur.get(code, 0)
        if (a or 0) == 0 and b == 0:
            continue
        lines.append(dict(code=code, name=it.name, category=it.category, prev=a, cur=b,
                          diff=None if a is None else b - a, easy=it.easy_desc, formula=it.formula_desc))
    allowances = [dict(name=items[a.item_code].name, amount=a.amount, easy=items[a.item_code].easy_desc,
                       formula=items[a.item_code].formula_desc)
                  for a in db.session.scalars(select(EmployeeAllowance).where(EmployeeAllowance.emp_no == emp_no))
                  if a.amount and a.item_code in items]
    causes = db.session.scalars(select(Cause).where(Cause.period_id == period.id, Cause.emp_no == emp_no)
                                .order_by(Cause.id)).all()
    causes = sorted(causes, key=lambda c: (c.cause_code == "C99", -abs(c.amount_effect or 0)))
    anomalies = db.session.scalars(select(Anomaly).where(Anomaly.period_id == period.id,
                                                         Anomaly.emp_no == emp_no)).all()
    anomalies = sorted(anomalies, key=lambda a: SEVERITY_ORDER.get(a.severity, 9))
    absent = db.session.scalars(select(AttendanceDaily).where(
        AttendanceDaily.emp_no == emp_no, AttendanceDaily.date.like(f"{period.label}-%"),
        AttendanceDaily.status != "정상").order_by(AttendanceDaily.date)).all()
    return dict(cur=cur, prv=prv, snap=cur["_snap"], prev_snap=(prv or {}).get("_snap"), lines=lines,
                allowances=allowances, causes=causes, anomalies=anomalies, attendance_issues=absent)


def net_trend(emp_no, upto_period, n=6):
    ps = [p for p in periods() if (p.year, p.month) <= (upto_period.year, upto_period.month)][-n:]
    out = []
    for p in ps:
        v = db.session.scalar(select(PayrollSnapshot.net_pay).where(
            PayrollSnapshot.period_id == p.id, PayrollSnapshot.emp_no == emp_no).order_by(PayrollSnapshot.id))
        out.append(dict(label=f"{p.month}월", value=v))
    return out


def agent_guide(detail, period, prev, emp):
    """F4-3 응대 가이드: 핵심 답변·상세 설명·확인 포인트·후속 조치."""
    tpls = {t.cause_code: t for t in db.session.scalars(select(CauseTemplate))}
    snap, psnap = detail["snap"], detail["prev_snap"]
    net_diff = (snap.net_pay - psnap.net_pay) if psnap else None
    main = [c for c in detail["causes"] if c.cause_code not in ("C08", "C99")]
    top = sorted(main, key=lambda c: -abs(c.amount_effect or 0))[:2]
    names = " · ".join(CAUSE_NAMES[c.cause_code] for c in top)
    if net_diff is None:
        headline = f"{period.label_kr} 실수령액은 {won(snap.net_pay)}입니다 (비교할 전월 데이터 없음)."
    elif net_diff == 0:
        headline = f"{period.label_kr} 실수령액은 {won(snap.net_pay)}으로 전월과 같습니다."
    else:
        headline = (f"{period.label_kr} 실수령액은 {won(snap.net_pay)}으로 전월보다 {won(abs(net_diff))} "
                    f"{'늘었' if net_diff > 0 else '줄었'}으며, 주 원인은 {names or '세금·보험료 변동'}입니다.")
    c99 = [c for c in detail["causes"] if c.cause_code == "C99"]
    if c99:
        items = json.loads(c99[0].evidence or "{}").get("items", "")
        headline += f" 단, 자동으로 원인을 찾지 못한 변동({items})이 있어 담당자 확인이 필요합니다."
    scripts, checks, follows = [], [], []
    for c in detail["causes"]:
        ev = json.loads(c.evidence or "{}")
        scripts.append(dict(code=c.cause_code, name=CAUSE_NAMES.get(c.cause_code, c.cause_code),
                            text=ev.get("agent_script", c.message), effect=c.amount_effect))
        t = tpls.get(c.cause_code)
        if t:
            checks += [x for x in (t.check_points or "").split("|") if x and x not in checks]
            if t.follow_up and t.follow_up not in follows:
                follows.append(t.follow_up)
    follows.append("과지급이 확인되면 익월 급여에서 차감 정산합니다(본인 동의 필수). "
                   "이의신청은 급여명세서 수령 후 5영업일 이내 인재성장팀에 서면으로 신청합니다.")
    blocked = any(c.cause_code == "C99" for c in detail["causes"]) or \
        any(a.status == "수정필요" or (a.severity == "높음" and a.status in ("미확인", "확인중"))
            for a in detail["anomalies"])
    copy_text = "\n".join([f"[{emp.name}님 {period.label_kr} 급여 안내]", headline, ""] +
                          [f"- {s['text']}" for s in scripts if s["code"] != "C99"] +
                          ["", "추가 문의는 인재성장팀으로 연락 주세요."])
    # ── 30초 요약용 간결 데이터 ──
    top3 = sorted(main, key=lambda c: -abs(c.amount_effect or 0))[:3]
    short = [dict(name=CAUSE_NAMES.get(c.cause_code, c.cause_code), effect=c.amount_effect or 0,
                  text=c.message) for c in top3]
    rules = rules_map()
    reasons = [f"원인 미상 변동: {json.loads(c.evidence or '{}').get('items', '')}" for c in c99]
    reasons += [f"{a.rule_code} {rules[a.rule_code].name if a.rule_code in rules else ''} ({a.status})"
                for a in detail["anomalies"]
                if a.status == "수정필요" or (a.severity == "높음" and a.status in ("미확인", "확인중"))]
    if blocked:
        steps = [("공감·안내", f"{emp.name}님, 문의 주신 {period.label_kr} 급여는 지금 급여 담당자가 확인 중인 항목이 있습니다."),
                 ("약속", "정확한 금액과 사유를 확인한 뒤 1~2영업일 안에 다시 연락드리겠습니다."),
                 ("기록", "문의 내용을 '접수'로 등록하고 급여 담당자에게 전달하세요. 금액·사유를 추측해서 말하지 마세요.")]
    else:
        if net_diff:
            first = (f"{period.label_kr} 실수령액은 {won(snap.net_pay)}으로 전월보다 "
                     f"{won(abs(net_diff))} {'늘었' if net_diff > 0 else '줄었'}습니다.")
        else:
            first = f"{period.label_kr} 실수령액은 {won(snap.net_pay)}으로 전월과 같습니다."
        why = (", ".join(f"{x['name']}({'+' if x['effect'] > 0 else '−'}{won(abs(x['effect']))})" for x in short[:2])
               or "세금·보험료 소폭 변동")
        steps = [("결론", first),
                 ("이유", f"주된 이유는 {why} 때문입니다."),
                 ("마무리", "명세서의 해당 항목에서 확인하실 수 있고, 더 궁금하신 점은 인재성장팀으로 연락 주세요.")]
    verdict = ("stop", "⛔ 즉답 금지 · 확인 후 회신") if blocked else         ("ok", "✅ 바로 안내 가능") if detail.get("confirmed") else ("warn", "🟡 안내 가능 (리포트 미확정 · 참고용)")
    return dict(headline=headline, scripts=scripts, checks=checks, follows=follows, blocked=blocked,
                copy_text=copy_text, net_diff=net_diff, short=short, steps=steps, reasons=reasons,
                key_checks=checks[:3], verdict=verdict)


def report_ready(period_id, client_code=None):
    """확정된 검수 리포트 (client_code를 주면 그 고객사 리포트)."""
    q = select(AuditReport).where(AuditReport.period_id == period_id, AuditReport.status == "확정")
    if client_code:
        q = q.where(AuditReport.client_code == client_code)
    return db.session.scalar(q.order_by(AuditReport.version.desc()))


def inquiry_stats(scope=None):
    rows = db.session.scalars(select(Inquiry).where(_in(Inquiry.emp_no, scope))).all()
    by_month = Counter(r.created_at.strftime("%Y-%m") for r in rows if r.created_at)
    return dict(total=len(rows), by_type=dict(Counter(r.type for r in rows)),
                by_channel=dict(Counter(r.channel for r in rows)), by_status=dict(Counter(r.status for r in rows)),
                by_month=dict(sorted(by_month.items())))


def rules_map():
    return {r.code: r for r in db.session.scalars(select(DetectRule))}


def urgent_items(role, client=None):
    """긴급 처리 필요 목록 — 대시보드 상단 패널과 메뉴 배지에 사용 (선택한 고객사 기준)."""
    from flask import url_for

    from .clients import is_confirmed, scope_for
    items = []
    code = client.code if client else None
    scope = scope_for(code)
    open_periods = [p for p in periods() if p.status != "확정" and not is_confirmed(p.id, code)]
    if role in ("ADMIN", "REVIEWER"):
        for p in reversed(open_periods):
            high = db.session.scalar(select(func.count()).select_from(Anomaly).where(
                Anomaly.period_id == p.id, Anomaly.severity == "높음", Anomaly.status.in_(("미확인", "확인중")),
                _in(Anomaly.emp_no, scope)))
            if high:
                items.append(dict(level="high", count=high, area="analysis",
                                  title=f"{p.label_kr} 심각도 '높음' 이상 건 미처리",
                                  desc="중복·누락·합계 불일치 등 — 급여 지급 전에 반드시 확인하세요",
                                  link=url_for("analysis.view", label=p.label, tab="anomalies", severity="높음")))
            fix = db.session.scalar(select(func.count()).select_from(Anomaly).where(
                Anomaly.period_id == p.id, Anomaly.status == "수정필요", _in(Anomaly.emp_no, scope)))
            if fix:
                items.append(dict(level="high", count=fix, area="analysis", title=f"{p.label_kr} '수정필요'로 표시된 건",
                                  desc="급여 데이터 수정 후 다시 검수를 실행해야 합니다",
                                  link=url_for("analysis.view", label=p.label, tab="anomalies", status="수정필요")))
            c99 = db.session.scalar(select(func.count(func.distinct(Cause.emp_no))).where(
                Cause.period_id == p.id, Cause.cause_code == "C99", _in(Cause.emp_no, scope)))
            if c99:
                items.append(dict(level="high", count=c99, area="analysis", title=f"{p.label_kr} 원인 미상 변동 직원",
                                  desc="자동으로 원인을 찾지 못했습니다 — 문의가 오면 즉답하지 마세요",
                                  link=url_for("analysis.view", label=p.label, tab="causes", cause="C99")))
        pend = db.session.scalar(select(func.count()).select_from(AuditReport).where(
            AuditReport.status == "검토요청", AuditReport.client_code == code if code else True))
        if pend:
            items.append(dict(level="warn", count=pend, area="reports", title="승인 대기 중인 검수 리포트",
                              desc="검토자 승인이 있어야 급여가 확정되고 QR 안내를 발행할 수 있습니다",
                              link=url_for("reports.index")))
    wait = db.session.scalar(select(func.count()).select_from(Inquiry).where(Inquiry.status == "접수",
                                                                             _in(Inquiry.emp_no, scope)))
    if wait:
        items.append(dict(level="warn", count=wait, area="inquiry", title="답변 대기 중인 임직원 문의",
                          desc="QR 안내 화면 등으로 접수된 문의입니다", link=url_for("inquiry.inquiries", status="접수")))
    corr = db.session.scalar(select(func.count()).select_from(Inquiry).where(Inquiry.status == "정정필요",
                                                                             _in(Inquiry.emp_no, scope)))
    if corr:
        items.append(dict(level="high", count=corr, area="inquiry", title="급여 정정이 필요한 문의",
                          desc="정정 처리 후 상태를 '답변완료'로 바꿔 주세요", link=url_for("inquiry.inquiries", status="정정필요")))
    return items


def latest_analyzed_period():
    from ..models import AnalysisRun
    pid = db.session.scalar(select(AnalysisRun.period_id).join(PayPeriod, PayPeriod.id == AnalysisRun.period_id)
                            .order_by(PayPeriod.year.desc(), PayPeriod.month.desc()))
    return db.session.get(PayPeriod, pid) if pid else None


def similar_employees(q, limit=10):
    """검색 결과가 없을 때 비슷한 이름 추천 (같은 성 + 이름 글자 일부 일치 우선)."""
    q = (q or "").strip()
    if len(q) < 2 or not q[0].isalpha():
        return []
    rest = set(q[1:])
    cands = db.session.scalars(select(Employee).where(
        or_(Employee.name.startswith(q[0]), *[Employee.name.contains(ch) for ch in rest]))).all()

    def score(e):
        s = 2 if e.name[:1] == q[0] else 0
        return s + sum(1 for ch in set(e.name[1:]) if ch in rest)
    cands = [e for e in cands if score(e) >= 1]
    return sorted(cands, key=lambda e: (-score(e), e.name))[:limit]


def employee_issues(emp, period):
    """검색 결과 카드용: 해당 월 급여 변동 이슈 요약."""
    from .engine import latest_run, previous_period
    run = latest_run(period.id)
    prev = run.prev_period if run else previous_period(period)
    d = employee_period_detail(emp.emp_no, period, prev)
    if not d:
        return dict(emp=emp, has_data=False)
    snap, ps = d["snap"], d["prev_snap"]
    causes = [c for c in d["causes"] if c.cause_code != "C08"]
    causes = sorted(causes, key=lambda c: (c.cause_code != "C99", -abs(c.amount_effect or 0)))[:4]
    anomalies = d["anomalies"]
    open_high = [a for a in anomalies if a.status == "수정필요" or (a.severity == "높음" and a.status in ("미확인", "확인중"))]
    c99 = any(c.cause_code == "C99" for c in d["causes"])
    other = db.session.execute(
        select(PayPeriod, func.count(Anomaly.id)).join(Anomaly, Anomaly.period_id == PayPeriod.id)
        .where(Anomaly.emp_no == emp.emp_no, PayPeriod.id != period.id)
        .group_by(PayPeriod.id).order_by(PayPeriod.year, PayPeriod.month)).all()
    return dict(emp=emp, has_data=True, analyzed=bool(run), prev=prev, snap=snap, prev_snap=ps,
                net_diff=(snap.net_pay - ps.net_pay) if ps else None,
                pay_diff=(snap.total_pay - ps.total_pay) if ps else None,
                causes=causes, anomalies=anomalies, urgent=bool(open_high or c99), c99=c99,
                open_high=len(open_high), other_periods=[(p, n) for p, n in other])
