from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask_login import current_user
from sqlalchemy import select

from ..extensions import db
from ..models import Upload
from ..services import clients as CL
from ..services.loader import DATA_TYPES, LoadError, load_file, load_sample_data
from ..services.pipeline import auto_review
from . import roles_required

bp = Blueprint("upload", __name__, url_prefix="/upload")


@bp.route("/", methods=["GET", "POST"])
@roles_required("ADMIN")
def index():
    if request.method == "POST":
        f = request.files.get("file")
        if not f or not f.filename:
            flash("업로드할 엑셀 파일을 선택해 주세요.", "error")
        elif not f.filename.lower().endswith((".xlsx", ".xls")):
            flash("엑셀 파일(.xlsx)만 올릴 수 있습니다.", "error")
        else:
            try:
                res = load_file(f.read(), f.filename, request.form.get("data_type") or None, current_user.login_id)
                flash(f"[{res['data_type']}] {res['message']}", "success")
                if res.get("periods"):
                    _auto(res["periods"], res["client"])
            except LoadError as e:
                db.session.rollback()
                flash(str(e), "error")
        rid = session.pop("auto_report", None)
        return redirect(url_for("reports.view", rid=rid) if rid else url_for("upload.index"))
    uploads = db.session.scalars(select(Upload).order_by(Upload.id.desc())).all()
    return render_template("upload.html", uploads=uploads, data_types=DATA_TYPES, cur=CL.current_client(current_user),
                           names={c.code: c.name for c in CL.my_clients(current_user)})


def _auto(labels, code):
    """업로드 직후 자동 검수 + 리포트 초안."""
    from ..services.summary import period_by_label
    msgs = auto_review(labels, code, current_user.name)
    for m in msgs:
        flash(m[1], m[0])
    if any(len(m) > 2 for m in msgs):
        session["auto_report"] = [m[2] for m in msgs if len(m) > 2][-1]


@bp.route("/sample", methods=["POST"])
@roles_required("ADMIN")
def sample():
    for m in load_sample_data(current_user.login_id):
        flash(m, "success" if m.startswith("[완료]") else "info")
    from ..services import summary as S
    ps = [p.label for p in S.periods()][1:]
    if ps:
        _auto(ps, CL.DEFAULT_CODE)
    return redirect(url_for("upload.index"))
