from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import login_required, login_user, logout_user
from sqlalchemy import select

from ..extensions import db
from ..models import User

bp = Blueprint("auth", __name__)


@bp.route("/login", methods=["GET", "POST"])
def login():
    need_pw = current_app.config["REQUIRE_PASSWORD"]
    if request.method == "POST":
        user = db.session.scalar(select(User).where(User.login_id == request.form.get("login_id", "").strip()))
        ok = user and user.active and (not need_pw or user.check_password(request.form.get("password", "")))
        if ok:
            session.permanent = True
            login_user(user)
            nxt = request.args.get("next")
            return redirect(nxt if nxt and nxt.startswith("/") and not nxt.startswith("//") else url_for("main.index"))
        flash("아이디 또는 비밀번호가 올바르지 않습니다." if need_pw else "계정을 찾을 수 없습니다.", "error")
    users = db.session.scalars(select(User).where(User.active.is_(True)).order_by(User.id)).all()
    return render_template("login.html", need_pw=need_pw, users=users)


@bp.route("/logout")
@login_required
def logout():
    logout_user()
    flash("로그아웃되었습니다.", "info")
    return redirect(url_for("auth.login"))
