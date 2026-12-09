"""급여명세서 + 개인별 QR 메일 송부 (Etners Mail Gate API).

- 테스트 모드(MAIL_MODE=test): 모든 메일을 담당자 본인(NOTIFY_EMAIL)에게 보냄. 최대 MAIL_TEST_MAX건.
- 실제 모드(MAIL_MODE=live): 임직원 이메일로 1인 1통 발송. 이메일이 없는 직원은 '건너뜀'.
- API 키는 .env에서만 읽고, 화면·로그에 절대 출력하지 않음.
"""
import base64
import json
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime

from flask import current_app, render_template
from markupsafe import escape
from sqlalchemy import select

from ..extensions import db
from ..models import Employee, MailLog, PayPeriod, QrToken
from . import summary as S


def mail_settings():
    c = current_app.config
    notify = c["NOTIFY_EMAIL"] if valid_email(c["NOTIFY_EMAIL"]) else ""
    key = c["MAIL_API_KEY"] or ""
    return dict(mode="실제" if c["MAIL_MODE"] == "live" else "테스트",
                has_key=len(key) > 10 and key.isascii() and "발급" not in key and bool(c["MAIL_API_URL"]),
                notify=notify, test_max=c["MAIL_TEST_MAX"], url=c["MAIL_API_URL"])


