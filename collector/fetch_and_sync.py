"""얼마케어(ulmacare.com) v2 — 초고속·타임아웃 안전 심평원 6대 인기 항목 수집 & Cloudflare D1 동기화 봇"""
import os
import re
import statistics
import sys
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv("HIRA_API_KEY", "").strip()
CF_ACCOUNT_ID = os.getenv("CF_ACCOUNT_ID", "").strip()
CF_D1_DATABASE_ID = os.getenv("CF_D1_DATABASE_ID", "").strip()
CF_API_TOKEN = os.getenv("CF_API_TOKEN", "").strip()

# 전체 수집 최대 시간 제한 (초) — 서버가 느려도 절대 20분씩 멈추지 않고 안전하게 종료 후 업로드
MAX_FETCH_SECONDS = int(os.getenv("MAX_FETCH_SECONDS", "150"))
ROWS_PER_CALL = int(os.getenv("ROWS_PER_CALL", "100"))

HOSTS = [
    "http://apis.data.go.kr/B551182/nonPaymentDamtInfoService",
    "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService",
]

# 서울 / 경기 / 부산 (초기 핵심 3대 권역)
TARGET_SIDOS: List[Tuple[str, str]] = [
    ("110000", "서울"),
    ("310000", "경기"),
    ("210000", "부산"),
]

# 6대 인기 카테고리 정의 (ulmacare-web v2의 POPULAR_TABS와 1:1 일치)
CATEGORIES = [
    {
        "slug": "dosu",
        "display": "도수치료",
        "keywords": ["도수치료"],
        "unit": "회",
        "default_qty": 10,
        "summary": "치료사가 손으로 굳은 관절·근육과 체형을 교정해 통증을 줄이는 대표적인 비급여 재활 치료예요.",
        "tip": "병원마다 1회 기준 시간(30분~60분)과 실손보험 적용 기준이 다르니 방문 전 확인하세요.",
    },
    {
        "slug": "mri",
        "display": "MRI",
        "keywords": ["자기공명영상진단료", "MRI"],
        "unit": "회",
        "default_qty": 1,
        "summary": "방사선 노출 없이 자기장으로 뇌·척추·관절 내부를 정밀하게 촬영하는 비급여 영상 검사예요.",
        "tip": "조영제 포함 여부와 3.0T 고해상도 장비 여부에 따라 비용이 크게 달라져요.",
    },
    {
        "slug": "implant",
        "display": "임플란트",
        "keywords": ["임플란트"],
        "unit": "개",
        "default_qty": 2,
        "summary": "상실된 치아 자리에 인공 치근을 심고 보철물을 올려 치아 기능을 회복하는 치과 비급여 시술이에요.",
        "tip": "보철물 재질(지르코니아·PFM 등)과 뼈이식(골이식) 포함 여부를 반드시 함께 비교하세요.",
    },
    {
        "slug": "shingles",
        "display": "대상포진",
        "keywords": ["대상포진"],
        "unit": "회",
        "default_qty": 2,
        "summary": "면역력이 떨어질 때 발병하는 대상포진과 신경통을 예방하기 위한 비급여 예방접종이에요.",
        "tip": "생백신(1회)과 사백신/싱그릭스(2회)에 따라 총 접종 비용이 다르니 백신 종류를 확인하세요.",
    },
    {
        "slug": "flu",
        "display": "독감(4가)",
        "keywords": ["인플루엔자", "독감"],
        "unit": "명",
        "default_qty": 3,
        "summary": "계절성 A형·B형 독감 바이러스를 예방하기 위해 매년 접종하는 비급여 예방백신이에요.",
        "tip": "국산·수입 백신 종류와 소아·어르신 국가 무료접종 대상 여부를 먼저 확인해 보세요.",
    },
    {
        "slug": "ultrasound",
        "display": "초음파",
        "keywords": ["초음파"],
        "unit": "회",
        "default_qty": 1,
        "summary": "인체에 무해한 초음파로 복부·갑상선·관절 등 내부 장기와 조직을 실시간으로 확인하는 검사예요.",
        "tip": "질환 의심 소견이 있으면 건강보험(급여) 적용이 가능할 수 있으니 진료 시 문의하세요.",
    },
]


def log(msg: str) -> None:
    print(msg, flush=True)


def parse_int(raw: Optional[str]) -> int:
    if not raw:
        return 0
    digits = re.sub(r"[^0-9]", "", raw)
    return int(digits) if digits else 0


def make_region_slug(sido_cd: str, sggu_cd: str) -> str:
    return f"r-{sido_cd or '00'}-{sggu_cd or '000000'}"


def sql_escape(val: Any) -> str:
    if val is None:
        return "NULL"
    s = str(val).replace("'", "''")
    return f"'{s}'"


