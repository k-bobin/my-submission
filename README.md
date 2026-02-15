# GLOW CLI

채널별 원천 주문/재고 데이터를 표준 스키마로 정규화하고, 매출/재고/소진 알림/수요예측/재발주 추천을 조회하는 CLI 도구입니다.

## 설치

```bash
pip install -r requirements.txt
```

## 실행 방법

### 1) 도움말

```bash
python3 glow.py --help
```

전체 명령어와 옵션을 확인합니다.

### 2) `sales` - 매출 조회

```bash
python3 glow.py sales --channel amazon
python3 glow.py sales --channel all --month 2026-01
python3 glow.py sales --product "Vitamin C Serum"
```

- 기능: 채널/월/제품 필터로 매출 집계 조회
- 출력: `channel`, `product_id`, `product_name`, `category`, `net_qty`, `net_line_revenue_usd`
- 집계 규칙:
  - `net_qty`: `qty * revenue_sign` 합계(반품/취소 반영)
  - `net_line_revenue_usd`: `line_revenue_usd` 합계
- 정렬: `channel` → `product_id`
- 마지막 행에 `TOTAL` 합계 행 출력

### 3) `inventory` - 재고 조회

```bash
python3 glow.py inventory --warehouse US-LA
python3 glow.py inventory --product "Lip Tint Rose"
```

- 기능: 창고/제품 기준 재고 조회
- 출력: 스냅샷 재고 + `stock_status`
  - `OK`, `LOW`, `OVERSOLD`

### 4) `alert` - 재고 소진 알림

```bash
python3 glow.py alert --days 14
```

- 기능: `N일 내 소진 예상` 품목 조회
- 핵심 옵션:
  - `--days`: 소진 임계일(기본 `14`)
- 수요 계산: 최근 90일 판매(`revenue_sign=1`, `is_valid_line=true`) 기준 일평균 수요 (simple 고정)

### 5) `forecast` - 수요 예측

```bash
python3 glow.py forecast
python3 glow.py forecast --days 14 --warehouse SG
python3 glow.py forecast --product "Vitamin C Serum"
```

- 기능: 창고+제품 단위로 향후 `N일` 수요 예측 (simple 고정)
- 기본값: `--days 30`
- 출력: `simple_daily_avg`, `simple_forecast_qty` 포함

### 6) `restock` - 재발주 추천

```bash
python3 glow.py restock
python3 glow.py restock --warehouse US-LA --safety-days 14
python3 glow.py restock --product "Serum"
```

- 기능: 리드타임 내 부족 예상 품목의 발주 수량 추천
- 기본값: `--safety-days 7`
- 계산: `target_stock - current_stock` 기반(양수만 추천)

### 7) 결과 파일 저장 옵션 (`sales`, `inventory`, `alert`, `forecast`, `restock` 공통)

```bash
python3 glow.py sales --channel amazon --save-result
python3 glow.py sales --channel amazon --save-result --result-format json
```

- 기본: 콘솔 출력만 수행
- `--save-result`: 명령 결과를 `result/` 디렉터리에 저장
- `--result-format csv|json`: 저장 포맷 선택 (기본 `csv`)
- 파일명 패턴:
  - `sales_channel-..._month-..._product-..._<timestamp>.(csv|json)`
  - `inventory_warehouse-..._product-..._<timestamp>.(csv|json)`
  - `alert_days-..._<timestamp>.(csv|json)`
  - `forecast_warehouse-..._product-..._days-..._<timestamp>.(csv|json)`
  - `restock_warehouse-..._product-..._safety-..._<timestamp>.(csv|json)`

## 데이터 처리 방법

### 발견한 품질 이슈

- 동일 `order_key`에 날짜가 여러 개 섞인 레코드 존재. order_key는 한주문에 발생하는 경우이며 필연적으로 order_date도 동일해야 한다. 하지만 동일하지 않은 경우가 있어 이를 제외 
- 채널별 상태값/통화/국가 코드 포맷 불일치
- TikTok/Shopee 국가 누락 데이터 존재
- 수량 0, 단가 음수 데이터 존재
- `inventory_snapshot.csv`의 원천 가용재고(quantity_available)은 원래 quantity_on_hand - quantity_reserved 값과 일치해야하는데 그렇지 않은 경우가 발생. 

### 처리 방법

- `products.csv`를 기준으로 채널 SKU를 `product_id`에 매핑
- 주문 데이터(4개 채널)를 공통 스키마 `fact_order_line`으로 정규화
- 채널별 상태값을 `revenue_sign`(+1/-1)으로 변환. 완료 상품은 양수 처리하고 반품/환불 된 상품의 경우 -1 처리를 함
- Shopee 통화를 고정 환율(PHP/SGD/MYR)로 USD 환산
- Shopify 할인은 `discount_amount`를 이용해 실제 매출 계산
- `quantity_available_cal = quantity_on_hand - quantity_reserved` 재계산
- 유효성/품질 이슈는 `is_valid_line`, `invalid_reason`, `quality_flags`에 기록
  동일 `order_key`에 날짜가 여러 개 섞인 레코드 존재. order_key는 한주문에 발생하는 경우이며 필연적으로 order_date도 동일해야 한다. 하지만 동일하지 않은 경우가 있어 이를 제외. 
  수량이 0이거나 0이하인 경우에는 유효하지 않은 데이터로 취급
  단가 데이터는 음수를 절댓값 처리하여 사용 


## 설계 결정

### 왜 이렇게 구현했는가

- **표준화 우선 구조**: 원천 포맷 차이를 흡수해 모든 명령이 같은 기준 데이터(`fact_order_line`, `fact_inventory_snapshot`)를 사용하도록 설계
- **설명 가능한 계산식**: `alert`, `forecast`, `restock`은 단순하고 추적 가능한 계산식 사용(운영/검증 용이)
- **기본은 콘솔, 필요 시 파일 저장**: 일상 운영은 빠르게 확인하고, 보고/공유 시 `--save-result`로 CSV/JSON 산출
- **옵션 중심 유연성**: `alert --days`, `forecast --days`, `restock --safety-days`로 실무 상황별 조정 가능
- **안전한 발주 추천**: `restock`는 리드타임 기반 부족 판단 + safety buffer로 품절 리스크 완화

## 테스트 실행

```bash
# 상세 출력
python3 -m unittest discover -s tests -p 'test_*.py' -v

# 요약 출력
python3 -m unittest discover -s tests
```

- 테스트 파일 위치: `tests/test_cli.py`
- 검증 범위:
  - 데이터 로더 경로/정규화 기본 검증
  - `sales`, `inventory`, `alert`, `forecast`, `restock` 주요 동작 검증
  - 인자 검증(`--days`, `--safety-days` 등)
  - `--save-result` CSV/JSON 결과 파일 생성 검증

## 프로젝트 구조

```text
my-submission/
├── glow.py
├── README.md
├── requirements.txt
├── data/
│   ├── amazon/amazon_orders.csv
│   ├── shopee/shopee_orders.csv
│   ├── shopify/shopify_orders.csv
│   ├── tiktok/tiktok_orders.csv
│   ├── products.csv
│   └── inventory_snapshot.csv
├── out/                      # 표준화 데이터 생성
├── result/                   # --save-result 사용 시 생성
├── src/
│   ├── __init__.py
│   ├── cli.py
│   └── data_loader.py
└── tests/
    └── test_cli.py
```
