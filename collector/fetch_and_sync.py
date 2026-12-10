"""얼마케어(ulmacare.com) - 심평원 6대 인기 비급여 항목 균형 수집 & D1 동기화 봇"""
import os
import re
import statistics
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from dotenv import load_dotenv

load_dotenv()

HOSTS = [
    "http://apis.data.go.kr/B551182/nonPaymentDamtInfoService",
    "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService",
]
API_KEY = os.getenv("HIRA_API_KEY", "").strip()
CF_ACCOUNT_ID = os.getenv("CF_ACCOUNT_ID", "").strip()
CF_D1_DATABASE_ID = os.getenv("CF_D1_DATABASE_ID", "").strip()
CF_API_TOKEN = os.getenv("CF_API_TOKEN", "").strip()

# 6대 인기 카테고리 정의 (카테고리별 대표 코드 균형 수집)
CATEGORIES = [
    {
        "slug": "dosu",
        "keywords": ["도수치료"],
        "display": "도수치료",
        "unit": "회",
        "default_qty": 10,
        "summary": "물리치료사가 손으로 뭉친 근육과 틀어진 척추·관절을 직접 교정해 통증을 줄이는 재활 치료예요.",
        "tip": "10회 패키지 기준 병원마다 최대 수십만 원 차이가 나며, 실손보험 세대별 횟수·한도 확인이 필수예요.",
    },
    {
        "slug": "mri",
        "keywords": ["MRI", "자기공명영상"],
        "display": "MRI 검사",
        "unit": "회",
        "default_qty": 1,
        "summary": "방사선 노출 없이 자기장으로 뇌·척추·관절 내부를 정밀하게 촬영하는 영상 검사예요.",
        "tip": "조영제 포함 여부와 3.0T 장비 여부에 따라 비용 차이가 크니 예약 전 확인하세요.",
    },
    {
        "slug": "implant",
        "keywords": ["임플란트"],
        "display": "치과 임플란트",
        "unit": "개",
        "default_qty": 2,
        "summary": "빠진 치아 자리에 인공 치근을 심고 보철물을 씌우는 비급여 치과 시술이에요.",
        "tip": "뼈이식(골이식)과 상악동 거상술 비용이 별도인지 총견적에 포함되는지 확인하세요.",
    },
    {
        "slug": "shingles",
        "keywords": ["대상포진"],
        "display": "대상포진 예방접종",
        "unit": "회",
        "default_qty": 2,
        "summary": "극심한 신경통을 유발하는 대상포진을 예방하는 백신 접종이에요.",
        "tip": "싱그릭스는 총 2회 접종 기준이므로 2회 총액으로 동네 최저가를 비교해 보세요.",
    },
    {
        "slug": "flu",
        "keywords": ["인플루엔자", "독감"],
        "display": "독감(4가) 예방접종",
        "unit": "명",
        "default_qty": 3,
        "summary": "유행성 A형·B형 독감 바이러스를 예방하는 계절 독감 백신 주사예요.",
        "tip": "3~4인 가족이 함께 맞으면 1인당 1만 원 차이도 총 4만 원 이상 절약돼요.",
    },
    {
        "slug": "ultrasound",
        "keywords": ["초음파"],
        "display": "초음파 검사",
        "unit": "회",
        "default_qty": 1,
        "summary": "인체에 무해한 초음파로 갑상선·복부·혈관 이상을 실시간으로 확인하는 검사예요.",
        "tip": "의학적 이상 소견이 있으면 건강보험 급여 전환이 가능한지 진료 시 꼭 확인하세요.",
    },
]

# 기본 수집 시/도: 서울(110000), 경기(310000), 부산(210000)
TARGET_SIDOS = [
    ("110000", "서울"),
    ("310000", "경기"),
    ("210000", "부산"),
]


def make_region_slug(sido_cd: str, sggu_cd: str) -> str:
    return f"r-{sido_cd or '00'}-{sggu_cd or '000000'}"


def sql_escape(val: Any) -> str:
    if val is None:
        return "NULL"
    return "'" + str(val).replace("'", "''") + "'"


def parse_int(text: Optional[str]) -> int:
    digits = re.sub(r"[^0-9]", "", text or "")
    return int(digits) if digits else 0


