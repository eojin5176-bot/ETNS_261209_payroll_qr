"""Vercel 실행 진입점 — 시연용 DB를 /tmp에 복사해 사용 (서버가 새로 켜지면 처음 상태로 돌아감)."""
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DB = Path("/tmp/payroll_web.db")
FRESH = not DB.exists()
if FRESH:
    shutil.copy(ROOT / "web" / "payroll_web.db", DB)

os.environ.setdefault("REQUIRE_PASSWORD", "false")  # 시연용: 계정 버튼만 누르면 로그인
os.environ.setdefault("MAIL_API_KEY", "")
host = os.getenv("VERCEL_PROJECT_PRODUCTION_URL")
if host:
    os.environ.setdefault("QR_BASE_URL", f"https://{host}")

from app import create_app  # noqa: E402

app = create_app({"DB_PATH": DB, "OUTPUT_DIR": Path("/tmp/output"), "BACKUP_DIR": Path("/tmp/backup"),
                  "SAMPLE_DATA_DIR": ROOT / "web" / "sample", "WEB_DEMO": True,
                  "TODAY": __import__("datetime").date.fromisoformat(os.getenv("DEMO_TODAY", "2025-12-18"))})


if FRESH:  # 생년월일 확인값을 이 서버의 SECRET_KEY로 다시 계산 (QR 본인확인이 시연 사이트에서도 되도록)
    with app.app_context():
        from app.extensions import db
        from app.models import Employee
        from app.services.loader import birth6_hash, to_birth6
        for e in db.session.query(Employee).filter(Employee.birth_date.isnot(None)):
            e.birth6_hash = birth6_hash(to_birth6(e.birth_date))
        db.session.commit()

_flask_app = app


def app(environ, start_response):
    """Vercel은 모든 주소를 /api/index로 넘기므로, vercel.json이 붙여 준 __path로 원래 주소를 되살린다."""
    from urllib.parse import parse_qsl, urlencode
    qs = parse_qsl(environ.get("QUERY_STRING", ""), keep_blank_values=True)
    path = next((v for k, v in qs if k == "__path"), None)
    if path is not None:
        environ["PATH_INFO"] = "/" + path.lstrip("/")
        environ["QUERY_STRING"] = urlencode([(k, v) for k, v in qs if k != "__path"])
    return _flask_app(environ, start_response)
