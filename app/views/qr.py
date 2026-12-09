"""F3-1 QR 발행·관리 (관리자용)."""
import base64
import io
import uuid
import zipfile
from datetime import datetime, timedelta

import qrcode
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from sqlalchemy import select

from ..extensions import db
from ..models import Employee, MailLog, PayPeriod, PayrollSnapshot, QrToken
from ..services import clients as CL
from ..services import mailer as M
from ..services import summary as S
from . import roles_required

bp = Blueprint("qr", __name__, url_prefix="/qr")


def qr_url(token):
    return f"{current_app.config['QR_BASE_URL']}/p/{token}"


def qr_png(token, box=6, caption=True):
    """QR 이미지. caption=True면 아래에 고객사 이름과 급여 월을 넣는다."""
    img = qrcode.make(qr_url(token), box_size=box, border=2).get_image().convert("RGB")
    if caption:
        img = _with_caption(img, token)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _font(size, bold=False):
    from PIL import ImageFont
    for f in (("malgunbd.ttf" if bold else "malgun.ttf"), "malgun.ttf", "NanumGothic.ttf"):
        try:
            return ImageFont.truetype(f"C:/Windows/Fonts/{f}", size)
        except OSError:
            continue
    return None  # 한글 글꼴 없음 (웹 서버 등) → 글씨 없이 QR만


