"""F3-2·F3-3 임직원용 QR 안내 페이지 (로그인 없이 QR 토큰 + 생년월일 확인)."""
import hmac
from datetime import datetime, timedelta

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from sqlalchemy import select

from ..extensions import db
from ..models import Employee, Inquiry, PayPeriod, QrToken
from ..services import summary as S
from ..services.loader import birth6_hash, to_birth6
from . import log_access

bp = Blueprint("employee", __name__, url_prefix="/p")

FAQ = [
    ("왜 매달 실수령액이 조금씩 다른가요?",
     "초과근무·결근·인센티브처럼 매달 달라지는 항목이 있고, 지급액이 바뀌면 세금·보험료도 함께 바뀌기 때문입니다."),
    ("국민연금은 왜 늘지 않나요?", "국민연금은 월 270,000원 상한이 있어서 급여가 일정 금액 이상이면 더 늘지 않습니다."),
    ("결근공제가 잘못된 것 같아요.", "연차를 신청했는데 결근으로 처리됐다면 팀장 확인 후 인재성장팀에 정정을 요청해 주세요. "
                            "확인되면 다음 달 급여에서 환급됩니다."),
    ("이의신청은 언제까지 할 수 있나요?", "급여명세서를 받은 날로부터 5영업일 이내에 인재성장팀에 서면으로 신청하면 됩니다."),
    ("세금은 나중에 다시 계산되나요?", "네. 매달 떼는 소득세는 간이세액표 기준의 예상 금액이며, 연말정산 때 최종 정산됩니다."),
]


def _token_or_404(token):
    t = db.session.get(QrToken, token)
    if not t or t.revoked or t.expires_at < datetime.now():
        abort(404)
    return t


def _verified(token):
    v = session.get("qr_ok", {})
    exp = v.get(token)
    return exp and datetime.fromisoformat(exp) > datetime.now()


@bp.route("/<token>", methods=["GET", "POST"])
def verify(token):
    t = _token_or_404(token)
    if _verified(token):
        return redirect(url_for("employee.view", token=token))
    locked = t.locked_until and t.locked_until > datetime.now()
    if request.method == "POST" and not locked:
        emp = db.session.get(Employee, t.emp_no)
        birth6 = "".join(ch for ch in request.form.get("birth6", "") if ch.isdigit())
        ok = emp and len(birth6) == 6 and hmac.compare_digest(emp.birth6_hash or "", birth6_hash(birth6))
        log_access(t.emp_no, "QR 본인확인", success=bool(ok), actor=f"qr:{token[:8]}")
        if ok:
            t.fail_count = 0
            db.session.commit()
            qr_ok = session.get("qr_ok", {})
            qr_ok[token] = (datetime.now() + timedelta(minutes=30)).isoformat()
            session["qr_ok"] = qr_ok
            return redirect(url_for("employee.view", token=token))
        t.fail_count = (t.fail_count or 0) + 1
        if t.fail_count >= current_app.config["QR_MAX_FAIL"]:
            t.locked_until = datetime.now() + timedelta(minutes=current_app.config["QR_LOCK_MINUTES"])
            t.fail_count = 0
            locked = True
        db.session.commit()
        if not locked:
            flash(f"생년월일이 맞지 않습니다. ({t.fail_count}/{current_app.config['QR_MAX_FAIL']}회)", "error")
    demo_birth6 = None
    if current_app.config.get("WEB_DEMO") or current_app.config.get("TODAY"):  # 시연용: 화면에 예시 생년월일 안내
        e = db.session.get(Employee, t.emp_no)
        demo_birth6 = to_birth6(e.birth_date) if e and e.birth_date else None
    return render_template("emp_verify.html", token=token, locked=locked, locked_until=t.locked_until,
                           demo_birth6=demo_birth6)


@bp.route("/<token>/view")
def view(token):
    t = _token_or_404(token)
    if not _verified(token):
        return redirect(url_for("employee.verify", token=token))
    period = db.session.get(PayPeriod, t.period_id)
    emp0 = db.session.get(Employee, t.emp_no)
    report = S.report_ready(period.id, emp0.client_code if emp0 else None)
    prev = db.session.get(PayPeriod, report.prev_period_id) if report else None
    emp = db.session.get(Employee, t.emp_no)
    detail = S.employee_period_detail(t.emp_no, period, prev)
    if not detail:
        abort(404)
    log_access(t.emp_no, "QR 급여안내 열람", actor=f"qr:{token[:8]}")
    # 확정 리포트 기준 원인만, 원인 미상(C99)과 단순 세금 연동(C08)은 카드에서 제외
    cards = [c for c in detail["causes"] if c.cause_code not in ("C99",) and c.message] if report else []
    return render_template("emp_view.html", token=token, emp=emp, period=period, prev=prev, d=detail,
                           cards=cards, trend=S.net_trend(t.emp_no, period), faq=FAQ,
                           cause_names=S.CAUSE_NAMES)


@bp.route("/<token>/inquiry", methods=["POST"])
def inquiry(token):
    t = _token_or_404(token)
    if not _verified(token):
        return redirect(url_for("employee.verify", token=token))
    q = request.form.get("question", "").strip()
    if not q:
        flash("문의 내용을 적어 주세요.", "error")
    else:
        db.session.add(Inquiry(emp_no=t.emp_no, period_id=t.period_id, channel="QR폼",
                               type=request.form.get("type") or "기타", question=q[:2000]))
        db.session.commit()
        flash("문의가 접수되었습니다. 담당자가 확인 후 연락드립니다.", "success")
    return redirect(url_for("employee.view", token=token) + "#inquiry")
