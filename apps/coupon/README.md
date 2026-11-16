# 선착순 쿠폰 앱 (apps/coupon)

링크 접속 → 버튼 하나로 쿠폰 발급. 로그인 없이 **쿠키 자동 ID**로 사용자를 구분해 같은 사람의 재발급을 막는다.

## 실행 (로컬)
```bash
docker compose up --build      # http://localhost:8000
```

## 동작
| 상황 | 결과 | HTTP |
|---|---|---|
| 처음 클릭 | 쿠폰이 발급되었습니다. | 201 |
| 같은 사람이 다시 클릭 (DB 반영 0행) | 이미 발급받은 쿠폰입니다. | 200 |
| 수량 소진 | 쿠폰이 모두 소진되었습니다. | 200 |
| DB가 읽기 전용 Replica (DR 승격 전 온프렘) | 대기 사이트입니다. | 503 |

발급은 한 트랜잭션: `INSERT … ON CONFLICT DO NOTHING`(중복 차단) → `UPDATE … WHERE remaining > 0`(소진 시 롤백).
동시 요청에서도 초과 발급이 생기지 않는다(테스트로 검증).

## API
| 경로 | 설명 |
|---|---|
| `GET /` | 발급 화면 (쿠키 ID 발급) |
| `POST /api/coupons/issue` | 발급 |
| `GET /api/coupons/status` | 남은 수량, 응답 사이트, DB 역할(primary/replica) |
| `GET /healthz` | 프로세스 생존 (DB 미접속 — 과부하를 장애로 오판하지 않게) |
| `GET /readyz` | DB 연결 확인 |
| `GET /metrics` | Prometheus 지표 (`coupon_issue_total{result,site}`, `http_request_duration_seconds`) |

## 환경 변수
| 변수 | 기본값 | 설명 |
|---|---|---|
| `DATABASE_URL` | `postgresql://coupon:coupon@localhost:5432/coupon` | |
| `SITE_NAME` | `local` | `aws` / `onprem` (화면·지표에 표시) |
| `COUPON_TOTAL` | `100` | 총수량 |
| `COUPON_NAME` | `선착순 할인 쿠폰` | |
| `COOKIE_SECURE` | `false` | HTTPS(Cloudflare) 뒤에서는 `true` |
| `ALLOW_USER_HEADER` | `false` | 부하 테스트(k6) 전용: `X-User-Id` 헤더로 사용자 지정 |
| `DB_POOL_MAX` | `10` | DB 커넥션 풀 크기 |

## 테스트
```bash
pip install -r requirements.txt -r requirements-dev.txt
TEST_DATABASE_URL=postgresql://coupon:coupon@localhost:5432/coupon pytest -q
ruff check .
```
