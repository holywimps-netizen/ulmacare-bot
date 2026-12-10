# 얼마케어 (ulmacare.com) — 2단계: 데이터 수집 봇 & D1 스키마

심평원 비급여 진료비 OpenAPI 데이터를 월 1회 자동 수집해 Cloudflare D1에 적재하는 백엔드 수집 패키지입니다.

## 1. 로컬에서 API 키 1분 테스트하기

```bash
# 1) .env 파일 생성 후 복사해 둔 Decoding 키 붙여넣기
cp .env.example .env

# 2) 패키지 설치
pip install -r collector/requirements.txt

# 3) 심평원 API 연결 테스트 실행
python collector/test_api.py
```

`✅ 심평원 OpenAPI 정상 연결!` 메시지와 샘플 병원 5곳이 출력되면 성공입니다.

## 2. Cloudflare D1 테이블 생성 (다음 단계)

```bash
wrangler d1 create ulmacare-db
wrangler d1 execute ulmacare-db --remote --file=./schema.sql
```

## 3. GitHub Actions 월 1회 자동화 설정

GitHub 저장소 **Settings → Secrets and variables → Actions**에 아래 4개 Secret을 등록하면 매월 2일 새벽 4시(KST)에 자동 실행됩니다.
- `HIRA_API_KEY` (공공데이터포털 Decoding 키)
- `CF_ACCOUNT_ID`
- `CF_D1_DATABASE_ID`
- `CF_API_TOKEN` (D1 Edit 권한 토큰)