def valid_email(v):
    return bool(re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", (v or "").strip(), re.ASCII))


def logo_b64():
    """로고 이미지(base64). static/brand/logo.png(정식 로고)가 있으면 우선 사용."""
    from pathlib import Path
    d = Path(current_app.static_folder) / "brand"
    f = d / "logo.png" if (d / "logo.png").exists() else d / "etners-mark.png"
    return base64.b64encode(f.read_bytes()).decode() if f.exists() else ""


def logo_is_custom():
    from pathlib import Path
    return (Path(current_app.static_folder) / "brand" / "logo.png").exists()


def _won(v):
    return f"{v:,}원" if v is not None else "-"


def build_mail(emp, period, prev, token, qr_url, qr_png_bytes):
    """메일 제목·HTML 본문·첨부파일(QR 이미지, 명세서 HTML)을 만든다."""
    d = S.employee_period_detail(emp.emp_no, period, prev)
    if not d:
        return None
    snap, ps = d["snap"], d["prev_snap"]
    qr_b64 = base64.b64encode(qr_png_bytes).decode()
    pay = [ln for ln in d["lines"] if ln["category"] in ("지급", "차감")]
    ded = [ln for ln in d["lines"] if ln["category"] == "공제"]
    causes = [c for c in d["causes"] if c.cause_code not in ("C08", "C99")][:3]
    diff = (snap.net_pay - ps.net_pay) if ps else None
    cfg = current_app.config
    from .clients import client_name_of
    client = client_name_of(emp.emp_no)
    subject = f"[{client}] {period.label_kr} 급여명세서 안내 ({emp.name}님)"
    logo = logo_b64()
    html = render_template("mail_payslip.html", emp=emp, period=period, snap=snap, ps=ps, diff=diff,
                           pay=pay, ded=ded, causes=causes, qr_b64=qr_b64, qr_url=qr_url, logo_b64=logo, logo_wide=logo_is_custom(),
                           client=client, company=cfg["COMPANY_NAME"])
    slip = render_template("payslips.html", period=period, logo_b64=logo, logo_wide=logo_is_custom(),
                           slips=[dict(emp=emp, detail=d, url=qr_url, qr=qr_b64, client=client)])
    stem = f"{period.year}{period.month:02d}_{emp.emp_no}"
    attachments = [
        dict(filename=f"급여안내QR_{stem}.png", content_type="image/png", content=qr_b64),
        dict(filename=f"급여명세서_{stem}.html", content_type="text/html",
             content=base64.b64encode(slip.encode("utf-8")).decode()),
    ]
    return subject, html, attachments


def post_mail(to, subject, html, attachments):
    """Mail Gate API 호출. 성공 여부와 짧은 메시지를 돌려준다 (API 키는 메시지에 넣지 않음)."""
    c = current_app.config
    if not c["MAIL_API_KEY"]:
        return False, "MAIL_API_KEY가 .env에 없습니다"
    body = json.dumps(dict(to=[to], subject=subject, body=html, body_type="html",
                           attachments=attachments)).encode("utf-8")
    req = urllib.request.Request(c["MAIL_API_URL"], data=body, method="POST",
                                 headers={"Content-Type": "application/json", "X-API-Key": c["MAIL_API_KEY"]})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return 200 <= r.status < 300, f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        reason = {401: "API 키 인증 실패", 403: "발송 권한 없음(본인 외 발송 제한 등)",
                  429: "발송 한도 초과", 422: "요청 형식 오류"}.get(e.code, "서버 오류")
        return False, f"HTTP {e.code} {reason}"
    except Exception as e:  # 네트워크 오류 등
        return False, f"연결 실패: {type(e).__name__}"


def plan_targets(period, only_unsent=True, emp_nos=None, scope=None):
    """송부 대상: 유효 QR이 있는 직원. (emp, token, 수신주소, 건너뛸 사유)"""
    c = current_app.config
    live = c["MAIL_MODE"] == "live"
    from ..models import PayrollSnapshot
    toks = {t.emp_no: t for t in db.session.scalars(select(QrToken).where(
        QrToken.period_id == period.id, QrToken.revoked.is_(False), QrToken.expires_at > datetime.now()))}
    payees = set(db.session.scalars(select(PayrollSnapshot.emp_no).where(PayrollSnapshot.period_id == period.id)))
    if scope is not None:  # 선택한 고객사 직원만
        payees &= scope
    sent = {m.emp_no for m in db.session.scalars(select(MailLog).where(
        MailLog.period_id == period.id, MailLog.status == "성공",
        MailLog.mode == ("실제" if live else "테스트")))}
    emps = {e.emp_no: e for e in db.session.scalars(select(Employee).where(Employee.emp_no.in_(list(payees))))}
    out = []
    for no in sorted(payees):
        if emp_nos and no not in emp_nos:
            continue
        if only_unsent and no in sent:
            continue
        e = emps.get(no)
        if not e:
            continue
        to = (e.email or "") if live else c["NOTIFY_EMAIL"]
        out.append(dict(emp=e, token=toks.get(no), to=to, skip=None if to else "이메일 없음"))
    if not live:
        out = out[:c["MAIL_TEST_MAX"]]
    return out


def start_batch(period, targets, user_name, qr_url_fn, qr_png_fn):
    """발송 기록을 '대기'로 만들고 백그라운드에서 한 통씩 보낸다."""
    c = current_app.config
    mode = "실제" if c["MAIL_MODE"] == "live" else "테스트"
    batch = uuid.uuid4().hex[:12]
    for t in targets:
        db.session.add(MailLog(batch_id=batch, period_id=period.id, emp_no=t["emp"].emp_no, to_addr=t["to"],
                               mode=mode, status="건너뜀" if t["skip"] else "대기", error=t["skip"],
                               sent_by=user_name))
    db.session.commit()
    app = current_app._get_current_object()
    jobs = [(t["emp"].emp_no, t["token"].token) for t in targets if not t["skip"] and t["token"]]
    for t in targets:  # QR이 없으면(발행 실패 등) 건너뜀 처리
        if not t["skip"] and not t["token"]:
            log = db.session.scalar(select(MailLog).where(MailLog.batch_id == batch, MailLog.emp_no == t["emp"].emp_no))
            log.status, log.error = "건너뜀", "유효한 QR 없음"
    db.session.commit()
    rep = S.report_ready(period.id)
    prev_id = rep.prev_period_id if rep else None

    def work():
        with app.app_context(), app.test_request_context():
            p = db.session.get(PayPeriod, period.id)
            prev = db.session.get(PayPeriod, prev_id) if prev_id else None
            for i, (emp_no, token) in enumerate(jobs):
                log = db.session.scalar(select(MailLog).where(MailLog.batch_id == batch, MailLog.emp_no == emp_no))
                emp = db.session.get(Employee, emp_no)
                built = build_mail(emp, p, prev, token, qr_url_fn(token), qr_png_fn(token))
                if not built:
                    log.status, log.error = "건너뜀", "급여 데이터 없음"
                else:
                    subject, html, att = built
                    if mode == "테스트":
                        subject = f"[테스트·원래 수신자 {emp.name} {emp.emp_no}] " + subject
                    ok, msg = post_mail(log.to_addr, subject, html, att)
                    log.status, log.error = ("성공", None) if ok else ("실패", msg)
                    log.sent_at = datetime.now()
                    if not ok and "429" in msg:  # 한도 초과 시 나머지는 중단
                        db.session.commit()
                        for m in db.session.scalars(select(MailLog).where(MailLog.batch_id == batch,
                                                                         MailLog.status == "대기")):
                            m.status, m.error = "실패", "발송 한도 초과로 중단 — 잠시 후 '미발송만 다시 보내기'"
                        db.session.commit()
                        return
                db.session.commit()
                if i < len(jobs) - 1:
                    time.sleep(app.config["MAIL_INTERVAL_SEC"])

    if app.config.get("MAIL_SYNC"):  # 테스트용: 바로 실행
        work()
    else:
        threading.Thread(target=work, daemon=True).start()
    return batch


def import_emails(rows):
    """[(사번, 이메일)] → Employee.email 갱신. (갱신 수, 오류 목록)"""
    n, errors = 0, []
    for no, mail in rows:
        no, mail = str(no or "").strip().upper(), str(mail or "").strip()
        if not no:
            continue
        e = db.session.get(Employee, no)
        if not e:
            errors.append(f"{escape(no)}: 없는 사번")
            continue
        if mail and ("@" not in mail or " " in mail):
            errors.append(f"{escape(no)}: 이메일 형식 오류")
            continue
        e.email = mail or None
        n += 1
    db.session.commit()
    return n, errors
