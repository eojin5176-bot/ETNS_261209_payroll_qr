"""서버 실행: python run.py  (시연용 DB: python run.py --demo)

같은 사내망의 휴대폰에서 QR로 접속하려면 --host 0.0.0.0 으로 실행하고,
.env의 QR_BASE_URL을 이 PC의 사내 IP 주소(예: http://172.28.x.x:5000)로 바꿔 주세요.
"""
import argparse
from pathlib import Path

from app import create_app

parser = argparse.ArgumentParser()
parser.add_argument("--demo", action="store_true", help="시연용 DB(instance/payroll_demo.db) 사용")
parser.add_argument("--host", default="127.0.0.1")
parser.add_argument("--port", type=int, default=5000)
args = parser.parse_args()

over = {"DB_PATH": Path(__file__).resolve().parent / "instance" / "payroll_demo.db"} if args.demo else None
if args.demo:  # 시연 데이터(2025년)에 맞춘 업무 기준일
    import datetime
    import os
    over["TODAY"] = datetime.date.fromisoformat(os.getenv("DEMO_TODAY", "2025-12-18"))
app = create_app(over)

if __name__ == "__main__":
    print(f"급여 변동 분석 시스템 실행 중 → http://{args.host}:{args.port}  ({'시연용 DB' if args.demo else '운영 DB'})")
    app.run(host=args.host, port=args.port, debug=False)
