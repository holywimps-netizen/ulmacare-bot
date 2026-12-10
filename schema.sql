-- 얼마케어 (ulmacare.com) Cloudflare D1 스키마
-- 2027년 동물병원 전수공개 확장을 고려해 domain_type('human' | 'vet') 컬럼 포함

CREATE TABLE IF NOT EXISTS items (
  npay_cd TEXT PRIMARY KEY,
  item_slug TEXT NOT NULL,
  npay_kor_nm TEXT NOT NULL,
  display_nm TEXT NOT NULL,
  ai_summary TEXT DEFAULT '',
  ai_tip TEXT DEFAULT '',
  unit TEXT DEFAULT '회',
  default_qty INTEGER DEFAULT 1,
  is_popular INTEGER DEFAULT 0,
  domain_type TEXT DEFAULT 'human',
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS hospitals (
  ykiho TEXT PRIMARY KEY,
  yadm_nm TEXT NOT NULL,
  cl_cd TEXT DEFAULT '',
  cl_cd_nm TEXT DEFAULT '',
  sido_cd TEXT DEFAULT '',
  sido_nm TEXT NOT NULL,
  sggu_cd TEXT DEFAULT '',
  sggu_nm TEXT NOT NULL,
  region_slug TEXT NOT NULL,
  addr TEXT DEFAULT '',
  telno TEXT DEFAULT '',
  domain_type TEXT DEFAULT 'human',
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS prices (
  ykiho TEXT NOT NULL,
  npay_cd TEXT NOT NULL,
  yadm_npay_nm TEXT DEFAULT '',
  cur_amt INTEGER NOT NULL,
  adt_fr_dd TEXT DEFAULT '',
  adt_end_dd TEXT DEFAULT '',
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (ykiho, npay_cd),
  FOREIGN KEY (ykiho) REFERENCES hospitals(ykiho),
  FOREIGN KEY (npay_cd) REFERENCES items(npay_cd)
);

-- SEO 페이지 10ms 초고속 응답을 위한 시군구 x 항목 사전 집계 테이블
CREATE TABLE IF NOT EXISTS region_item_stats (
  region_slug TEXT NOT NULL,
  npay_cd TEXT NOT NULL,
  sido_nm TEXT NOT NULL,
  sggu_nm TEXT NOT NULL,
  hosp_count INTEGER NOT NULL,
  min_amt INTEGER NOT NULL,
  median_amt INTEGER NOT NULL,
  avg_amt INTEGER NOT NULL,
  max_amt INTEGER NOT NULL,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (region_slug, npay_cd)
);

CREATE INDEX IF NOT EXISTS idx_hospitals_region ON hospitals(region_slug, domain_type);
CREATE INDEX IF NOT EXISTS idx_prices_npay_amt ON prices(npay_cd, cur_amt);
CREATE INDEX IF NOT EXISTS idx_stats_slug ON region_item_stats(region_slug, npay_cd);
