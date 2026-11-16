"""DB 처리: 테이블 생성, 쿠폰 발급, 상태 조회."""
import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout

SCHEMA = """
CREATE TABLE IF NOT EXISTS coupon (
    id        INT PRIMARY KEY,
    name      TEXT NOT NULL,
    total     INT  NOT NULL,
    remaining INT  NOT NULL CHECK (remaining >= 0)
);
CREATE TABLE IF NOT EXISTS coupon_issue (
    id        BIGSERIAL PRIMARY KEY,
    coupon_id INT  NOT NULL REFERENCES coupon (id),
    user_id   TEXT NOT NULL,
    site      TEXT NOT NULL,
    issued_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    coupon_no INT,                       -- 선착순 번호 1..total
    UNIQUE (coupon_id, user_id),         -- 한 사람당 한 장
    UNIQUE (coupon_id, coupon_no)
);
"""

# 발급 결과 코드 (API 응답과 지표에서 같이 사용)
ISSUED = "issued"
DUPLICATE = "duplicate"
SOLD_OUT = "sold_out"
STANDBY = "standby"   # DB가 읽기 전용 Replica (승격 전 대기 사이트)
ERROR = "error"


def init_schema(pool: ConnectionPool, coupon_id: int, name: str, total: int) -> None:
    """테이블을 만들고 쿠폰 한 종류를 등록한다. 이미 있으면 그대로 둔다."""
    with pool.connection() as conn:
        conn.execute(SCHEMA)
        conn.execute(
            "INSERT INTO coupon (id, name, total, remaining) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (id) DO NOTHING",
            (coupon_id, name, total, total),
        )


def issue(pool: ConnectionPool, coupon_id: int, user_id: str, site: str) -> tuple[str, int | None]:
    """쿠폰 한 장을 발급하고 (결과 코드, 쿠폰 번호)를 돌려준다.
    아래 세 단계가 한 트랜잭션이다. 끝까지 가면 커밋, 중간에 rollback하면 전부 취소된다."""
    try:
        with pool.connection() as conn:
            # 1. 발급 기록을 넣음. 같은 사람이 이미 받았으면 0행 -> 중복
            issued = conn.execute(
                "INSERT INTO coupon_issue (coupon_id, user_id, site) VALUES (%s, %s, %s) "
                "ON CONFLICT (coupon_id, user_id) DO NOTHING RETURNING id",
                (coupon_id, user_id, site),
            ).fetchone()
            if issued is None:
                return DUPLICATE, None

            # 2. 재고를 1 줄임. 남은 게 없으면 0행 -> 1번 기록을 취소하고 소진
            stock = conn.execute(
                "UPDATE coupon SET remaining = remaining - 1 "
                "WHERE id = %s AND remaining > 0 RETURNING total - remaining",
                (coupon_id,),
            ).fetchone()
            if stock is None:
                conn.rollback()
                return SOLD_OUT, None

            # 3. 선착순 번호를 기록 (총수량 - 남은 수량 = 몇 번째인지)
            coupon_no = stock[0]
            conn.execute("UPDATE coupon_issue SET coupon_no = %s WHERE id = %s", (coupon_no, issued[0]))
            return ISSUED, coupon_no
    except psycopg.errors.ReadOnlySqlTransaction:
        return STANDBY, None
    except (psycopg.Error, PoolTimeout):
        return ERROR, None


def status(pool: ConnectionPool, coupon_id: int) -> dict | None:
    """쿠폰 이름, 수량, DB 역할을 돌려준다. DB에 닿지 않거나 쿠폰이 없으면 None."""
    try:
        with pool.connection() as conn:
            is_replica = conn.execute("SELECT pg_is_in_recovery()").fetchone()[0]
            coupon = conn.execute(
                "SELECT name, total, remaining FROM coupon WHERE id = %s", (coupon_id,)
            ).fetchone()
    except (psycopg.Error, PoolTimeout):
        return None
    if coupon is None:
        return None
    return {"name": coupon[0], "total": coupon[1], "remaining": coupon[2],
            "db_role": "replica" if is_replica else "primary"}


def ping(pool: ConnectionPool) -> bool:
    """DB에 연결되는지 확인한다."""
    try:
        with pool.connection(timeout=2) as conn:
            conn.execute("SELECT 1")
    except (psycopg.Error, PoolTimeout):
        return False
    return True