def call_hira(operation: str, params: Dict[str, Any], retries: int = 4) -> Optional[ET.Element]:
    headers = {"User-Agent": "Mozilla/5.0"}
    for attempt in range(retries):
        base = HOSTS[attempt % len(HOSTS)]
        url = f"{base}/{operation}"
        try:
            res = requests.get(
                url,
                params={"serviceKey": API_KEY, **params},
                headers=headers,
                timeout=30,
            )
            res.raise_for_status()
            root = ET.fromstring(res.content)
            code = root.findtext(".//header/resultCode")
            if code == "00":
                return root
            msg = root.findtext(".//header/resultMsg") or root.findtext(".//returnAuthMsg") or "Unknown"
            print(f"⚠️ {operation} 재시도 ({attempt + 1}/{retries}) [{code}]: {msg[:80]}")
        except Exception as exc:
            print(f"⚠️ {operation} 네트워크 재시도 ({attempt + 1}/{retries}): {exc}")
        time.sleep(2 * (attempt + 1))
    return None


def discover_balanced_codes(per_category: int = 2) -> List[Dict[str, Any]]:
    print("🔎 심평원 753개 비급여 항목 전체 코드 조회 중...")
    root = call_hira("getNonPaymentItemCodeList2", {"pageNo": 1, "numOfRows": 1000})
    if root is None:
        return []

    all_items = []
    for el in root.findall(".//body/items/item"):
        cd = (el.findtext("npayCd") or "").strip()
        nm = (el.findtext("npayKorNm") or "").strip()
        if cd and nm:
            all_items.append((cd, nm))
    print(f"   ✓ 전체 코드 {len(all_items)}개 로드 완료")

    selected: List[Dict[str, Any]] = []
    seen_cds = set()
    for cat in CATEGORIES:
        picked = 0
        for cd, nm in all_items:
            if cd in seen_cds:
                continue
            if any(kw in nm for kw in cat["keywords"]):
                selected.append({"cd": cd, "nm": nm, "cat": cat})
                seen_cds.add(cd)
                picked += 1
                print(f"   [{cat['display']}] {cd} -> {nm}")
                if picked >= per_category:
                    break
    return selected


def fetch_hosp_summary(item_cd: str, sido_cd: str, sido_fallback: str, num_of_rows: int = 80) -> List[Dict[str, Any]]:
    root = call_hira(
        "getNonPaymentItemHospList2",
        {"pageNo": 1, "numOfRows": num_of_rows, "itemCd": item_cd, "sidoCd": sido_cd},
    )
    if root is None:
        return []
    rows = []
    for el in root.findall(".//body/items/item"):
        min_prc = parse_int(el.findtext("minPrc"))
        max_prc = parse_int(el.findtext("maxPrc"))
        cur_amt = min_prc or max_prc or parse_int(el.findtext("curAmt"))
        if cur_amt <= 0:
            continue
        rows.append({
            "ykiho": (el.findtext("ykiho") or "").strip(),
            "yadm_nm": (el.findtext("yadmNm") or "").strip(),
            "cl_cd": (el.findtext("clCd") or "").strip(),
            "cl_cd_nm": (el.findtext("clCdNm") or "").strip(),
            "sido_cd": (el.findtext("sidoCd") or sido_cd).strip(),
            "sido_nm": (el.findtext("sidoCdNm") or sido_fallback).strip(),
            "sggu_cd": (el.findtext("sgguCd") or "").strip(),
            "sggu_nm": (el.findtext("sgguCdNm") or "").strip(),
            "npay_cd": (el.findtext("npayCd") or item_cd).strip(),
            "npay_kor_nm": (el.findtext("npayKorNm") or "").strip(),
            "yadm_npay_nm": f"최저 {min_prc:,}원 ~ 최고 {max_prc:,}원" if max_prc > min_prc > 0 else "",
            "cur_amt": cur_amt,
            "adt_fr_dd": (el.findtext("adtFrDd") or "").strip(),
            "adt_end_dd": (el.findtext("adtEndDd") or "").strip(),
        })
    return rows