def call_hira_xml(operation: str, params: Dict[str, Any], retries: int = 2) -> Optional[ET.Element]:
    """짧은 타임아웃(연결 5초 / 응답 10초)으로 빠르게 시도하고 막히면 즉시 건너뜀."""
    last_err = ""
    for attempt in range(retries):
        host = HOSTS[attempt % len(HOSTS)]
        url = f"{host}/{operation}"
        try:
            res = requests.get(url, params=params, timeout=(5, 10))
            res.raise_for_status()
            root = ET.fromstring(res.content)
            code = root.findtext(".//header/resultCode")
            if code == "00":
                return root
            msg = root.findtext(".//header/resultMsg") or root.findtext(".//returnAuthMsg") or "Unknown"
            last_err = f"코드[{code}] {msg}"
        except Exception as exc:
            last_err = str(exc)[:120]

        if attempt + 1 < retries:
            time.sleep(0.8)

    log(f"  ⚠️ API 건너뜀 ({operation}): {last_err}")
    return None


def fetch_item_codes() -> List[Dict[str, str]]:
    log("📋 1단계: 심평원 전체 비급여 항목 코드 조회 중...")
    root = call_hira_xml(
        "getNonPaymentItemCodeList2",
        {"serviceKey": API_KEY, "pageNo": 1, "numOfRows": 1000},
        retries=3,
    )
    if root is None:
        raise SystemExit("❌ 심평원 항목 코드 목록을 가져오지 못했습니다. 잠시 후 다시 시도해 주세요.")

    codes: List[Dict[str, str]] = []
    for el in root.findall(".//body/items/item"):
        cd = (el.findtext("npayCd") or "").strip()
        nm = (el.findtext("npayKorNm") or "").strip()
        if cd and nm:
            codes.append({"npay_cd": cd, "npay_kor_nm": nm})
    log(f"✅ 전체 비급여 항목 코드 {len(codes):,}개 확인 완료")
    return codes


def select_category_targets(all_codes: List[Dict[str, str]], per_cat: int = 2) -> List[List[Dict[str, Any]]]:
    """카테고리별 최대 per_cat개 코드를 뽑아 Round 1(각 1개씩), Round 2(각 2번째) 순서로 반환."""
    rounds: List[List[Dict[str, Any]]] = [[] for _ in range(per_cat)]
    used_cds = set()

    for cat in CATEGORIES:
        matched = []
        for c in all_codes:
            if c["npay_cd"] in used_cds:
                continue
            if any(kw in c["npay_kor_nm"] for kw in cat["keywords"]):
                matched.append(c)
                used_cds.add(c["npay_cd"])
                if len(matched) >= per_cat:
                    break

        if not matched:
            log(f"  ⚠️ '{cat['display']}' 일치 코드 없음")
            continue

        for idx, item in enumerate(matched):
            rounds[idx].append({"cat": cat, "npay_cd": item["npay_cd"], "npay_kor_nm": item["npay_kor_nm"]})

    return rounds


def fetch_hosp_prices(item_cd: str, sido_cd: str) -> List[Dict[str, Any]]:
    root = call_hira_xml(
        "getNonPaymentItemHospList2",
        {
            "serviceKey": API_KEY,
            "itemCd": item_cd,
            "sidoCd": sido_cd,
            "pageNo": 1,
            "numOfRows": ROWS_PER_CALL,
        },
        retries=2,
    )
    if root is None:
        return []

    rows: List[Dict[str, Any]] = []
    for el in root.findall(".//body/items/item"):
        cur_amt = parse_int(el.findtext("curAmt"))
        min_prc = parse_int(el.findtext("minPrc"))
        max_prc = parse_int(el.findtext("maxPrc"))
        price = cur_amt if cur_amt > 0 else (min_prc if min_prc > 0 else max_prc)
        if price <= 0:
            continue

        ykiho = (el.findtext("ykiho") or "").strip()
        yadm_nm = (el.findtext("yadmNm") or "").strip()
        npay_cd = (el.findtext("npayCd") or item_cd).strip()
        if not ykiho or not yadm_nm:
            continue

        sido_nm = (el.findtext("sidoCdNm") or "").strip()
        sggu_nm = (el.findtext("sgguCdNm") or "").strip() or sido_nm or "기타"
        rows.append({
            "ykiho": ykiho,
            "yadm_nm": yadm_nm,
            "cl_cd": (el.findtext("clCd") or "").strip(),
            "cl_cd_nm": (el.findtext("clCdNm") or "").strip(),
            "sido_cd": (el.findtext("sidoCd") or sido_cd).strip(),
            "sido_nm": sido_nm,
            "sggu_cd": (el.findtext("sgguCd") or "").strip(),
            "sggu_nm": sggu_nm,
            "npay_cd": npay_cd,
            "npay_kor_nm": (el.findtext("npayKorNm") or "").strip(),
            "yadm_npay_nm": (el.findtext("yadmNpayCdNm") or "").strip(),
            "cur_amt": price,
            "adt_fr_dd": (el.findtext("adtFrDd") or "").strip(),
            "adt_end_dd": (el.findtext("adtEndDd") or "").strip(),
        })
    return rows


