"""Vercel 실행 진입점 — 시연용 DB를 /tmp에 복사해 사용 (서버가 새로 켜지면 처음 상태로 돌아감)."""
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DB = Path("/tmp/payroll_web.db")
if not DB.exists():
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
