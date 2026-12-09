"""업로드 → 전월 비교·이상 탐지 → 고객사별 검수 리포트 초안까지 자동 처리."""
from sqlalchemy import func, select

from ..extensions import db
from ..models import PayrollSnapshot
from . import clients as CL
from . import summary as S
from .engine import latest_run, previous_period, run_analysis
from .report import client_label, save_report


def _has_data(period, scope):
    return bool(period) and db.session.scalar(select(func.count(PayrollSnapshot.id)).where(
        PayrollSnapshot.period_id == period.id, PayrollSnapshot.emp_no.in_(scope))) > 0


def auto_review(labels, code, user="자동"):
    """올린 달(과 그 다음 달)을 다시 검수하고, 그 고객사 리포트 초안을 만든다. 결과 안내 문구 목록을 돌려준다."""
    msgs, done = [], set()
    targets = []
    for label in labels:
        p = S.period_by_label(label)
        if not p:
            continue
        targets.append(p)
        nxt = S.period_by_label(f"{p.year + (p.month == 12)}-{p.month % 12 + 1:02d}")
        if nxt and latest_run(nxt.id):  # 다음 달은 이미 검수한 적 있을 때만 다시 (비교 기준이 바뀌므로)
            targets.append(nxt)
    scope = CL.emp_nos(code)
    name = client_label(code)
    for p in targets:
        if p.id in done:
            continue
        done.add(p.id)
        prev = previous_period(p)
        if not _has_data(prev, scope):
            msgs.append(("info", f"{name} {p.label_kr}: 비교할 전월 급여가 없어 자동 검수를 건너뛰었습니다."))
            continue
        if p.status == "확정" or CL.is_confirmed(p.id, code):
            continue
        try:
            res = run_analysis(p.id, prev.id, user)
        except ValueError as e:
            msgs.append(("error", str(e)))
            continue
        run = latest_run(p.id)
        r, new = save_report(p, run, code, user, auto=True)
        db.session.commit()
        s = S.analysis_summary(p, prev, scope)
        high = s["severity"]["높음"]
        msgs.append(("success",
                     f"{name} {p.label_kr} 자동 검수 완료 ({res['elapsed']}초) — 이상 {s['anomaly_total']}건"
                     f"(높음 {high}), 원인 미상 {s['c99_emps']}명 → 검수 리포트 v{r.version} "
                     f"{'초안을 만들었습니다' if new else '초안을 새로 고쳤습니다'}.", r.id))
    return msgs
