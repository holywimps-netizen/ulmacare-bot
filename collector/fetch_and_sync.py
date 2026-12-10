"""얼마케어(ulmacare.com) - 심평원 비급여 진료비(16.3월 이후 요약 API) 수집 & D1 동기화 봇"""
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

POPULAR_KEYWORDS = {
    "도수치료": {"slug": "dosu", "display": "도수치료", "unit": "회", "default_qty": 10},
    "MRI": {"slug": "mri", "display": "MRI", "unit": "회", "default_qty": 1},
    "임플란트": {"slug": "implant", "display": "임플란트", "unit": "개", "default_qty": 2},
    "대상포진": {"slug": "shingles", "display": "대상포진", "unit": "회", "default_qty": 2},
    "인플루엔자": {"slug": "flu", "display": "독감(4가)", "unit": "명", "default_qty": 3},
    "초음파": {"slug": "ultrasound", "display": "초음파", "unit": "회", "default_qty": 1},
}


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
            print(f"⚠️ {operation} 재시도 ({attempt + 1}/{retries}) [{code}]: {msg[:100]}")
        except Exception as exc:
            print(f"⚠️ {operation} 네트워크 재시도 ({attempt + 1}/{retries}): {exc}")
        time.sleep(2 * (attempt + 1))
    return None


def discover_target_codes(limit: int = 3) -> List[Dict[str, str]]:
    print("🔎 심평원 16.3월 이후 비급여 항목 코드 조회 중...")
    root = call_hira("getNonPaymentItemCodeList2", {"pageNo": 1, "numOfRows": 300})
    found: List[Dict[str, str]] = []
    seen = set()
    if root is not None:
        for el in root.findall(".//body/items/item"):
            cd = (el.findtext("npayCd") or "").strip()
            nm = (el.findtext("npayKorNm") or "").strip()
            if not cd or cd in seen:
                continue
            for kw in POPULAR_KEYWORDS:
                if kw in nm:
                    found.append({"cd": cd, "nm": nm})
                    seen.add(cd)
                    print(f"   ✓ 발견: {cd} ({nm})")
                    break
            if len(found) >= limit:
                break
    return found


def fetch_hosp_summary(item_cd: str = "", sido_cd: str = "110000", num_of_rows: int = 50) -> List[Dict[str, Any]]:
    params: Dict[str, Any] = {"pageNo": 1, "numOfRows": num_of_rows, "sidoCd": sido_cd}
    if item_cd:
        params["itemCd"] = item_cd
    root = call_hira("getNonPaymentItemHospList2", params)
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
            "sido_nm": (el.findtext("sidoCdNm") or "서울").strip(),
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


def build_sql_statements(records: List[Dict[str, Any]]) -> List[str]:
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
            meta = {"slug": r["npay_cd"].lower(), "display": r["npay_kor_nm"], "unit": "회", "default_qty": 1, "pop": 0}
            for kw, info in POPULAR_KEYWORDS.items():
                if kw in r["npay_kor_nm"]:
                    meta = {**info, "pop": 1}
                    break
            items_map[r["npay_cd"]] = {**meta, "kor": r["npay_kor_nm"]}
        if r["ykiho"] not in hosp_map:
            hosp_map[r["ykiho"]] = {**r, "region_slug": rslug}
        key = (rslug, r["npay_cd"])
        stats_bucket[key].append(r["cur_amt"])
        stats_meta[key] = (r["sido_nm"], r["sggu_nm"])

    for npay_cd, it in items_map.items():
        stmts.append(
            "INSERT OR REPLACE INTO items (npay_cd, item_slug, npay_kor_nm, display_nm, unit, default_qty, is_popular, domain_type, updated_at) "
            f"VALUES ({sql_escape(npay_cd)}, {sql_escape(it['slug'])}, {sql_escape(it['kor'])}, {sql_escape(it['display'])}, "
            f"{sql_escape(it['unit'])}, {it['default_qty']}, {it['pop']}, 'human', {sql_escape(now_iso)});"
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

    max_items = int(os.getenv("MAX_PAGES", "3"))
    codes = discover_target_codes(limit=max_items)
    all_rows: List[Dict[str, Any]] = []

    if codes:
        for idx, item in enumerate(codes, start=1):
            rows = fetch_hosp_summary(item_cd=item["cd"], sido_cd="110000", num_of_rows=50)
            all_rows.extend(rows)
            print(f"📥 [{idx}/{len(codes)}] {item['nm']} ({item['cd']}) 수집: {len(rows)}건 (누적 {len(all_rows)}건)")
            time.sleep(0.5)
    else:
        print("ℹ️ 항목 코드 필터 없이 서울 지역 요약 목록을 직접 조회합니다.")
        all_rows = fetch_hosp_summary(item_cd="", sido_cd="110000", num_of_rows=50)
        print(f"📥 서울 요약 목록 수집: {len(all_rows)}건")

    if not all_rows:
        raise SystemExit("❌ 수집된 가격 데이터가 0건입니다.")

    stmts = build_sql_statements(all_rows)
    Path("dist").mkdir(exist_ok=True)
    Path("dist/sync_d1.sql").write_text("\n".join(stmts), encoding="utf-8")
    push_to_cloudflare_d1(stmts)


if __name__ == "__main__":
    main()