def build_sql_statements(records: List[Dict[str, Any]], code_meta: Dict[str, Dict[str, Any]]) -> List[str]:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    items_map: Dict[str, Dict[str, Any]] = {}
    hosp_map: Dict[str, Dict[str, Any]] = {}
    stats_bucket: Dict[tuple, List[int]] = defaultdict(list)
    stats_meta: Dict[tuple, tuple] = {}
    stmts: List[str] = []

    for r in records:
        if not r["ykiho"] or not r["npay_cd"]:
            continue
        rslug = make_region_slug(r["sido_cd"], r["sggu_cd"])
        if r["npay_cd"] not in items_map:
            cat = code_meta.get(r["npay_cd"], {})
            short_nm = r["npay_kor_nm"].split("/")[-1].strip() if "/" in r["npay_kor_nm"] else r["npay_kor_nm"]
            disp = f"{cat.get('display', short_nm)} ({short_nm})" if cat.get("display") and short_nm != cat.get("display") else (cat.get("display") or short_nm)
            items_map[r["npay_cd"]] = {
                "slug": cat.get("slug", r["npay_cd"].lower()),
                "kor": r["npay_kor_nm"],
                "display": disp[:60],
                "summary": cat.get("summary", ""),
                "tip": cat.get("tip", ""),
                "unit": cat.get("unit", "회"),
                "default_qty": cat.get("default_qty", 1),
                "pop": 1 if cat else 0,
            }
        if r["ykiho"] not in hosp_map:
            hosp_map[r["ykiho"]] = {**r, "region_slug": rslug}
        key = (rslug, r["npay_cd"])
        stats_bucket[key].append(r["cur_amt"])
        stats_meta[key] = (r["sido_nm"], r["sggu_nm"])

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

    for r in records:
        if not r["ykiho"] or not r["npay_cd"]:
            continue
        stmts.append(
            "INSERT OR REPLACE INTO prices (ykiho, npay_cd, yadm_npay_nm, cur_amt, adt_fr_dd, adt_end_dd, updated_at) "
            f"VALUES ({sql_escape(r['ykiho'])}, {sql_escape(r['npay_cd'])}, {sql_escape(r['yadm_npay_nm'])}, "
            f"{r['cur_amt']}, {sql_escape(r['adt_fr_dd'])}, {sql_escape(r['adt_end_dd'])}, {sql_escape(now_iso)});"
        )

    for (rslug, npay_cd), amounts in stats_bucket.items():
        sido_nm, sggu_nm = stats_meta[(rslug, npay_cd)]
        stmts.append(
            "INSERT OR REPLACE INTO region_item_stats (region_slug, npay_cd, sido_nm, sggu_nm, hosp_count, min_amt, median_amt, avg_amt, max_amt, updated_at) "
            f"VALUES ({sql_escape(rslug)}, {sql_escape(npay_cd)}, {sql_escape(sido_nm)}, {sql_escape(sggu_nm)}, "
            f"{len(amounts)}, {min(amounts)}, {int(round(statistics.median(amounts)))}, "
            f"{int(round(sum(amounts) / len(amounts)))}, {max(amounts)}, {sql_escape(now_iso)});"
        )

    return stmts


def push_to_cloudflare_d1(statements: List[str], chunk_size: int = 50) -> None:
    if not (CF_ACCOUNT_ID and CF_D1_DATABASE_ID and CF_API_TOKEN):
        print("ℹ️ Cloudflare D1 비밀키가 비어 있어 로컬 SQL만 저장합니다.")
        return

    endpoint = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/d1/database/{CF_D1_DATABASE_ID}/query"
    headers = {
        "Authorization": f"Bearer {CF_API_TOKEN}",
        "Content-Type": "application/json",
    }

    for i in range(0, len(statements), chunk_size):
        batch_sql = "\n".join(statements[i : i + chunk_size])
        res = requests.post(endpoint, headers=headers, json={"sql": batch_sql}, timeout=30)
        res.raise_for_status()
        body = res.json()
        if not body.get("success"):
            raise RuntimeError(f"D1 업로드 실패: {body}")
    print(f"✅ Cloudflare D1 동기화 완료! ({len(statements):,}개 SQL 반영)")


def main() -> None:
    if not API_KEY:
        raise SystemExit("❌ HIRA_API_KEY가 필요합니다.")

    selected = discover_balanced_codes(per_category=2)
    if not selected:
        raise SystemExit("❌ 항목 코드를 가져오지 못했습니다.")

    code_meta = {s["cd"]: s["cat"] for s in selected}
    all_rows: List[Dict[str, Any]] = []

    for item in selected:
        for sido_cd, sido_nm in TARGET_SIDOS:
            rows = fetch_hosp_summary(item["cd"], sido_cd, sido_nm, num_of_rows=60)
            all_rows.extend(rows)
            print(f"📥 [{item['cat']['display']} / {sido_nm}] {item['cd']} -> {len(rows)}건 (누적 {len(all_rows)}건)")
            time.sleep(0.3)

    if not all_rows:
        raise SystemExit("❌ 수집된 가격 데이터가 0건입니다.")

    stmts = build_sql_statements(all_rows, code_meta)
    Path("dist").mkdir(exist_ok=True)
    Path("dist/sync_d1.sql").write_text("\n".join(stmts), encoding="utf-8")
    push_to_cloudflare_d1(stmts)


if __name__ == "__main__":
    main()
