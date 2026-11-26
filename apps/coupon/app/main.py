"""선착순 쿠폰 발급 서비스. 화면 한 장, 버튼 하나. 사용자는 쿠키에 담긴 익명 ID로 구분"""
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)
from psycopg_pool import ConnectionPool, PoolTimeout

from app import db

log = logging.getLogger("coupon")
INDEX_HTML = (Path(__file__).parent / "templates" / "index.html").read_text(encoding="utf-8")
COUPON_ID = 1                      # 쿠폰은 한 종류만
COOKIE = "coupon_uid"
COOKIE_MAX_AGE = 60 * 60 * 24 * 30  # 30일

# 발급 결과별 안내 문구와 HTTP 상태 코드
MESSAGES = {
    db.ISSUED: "쿠폰이 발급되었습니다.",
    db.DUPLICATE: "이미 발급받은 쿠폰입니다.",
    db.SOLD_OUT: "쿠폰이 모두 소진되었습니다.",
    db.STANDBY: "대기 사이트입니다. 지금은 발급할 수 없습니다.",
    db.ERROR: "잠시 후 다시 시도해 주세요.",
}
HTTP_STATUS = {db.ISSUED: 201, db.DUPLICATE: 200, db.SOLD_OUT: 200, db.STANDBY: 503, db.ERROR: 503}


def env_flag(name: str) -> bool:
    return os.environ.get(name, "false").lower() == "true"


class Settings:
    """환경 변수로 받는 설정."""

    def __init__(self):
        self.database_url = os.environ.get("DATABASE_URL", "postgresql://coupon:coupon@localhost:5432/coupon")
        self.site = os.environ.get("SITE_NAME", "local")          # aws / onprem
        self.coupon_name = os.environ.get("COUPON_NAME", "선착순 할인 쿠폰")
        self.coupon_total = int(os.environ.get("COUPON_TOTAL", "100"))
        self.db_pool_max = int(os.environ.get("DB_POOL_MAX", "10"))
        self.cookie_secure = env_flag("COOKIE_SECURE")            # HTTPS 뒤에서는 true
        self.allow_user_header = env_flag("ALLOW_USER_HEADER")    # 부하 테스트 전용: X-User-Id 헤더 허용


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or Settings()
    pool = ConnectionPool(s.database_url, min_size=1, max_size=s.db_pool_max, open=False,
                          kwargs={"connect_timeout": 3})

    # Prometheus 지표
    registry = CollectorRegistry()
    issue_total = Counter("coupon_issue_total", "Coupon issue attempts by result", ["result", "site"],
                          registry=registry)
    latency = Histogram("http_request_duration_seconds", "HTTP request latency", ["method", "path", "status"],
                        registry=registry, buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.3, 0.5, 1, 2.5))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # 시작할 때 DB 연결을 열고 테이블을 준비. Replica이거나 DB가 꺼져 있어도 앱은 뜨게.
        pool.open(wait=False)
        try:
            db.init_schema(pool, COUPON_ID, s.coupon_name, s.coupon_total)
        except (psycopg.Error, PoolTimeout):
            log.warning("테이블 준비를 건너뜀 (DB가 읽기 전용이거나 연결되지 않음)")
        yield
        pool.close()

    app = FastAPI(title="Elderberry Coupon", lifespan=lifespan)

    @app.middleware("http")
    async def measure(request: Request, call_next):
        """요청마다 처리 시간을 지표로 남감."""
        start = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = route.path if route else "unmatched"
        if path != "/metrics":
            latency.labels(request.method, path, str(response.status_code)).observe(time.perf_counter() - start)
        return response

    def set_uid_cookie(request: Request, response: Response, uid: str) -> None:
        """쿠키가 없던 사용자에게만 새 ID를 쿠키로 내려줌."""
        if request.cookies.get(COOKIE) != uid:
            response.set_cookie(COOKIE, uid, max_age=COOKIE_MAX_AGE, httponly=True,
                                samesite="lax", secure=s.cookie_secure)

    @app.get("/")
    def index(request: Request):
        uid = request.cookies.get(COOKIE) or uuid.uuid4().hex
        response = HTMLResponse(INDEX_HTML)
        set_uid_cookie(request, response, uid)
        return response

    @app.post("/api/coupons/issue")
    def issue(request: Request):
        # 사용자 ID: (부하 테스트면 헤더) -> 쿠키 -> 없으면 새로 만듦
        header_uid = request.headers.get("X-User-Id") if s.allow_user_header else None
        uid = header_uid or request.cookies.get(COOKIE) or uuid.uuid4().hex

        result, coupon_no = db.issue(pool, COUPON_ID, uid, s.site)
        issue_total.labels(result, s.site).inc()

        message = MESSAGES[result]
        if coupon_no:
            message += f" ({coupon_no}번)"
        response = JSONResponse({"result": result, "message": message, "coupon_no": coupon_no, "site": s.site},
                                status_code=HTTP_STATUS[result])
        if not header_uid:
            set_uid_cookie(request, response, uid)
        return response

    @app.get("/api/coupons/status")
    def status():

        # S2 리허설용 장애 (재촬영): 쿠버네티스 Pod에서만 500 (CI 테스트 컨테이너에서는 정상 동작)
        if os.environ.get("KUBERNETES_SERVICE_HOST"):
            return JSONResponse({"error": "rehearsal failure"}, status_code=500)
        # 여기까지 시나리오용 코드
        coupon = db.status(pool, COUPON_ID)
        if coupon is None:
            return JSONResponse({"site": s.site, "db_role": "unreachable"}, status_code=503)
        return {**coupon, "site": s.site}

    @app.get("/healthz")
    def healthz():
        # 프로세스만 확인하고 DB는 안보임. 과부하로 DB가 느려져도 장애로 오판하지 않기 위해서
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz():
        if db.ping(pool):
            return {"db": "ok"}
        return JSONResponse({"db": "unreachable"}, status_code=503)

    @app.get("/metrics")
    def metrics():
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_app()