def _with_caption(qr_img, token):
    from PIL import Image, ImageDraw
    cfg = current_app.config
    t = db.session.get(QrToken, token)
    p = db.session.get(PayPeriod, t.period_id) if t else None
    line1 = CL.client_name_of(t.emp_no) if t else cfg["CLIENT_NAME"]
    line2 = f"{p.label_kr} 급여 안내 · {cfg['COMPANY_NAME']}" if p else f"급여 안내 · {cfg['COMPANY_NAME']}"
    w = max(qr_img.width, 220)
    s1 = max(15, w // 12)
    s2 = max(11, w // 19)
    f1, f2 = _font(s1, bold=True), _font(s2)
    if not f1 or not f2:
        return qr_img
    h = qr_img.height + s1 + s2 + 22
    canvas = Image.new("RGB", (w, h), "white")
    canvas.paste(qr_img, ((w - qr_img.width) // 2, 0))
    d = ImageDraw.Draw(canvas)
    y = qr_img.height + 2
    for text, font, color in ((line1, f1, (42, 29, 20)), (line2, f2, (229, 103, 27))):
        tw = d.textlength(text, font=font)
        d.text(((w - tw) / 2, y), text, font=font, fill=color)
        y += font.size + 6
    return canvas


def _rep(period):
    """선택한 고객사의 확정 리포트."""
    cur = CL.current_client(current_user)
    return S.report_ready(period.id, cur.code if cur else None)


def lan_ip():
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("10.255.255.255", 1))
            return sk.getsockname()[0]
    except OSError:
        return None


def readiness(cfg, n_email, n_total):
    """실제로 직원에게 보내기 전에 갖춰야 할 4가지."""
    base = current_app.config["QR_BASE_URL"]
    local = any(h in base for h in ("127.0.0.1", "localhost"))
    ip = lan_ip()
    return [
        dict(ok=cfg["has_key"], name="메일 API 키", now="등록됨" if cfg["has_key"] else "아직 예시 값",
             how="Mail Gate(사내 메일 포털)에서 키를 확인해 .env의 MAIL_API_KEY에 넣기. 직원에게 보내려면 사내 발송(INTERNAL) 권한 키 필요"),
        dict(ok=bool(cfg["notify"]), name="담당자 본인 메일", now=cfg["notify"] or "아직 예시 값",
             how=".env의 NOTIFY_EMAIL에 본인 회사 메일 넣기 (테스트 발송이 여기로 감)"),
        dict(ok=n_total > 0 and n_email >= n_total, name="직원 이메일 명단", now=f"{n_email} / {n_total}명 등록",
             how="아래 '직원 이메일 명단 올리기'에서 양식(CSV)을 받아 사번·이메일을 채워 올리기"),
        dict(ok=not local, name="QR 주소 (휴대폰 접속)", now=base,
             how=(f".env의 QR_BASE_URL을 http://{ip}:5000 으로 바꾸고 'python run.py --host 0.0.0.0'으로 실행"
                  if ip else ".env의 QR_BASE_URL을 이 PC의 사내 IP 주소로 바꾸고 --host 0.0.0.0 으로 실행")),
    ]


def valid_tokens(period_id):
    return db.session.scalars(select(QrToken).where(QrToken.period_id == period_id, QrToken.revoked.is_(False),
                                                    QrToken.expires_at > datetime.now())).all()


@bp.route("/")
@roles_required("ADMIN")
def index():
    if request.args.get("client"):
        CL.select_client(current_user, request.args["client"])
        return redirect(url_for("qr.index", period=request.args.get("period")))
    cur = CL.current_client(current_user)
    scope = CL.emp_nos(cur.code) if cur else set()
    periods = S.periods()
    cards = client_cards(current_user, periods)
    rows = []
    for p in periods:
        payees = set(db.session.scalars(select(PayrollSnapshot.emp_no).where(PayrollSnapshot.period_id == p.id))) & scope
        if not payees:
            continue
        toks = [t for t in db.session.scalars(select(QrToken).where(QrToken.period_id == p.id)) if t.emp_no in scope]
        sent = db.session.scalar(select(db.func.count(db.distinct(MailLog.emp_no))).where(
            MailLog.period_id == p.id, MailLog.status == "성공", MailLog.emp_no.in_(scope)))
        rows.append(dict(period=p, report=S.report_ready(p.id, cur.code if cur else None), total=len(toks), payees=len(payees), sent=sent,
                         active=sum(1 for t in toks if not t.revoked and t.expires_at > datetime.now())))
    label = request.args.get("period")
    sel = S.period_by_label(label) if label else None
    tokens = []
    if sel:
        emps = {e.emp_no: e for e in db.session.scalars(select(Employee))}
        tokens = [(t, emps.get(t.emp_no)) for t in db.session.scalars(
            select(QrToken).where(QrToken.period_id == sel.id).order_by(QrToken.emp_no)) if t.emp_no in scope]
    return render_template("qr_admin.html", rows=rows, sel=sel, tokens=tokens, now=datetime.now(),
                           base_url=current_app.config["QR_BASE_URL"], cards=cards, cur=cur)


def client_cards(user, periods):
    """상단 '담당 기업' 카드: 고객사별 직원 수·최근 확정 월·메일 발송 현황."""
    out = []
    for c in CL.my_clients(user):
        scope = CL.emp_nos(c.code)
        last = None
        for p in reversed(periods):
            if CL.is_confirmed(p.id, c.code) and db.session.scalar(select(db.func.count(PayrollSnapshot.id)).where(
                    PayrollSnapshot.period_id == p.id, PayrollSnapshot.emp_no.in_(scope))):
                last = p
                break
        sent = db.session.scalar(select(db.func.count(db.distinct(MailLog.emp_no))).where(
            MailLog.period_id == last.id, MailLog.status == "성공", MailLog.emp_no.in_(scope))) if last else 0
        payees = db.session.scalar(select(db.func.count(PayrollSnapshot.id)).where(
            PayrollSnapshot.period_id == last.id, PayrollSnapshot.emp_no.in_(scope))) if last else 0
        out.append(dict(client=c, emps=len(scope), last=last, sent=sent, payees=payees))
    return out


@bp.route("/issue", methods=["POST"])
@roles_required("ADMIN")
def issue():
    period = S.period_by_label(request.form.get("period")) or abort(404)
    if not _rep(period):
        flash("검수 리포트가 승인·확정된 달만 QR을 발행할 수 있습니다.", "error")
        return redirect(url_for("qr.index"))
    have = {t.emp_no for t in valid_tokens(period.id)}
    cur = CL.current_client(current_user)
    scope = CL.emp_nos(cur.code) if cur else set()
    emps = sorted({s.emp_no for s in db.session.scalars(select(PayrollSnapshot)
                                                         .where(PayrollSnapshot.period_id == period.id))} & scope)
    expires = datetime.now() + timedelta(days=current_app.config["QR_VALID_DAYS"])
    n = 0
    for e in emps:
        if e in have:
            continue
        db.session.add(QrToken(token=uuid.uuid4().hex, emp_no=e, period_id=period.id, expires_at=expires))
        n += 1
    db.session.commit()
    flash(f"{period.label_kr} QR {n}건을 새로 발행했습니다 (기존 유효 QR {len(have)}건 유지, 유효기간 "
          f"{expires:%Y-%m-%d}까지).", "success")
    return redirect(url_for("qr.index", period=period.label))


@bp.route("/<token>/revoke", methods=["POST"])
@roles_required("ADMIN")
def revoke(token):
    t = db.session.get(QrToken, token) or abort(404)
    t.revoked = True
    db.session.commit()
    flash(f"{t.emp_no}의 QR을 폐기했습니다. 필요하면 '발행'을 다시 눌러 새 QR을 만드세요.", "success")
    return redirect(request.referrer or url_for("qr.index"))


@bp.route("/img/<token>.png")
@roles_required("ADMIN")
def img(token):
    db.session.get(QrToken, token) or abort(404)
    return send_file(io.BytesIO(qr_png(token)), mimetype="image/png")


@bp.route("/<label>/payslips")
@roles_required("ADMIN")
def payslips(label):
    """QR이 들어간 인쇄용 급여명세서 (브라우저 인쇄 → PDF 저장 가능)."""
    period = S.period_by_label(label) or abort(404)
    prev = db.session.get(type(period), _rep(period).prev_period_id) if _rep(period) else None
    only = request.args.get("emp")
    cur = CL.current_client(current_user)
    scope = CL.emp_nos(cur.code) if cur else set()
    toks = [t for t in valid_tokens(period.id) if t.emp_no in scope and (not only or t.emp_no == only)]
    toks.sort(key=lambda t: t.emp_no)
    emps = {e.emp_no: e for e in db.session.scalars(select(Employee))}
    slips = []
    for t in toks[:400]:
        d = S.employee_period_detail(t.emp_no, period, prev)
        if not d:
            continue
        slips.append(dict(emp=emps.get(t.emp_no), detail=d, url=qr_url(t.token),
                          qr=base64.b64encode(qr_png(t.token, box=4)).decode()))
    return render_template("payslips.html", period=period, slips=slips, logo_b64=M.logo_b64(), logo_wide=M.logo_is_custom())


@bp.route("/<label>/download.zip")
@roles_required("ADMIN")
def download_zip(label):
    period = S.period_by_label(label) or abort(404)
    emps = {e.emp_no: e for e in db.session.scalars(select(Employee))}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        lines = ["사번,성명,URL,유효기간"]
        cur = CL.current_client(current_user)
        scope = CL.emp_nos(cur.code) if cur else set()
        for t in valid_tokens(period.id):
            if t.emp_no not in scope:
                continue
            name = emps[t.emp_no].name if t.emp_no in emps else ""
            z.writestr(f"{t.emp_no}_{name}.png", qr_png(t.token))
            lines.append(f"{t.emp_no},{name},{qr_url(t.token)},{t.expires_at:%Y-%m-%d}")
        z.writestr("QR목록.csv", "﻿" + "\n".join(lines))
    buf.seek(0)
    return send_file(buf, as_attachment=True, mimetype="application/zip",
                     download_name=f"{datetime.now():%Y-%m-%d}_급여안내QR_{period.year}{period.month:02d}.zip")


# ───────────── 급여명세서 + QR 메일 일괄 송부 ─────────────
from flask import jsonify  # noqa: E402



def _ensure_tokens(period):
    """메일을 보내기 전, QR이 없는 직원에게 자동 발행."""
    have = {t.emp_no for t in valid_tokens(period.id)}
    expires = datetime.now() + timedelta(days=current_app.config["QR_VALID_DAYS"])
    n = 0
    cur = CL.current_client(current_user)
    scope = CL.emp_nos(cur.code) if cur else set()
    for e in sorted({s.emp_no for s in db.session.scalars(select(PayrollSnapshot)
                                                           .where(PayrollSnapshot.period_id == period.id))} & scope):
        if e not in have:
            db.session.add(QrToken(token=uuid.uuid4().hex, emp_no=e, period_id=period.id, expires_at=expires))
            n += 1
    db.session.commit()
    return n


@bp.route("/<label>/mail")
@roles_required("ADMIN")
def mail(label):
    period = S.period_by_label(label) or abort(404)
    if request.args.get("client"):
        CL.select_client(current_user, request.args["client"])
        return redirect(url_for("qr.mail", label=label))
    cur = CL.current_client(current_user)
    scope = CL.emp_nos(cur.code) if cur else set()
    rep = _rep(period)
    cfg = M.mail_settings()
    logs = db.session.scalars(select(MailLog).where(MailLog.period_id == period.id, MailLog.emp_no.in_(scope))
                              .order_by(MailLog.id.desc())).all()
    latest = {}
    for m in logs:
        latest.setdefault((m.mode, m.emp_no), m)
    mode_logs = [m for (mode, _), m in latest.items() if mode == cfg["mode"]]
    counts = {k: sum(1 for m in mode_logs if m.status == k) for k in ("성공", "실패", "건너뜀", "대기")}
    targets = M.plan_targets(period, scope=scope) if rep else []
    emps = {e.emp_no: e for e in db.session.scalars(select(Employee))}
    n_total = len({s.emp_no for s in db.session.scalars(select(PayrollSnapshot)
                                                         .where(PayrollSnapshot.period_id == period.id))} & scope)
    n_email = sum(1 for e in emps.values() if e.email and e.emp_no in scope)
    sample = targets[0]["emp"].emp_no if targets else (mode_logs[0].emp_no if mode_logs else None)
    ready = readiness(cfg, n_email, n_total)
    return render_template("qr_mail.html", period=period, rep=rep, cfg=cfg, targets=targets, counts=counts, ready=ready,
                           logs=sorted(mode_logs, key=lambda m: (m.status != "실패", m.status != "대기", m.emp_no)),
                           emps=emps, n_total=n_total, n_email=n_email, sample=sample,
                           pending=counts["대기"] > 0, cur=cur, cards=client_cards(current_user, S.periods()))


@bp.route("/<label>/mail/preview/<emp_no>")
@roles_required("ADMIN")
def mail_preview(label, emp_no):
    period = S.period_by_label(label) or abort(404)
    rep = _rep(period) or abort(404)
    emp = db.session.get(Employee, emp_no) or abort(404)
    tok = next((t for t in valid_tokens(period.id) if t.emp_no == emp_no), None)
    token = tok.token if tok else "preview"
    prev = db.session.get(type(period), rep.prev_period_id) if rep.prev_period_id else None
    built = M.build_mail(emp, period, prev, token, qr_url(token), qr_png(token, box=5))
    if not built:
        abort(404)
    return built[1]


@bp.route("/<label>/mail/send", methods=["POST"])
@roles_required("ADMIN")
def mail_send(label):
    period = S.period_by_label(label) or abort(404)
    if not _rep(period):
        flash("검수 리포트가 확정된 달만 급여명세서를 송부할 수 있습니다.", "error")
        return redirect(url_for("qr.mail", label=label))
    if request.form.get("confirm") != "yes":
        flash("발송 확인에 체크한 뒤 다시 눌러 주세요.", "error")
        return redirect(url_for("qr.mail", label=label))
    cfg = M.mail_settings()
    if not cfg["has_key"] or (cfg["mode"] == "테스트" and not cfg["notify"]):
        flash("메일 설정이 없습니다. .env에 MAIL_API_KEY와 NOTIFY_EMAIL을 넣어 주세요.", "error")
        return redirect(url_for("qr.mail", label=label))
    issued = _ensure_tokens(period)
    only = request.form.get("emp")
    cur = CL.current_client(current_user)
    targets = M.plan_targets(period, only_unsent=request.form.get("scope") != "all",
                             emp_nos={only} if only else None, scope=CL.emp_nos(cur.code) if cur else set())
    if not targets:
        flash("보낼 대상이 없습니다 (이미 모두 발송 완료).", "info")
        return redirect(url_for("qr.mail", label=label))
    M.start_batch(period, targets, current_user.name, qr_url, lambda t: qr_png(t, box=5))
    n_send = sum(1 for t in targets if not t["skip"])
    flash(f"[{cur.name if cur else ''}] {period.label_kr} 급여명세서 메일 {n_send}건 발송을 시작했습니다"
          f"{f' (QR {issued}건 자동 발행)' if issued else ''}. 아래 목록에서 진행 상황을 확인하세요.", "success")
    return redirect(url_for("qr.mail", label=label))


@bp.route("/<label>/mail/status")
@roles_required("ADMIN")
def mail_status(label):
    period = S.period_by_label(label) or abort(404)
    n = db.session.scalar(select(db.func.count(MailLog.id)).where(MailLog.period_id == period.id,
                                                                  MailLog.status == "대기"))
    return jsonify(pending=n)


@bp.route("/emails", methods=["POST"])
@roles_required("ADMIN")
def emails_upload():
    """임직원 이메일 명단 업로드: 엑셀/CSV (사원번호, 이메일 컬럼)."""
    import pandas as pd
    f = request.files.get("file")
    back = request.form.get("back") or url_for("qr.index")
    if not f or not f.filename:
        flash("파일을 선택해 주세요.", "error")
        return redirect(back)
    try:
        df = pd.read_csv(f, dtype=str) if f.filename.lower().endswith(".csv") else pd.read_excel(f, dtype=str)
    except Exception:
        flash("파일을 읽을 수 없습니다. 엑셀(.xlsx) 또는 CSV 파일인지 확인해 주세요.", "error")
        return redirect(back)
    cols = {str(c).strip(): c for c in df.columns}
    kno = next((cols[k] for k in ("사원번호", "사번", "emp_no") if k in cols), None)
    kml = next((cols[k] for k in ("이메일", "email", "메일", "E-mail") if k in cols), None)
    if kno is None or kml is None:
        flash("'사원번호'와 '이메일' 컬럼이 필요합니다.", "error")
        return redirect(back)
    n, errors = M.import_emails(df[[kno, kml]].fillna("").itertuples(index=False, name=None))
    flash(f"이메일 {n}명 등록" + (f" · 오류 {len(errors)}건: {', '.join(errors[:5])}" if errors else ""),
          "success" if not errors else "error")
    return redirect(back)


@bp.route("/emails/template.csv")
@roles_required("ADMIN")
def emails_template():
    cur = CL.current_client(current_user)
    lines = ["사원번호,성명,이메일"] + [f"{e.emp_no},{e.name},{e.email or ''}" for e in
                                     db.session.scalars(select(Employee).where(Employee.client_code == (cur.code if cur else ""))
                                                        .order_by(Employee.emp_no))]
    return send_file(io.BytesIO(("﻿" + "\n".join(lines)).encode("utf-8")), as_attachment=True,
                     mimetype="text/csv", download_name="임직원_이메일_명단.csv")
