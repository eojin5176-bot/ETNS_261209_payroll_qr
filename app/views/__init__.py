from functools import wraps

from flask import abort, request
from flask_login import current_user

from ..extensions import db
from ..models import AccessLog


def roles_required(*roles):
    """지정한 역할만 접근 허용 (ADMIN은 항상 허용)."""
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if not current_user.is_authenticated:
                from ..extensions import login_manager
                return login_manager.unauthorized()
            if current_user.role != "ADMIN" and current_user.role not in roles:
                abort(403)
            return fn(*a, **kw)
        return wrapper
    return deco


def log_access(emp_no, action, success=True, actor=None):
    actor = actor or (f"user:{current_user.login_id}" if current_user.is_authenticated else "anonymous")
    db.session.add(AccessLog(actor=actor, emp_no=emp_no, action=action, ip=request.remote_addr, success=success))
    db.session.commit()


def register_blueprints(app):
    from . import analysis, api, auth, employee, inquiry, main, ops, policy, qr, reports, settings, upload
    for mod in (auth, main, upload, analysis, reports, qr, employee, inquiry, settings, api, policy, ops):
        app.register_blueprint(mod.bp)
