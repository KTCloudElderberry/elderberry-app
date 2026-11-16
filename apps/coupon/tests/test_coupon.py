"""Integration tests against a real PostgreSQL (TEST_DATABASE_URL)."""
import os
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.main import Settings, create_app

DB_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DB_URL, reason="TEST_DATABASE_URL not set")


def reset_db():
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS coupon_issue, coupon")


def make_client(total=3, url=None, allow_header=False, site="aws"):
    s = Settings()
    s.database_url = url or DB_URL
    s.coupon_total = total
    s.site = site
    s.allow_user_header = allow_header
    return TestClient(create_app(s))


@pytest.fixture(autouse=True)
def clean():
    reset_db()
    yield
    reset_db()


def test_page_sets_anonymous_cookie():
    with make_client() as c:
        r = c.get("/")
        assert r.status_code == 200
        assert "coupon_uid" in r.cookies


def test_second_click_is_duplicate():
    with make_client() as c:
        c.get("/")
        first = c.post("/api/coupons/issue").json()
        second = c.post("/api/coupons/issue").json()
        assert first["result"] == "issued"
        assert first["coupon_no"] == 1
        assert "(1번)" in first["message"]
        assert second["result"] == "duplicate"
        assert second["coupon_no"] is None
        assert c.get("/api/coupons/status").json()["remaining"] == 2


def test_sold_out_after_total():
    with make_client(total=3) as c:
        results = []
        for _ in range(5):
            c.cookies.clear()                        
            c.get("/")
            results.append(c.post("/api/coupons/issue").json()["result"])
        assert results.count("issued") == 3
        assert results.count("sold_out") == 2
        assert c.get("/api/coupons/status").json()["remaining"] == 0


def test_no_over_issue_under_concurrency():
    total, users = 50, 300
    with make_client(total=total, allow_header=True) as c:
        def hit(i):
            return c.post("/api/coupons/issue", headers={"X-User-Id": f"u{i}"}).json()["result"]

        with ThreadPoolExecutor(max_workers=30) as ex:
            results = list(ex.map(hit, range(users)))
        assert results.count("issued") == total
        assert results.count("sold_out") == users - total
        with psycopg.connect(DB_URL) as conn:
            issued = conn.execute("SELECT count(*) FROM coupon_issue").fetchone()[0]
            remaining = conn.execute("SELECT remaining FROM coupon").fetchone()[0]
        assert (issued, remaining) == (total, 0)
        with psycopg.connect(DB_URL) as conn:
            nos = [r[0] for r in conn.execute("SELECT coupon_no FROM coupon_issue ORDER BY coupon_no")]
        assert nos == list(range(1, total + 1))


def test_read_only_db_answers_standby():
    with make_client():          
        pass
    ro_url = DB_URL + ("&" if "?" in DB_URL else "?") + "options=-c%20default_transaction_read_only%3Don"
    with make_client(url=ro_url, site="onprem") as c:
        c.get("/")
        r = c.post("/api/coupons/issue")
        assert r.status_code == 503
        assert r.json()["result"] == "standby"


def test_health_metrics():
    with make_client() as c:
        assert c.get("/healthz").json() == {"status": "ok"}
        assert c.get("/readyz").status_code == 200
        c.get("/")
        c.post("/api/coupons/issue")
        body = c.get("/metrics").text
        assert 'coupon_issue_total{result="issued",site="aws"} 1.0' in body
        assert "http_request_duration_seconds" in body