def build_sql_statements(records: List[Dict[str, Any]], cat_by_code: Dict[str, Dict[str, Any]]) -> List[str]:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    items_map: Dict[str, Dict[str, Any]] = {}
    hosp_map: Dict[str, Dict[str, Any]] = {}
    price_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    stats_bucket: Dict[Tuple[str, str], List[int]] = defaultdict(list)
    stats_meta: Dict[Tuple[str, str], Tuple[str, str]] = {}

    for r in records:
        rslug = make_region_slug(r["sido_cd"], r["sggu_cd"])
        cd = r["npay_cd"]

        if cd not in items_map:
            cat = cat_by_code.get(cd)
            if cat:
                items_map[cd] = {
                    "slug": cat["slug"],
                    "kor": r["npay_kor_nm"] or cat["display"],
                    "display": cat["display"],
                    "summary": cat["summary"],
                    "tip": cat["tip"],
                    "unit": cat["unit"],
                    "default_qty": cat["default_qty"],
                    "pop": 1,
                }
            else:
                items_map[cd] = {
                    "slug": cd.lower(),
                    "kor": r["npay_kor_nm"] or cd,
                    "display": r["npay_kor_nm"] or cd,
                    "summary": "",
                    "tip": "",
                    "unit": "회",
                    "default_qty": 1,
                    "pop": 0,
                }

        if r["ykiho"] not in hosp_map:
            hosp_map[r["ykiho"]] = {**r, "region_slug": rslug}

        pkey = (r["ykiho"], cd)
        if pkey not in price_map or r["cur_amt"] < price_map[pkey]["cur_amt"]:
            price_map[pkey] = r

    for (_, cd), r in price_map.items():
        rslug = make_region_slug(r["sido_cd"], r["sggu_cd"])
        stats_bucket[(rslug, cd)].append(r["cur_amt"])
        stats_meta[(rslug, cd)] = (r["sido_nm"], r["sggu_nm"])

    stmts: List[str] = []

    for npay_cd, it in items_map.items():
        stmts.append(
            "INSERT OR REPLACE INTO items (npay_cd, item_slug, npay_kor_nm, display_nm, ai_summary, ai_tip, unit, default_qty, is_popular, domain_type, updated_at) "
            f"VALUES ({sql_escape(npay_cd)}, {sql_escape(it['slug'])}, {sql_escape(it['kor'])}, {sql_escape(it['display'])}, "
            f"{sql_escape(it['summary'])}, {sql_escape(it['tip'])}, {sql_escape(it['unit'])}, {it['default_qty']}, {it['pop']}, 'human', {sql_escape(now_iso)});"
        )

    for ykiho, h in hosp_map.items():
        stmts.append(
            "INSERT OR REPLACE INTO hospitals (ykiho, yadm_nm, cl_cd, cl_cd_nm, sido_cd, sido_nm, sggu_cd, sggu_nm, region_slug, domain_type, updated_at) "
            f"VALUES ({sql_escape(ykiho)}, {sql_escape(h['yadm_nm'])}, {sql_escape(h['cl_cd'])}, {sql_escape(h['cl_cd_nm'])}, "
            f"{sql_escape(h['sido_cd'])}, {sql_escape(h['sido_nm'])}, {sql_escape(h['sggu_cd'])}, {sql_escape(h['sggu_nm'])}, "
            f"{sql_escape(h['region_slug'])}, 'human', {sql_escape(now_iso)});"
        )

    for r in price_map.values():
        stmts.append(
            "INSERT OR REPLACE INTO prices (ykiho, npay_cd, yadm_npay_nm, cur_amt, adt_fr_dd, adt_end_dd, updated_at) "
            f"VALUES ({sql_escape(r['ykiho'])}, {sql_escape(r['npay_cd'])}, {sql_escape(r['yadm_npay_nm'])}, "
            f"{r['cur_amt']}, {sql_escape(r['adt_fr_dd'])}, {sql_escape(r['adt_end_dd'])}, {sql_escape(now_iso)});"
        )

    for (rslug, npay_cd), amounts in stats_bucket.items():
        sido_nm, sggu_nm = stats_meta[(rslug, npay_cd)]
        min_amt = min(amounts)
        max_amt = max(amounts)
        avg_amt = int(round(sum(amounts) / len(amounts)))
        med_amt = int(round(statistics.median(amounts)))
        stmts.append(
            "INSERT OR REPLACE INTO region_item_stats (region_slug, npay_cd, sido_nm, sggu_nm, hosp_count, min_amt, median_amt, avg_amt, max_amt, updated_at) "
            f"VALUES ({sql_escape(rslug)}, {sql_escape(npay_cd)}, {sql_escape(sido_nm)}, {sql_escape(sggu_nm)}, "
            f"{len(amounts)}, {min_amt}, {med_amt}, {avg_amt}, {max_amt}, {sql_escape(now_iso)});"
        )

    return stmts


def push_to_cloudflare_d1(statements: List[str], chunk_size: int = 50) -> None:
    if not (CF_ACCOUNT_ID and CF_D1_DATABASE_ID and CF_API_TOKEN):
        log("ℹ️ Cloudflare D1 환경변수가 비어 있어 로컬 SQL 파일만 저장했습니다.")
        return

    endpoint = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/d1/database/{CF_D1_DATABASE_ID}/query"
    headers = {
        "Authorization": f"Bearer {CF_API_TOKEN}",
        "Content-Type": "application/json",
    }

    total_chunks = (len(statements) + chunk_size - 1) // chunk_size
    log(f"☁️ 3단계: Cloudflare D1 업로드 시작 (총 {len(statements):,}개 SQL / {total_chunks}묶음)")

    for idx in range(0, len(statements), chunk_size):
        chunk_no = idx // chunk_size + 1
        batch_sql = "\n".join(statements[idx : idx + chunk_size])
        for attempt in range(2):
            try:
                res = requests.post(endpoint, headers=headers, json={"sql": batch_sql}, timeout=(10, 25))
                res.raise_for_status()
                body = res.json()
                if not body.get("success"):
                    raise RuntimeError(f"D1 응답 오류: {body}")
                break
            except Exception as exc:
                if attempt == 1:
                    raise
                log(f"  ⚠️ D1 묶음 {chunk_no}/{total_chunks} 재시도: {exc}")
                time.sleep(1.5)
        if chunk_no % 5 == 0 or chunk_no == total_chunks:
            log(f"  ✅ D1 업로드 진행: {chunk_no}/{total_chunks} 묶음 완료")

    log(f"🎉 Cloudflare D1 동기화 완료 ({len(statements):,}개 SQL 문 반영)")


def main() -> None:
    if not API_KEY:
        raise SystemExit("❌ HIRA_API_KEY 환경변수가 필요합니다.")

    start_ts = time.monotonic()
    all_codes = fetch_item_codes()
    rounds = select_category_targets(all_codes, per_cat=2)

    all_rows: List[Dict[str, Any]] = []
    cat_by_code: Dict[str, Dict[str, Any]] = {}
    stopped_by_budget = False

    log(f"🏥 2단계: 6대 인기 항목 라운드 로빈 수집 시작 (최대 제한시간 {MAX_FETCH_SECONDS}초)")

    for r_idx, targets in enumerate(rounds, start=1):
        if stopped_by_budget:
            break
        log(f"--- [Round {r_idx}] 6대 카테고리 대표 항목 수집 ---")
        for t in targets:
            cat = t["cat"]
            cd = t["npay_cd"]
            cat_by_code[cd] = cat
            for sido_cd, sido_nm in TARGET_SIDOS:
                elapsed = time.monotonic() - start_ts
                if elapsed >= MAX_FETCH_SECONDS:
                    log(f"⏱️ 안전 제한시간({MAX_FETCH_SECONDS}초) 도달 — 지금까지 수집한 데이터만 즉시 D1에 반영합니다.")
                    stopped_by_budget = True
                    break

                rows = fetch_hosp_prices(cd, sido_cd)
                all_rows.extend(rows)
                log(f"  📥 [{cat['display']}] {sido_nm} ({cd}) → {len(rows)}건 (누적 {len(all_rows):,}건 / {int(elapsed)}초 경과)")
                time.sleep(0.15)
            if stopped_by_budget:
                break

    if not all_rows:
        raise SystemExit("⚠️ 이번 실행에서 수집된 병원 데이터가 0건입니다. 심평원 서버 점검 시간일 수 있습니다.")

    stmts = build_sql_statements(all_rows, cat_by_code)
    out_dir = Path("dist")
    out_dir.mkdir(exist_ok=True)
    out_sql = out_dir / "sync_d1.sql"
    out_sql.write_text("\n".join(stmts), encoding="utf-8")
    log(f"💾 SQL 생성 완료: {out_sql} ({len(stmts):,}줄, 병원·가격 실데이터 {len(all_rows):,}건)")

    push_to_cloudflare_d1(stmts, chunk_size=50)
    log(f"🏁 전체 작업 완료 (총 {int(time.monotonic() - start_ts)}초 소요)")


if __name__ == "__main__":
    main()
