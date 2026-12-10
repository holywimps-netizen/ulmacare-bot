"""얼마케어(ulmacare.com) - 심평원 비급여 OpenAPI 진단 테스트"""
import os
import sys
import xml.etree.ElementTree as ET
import requests
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv("HIRA_API_KEY", "").strip()
ENDPOINTS = [
    ("HTTPS 코드목록", "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService/getNonPaymentItemCodeList", {"pageNo": 1, "numOfRows": 5}),
    ("HTTP 코드목록", "http://apis.data.go.kr/B551182/nonPaymentDamtInfoService/getNonPaymentItemCodeList", {"pageNo": 1, "numOfRows": 5}),
    ("HTTPS 병원상세(서울)", "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService/getNonPaymentItemHospDtlList", {"pageNo": 1, "numOfRows": 5, "sidoCd": "110000"}),
]

def run_test() -> None:
    if not API_KEY:
        print("❌ HIRA_API_KEY가 비어 있습니다.")
        sys.exit(1)

    headers = {"User-Agent": "Mozilla/5.0"}
    success = False

    for label, url, extra in ENDPOINTS:
        print(f"\n🔍 [{label}] 테스트 중...")
        try:
            res = requests.get(url, params={"serviceKey": API_KEY, **extra}, headers=headers, timeout=45)
            print(f"   HTTP 상태코드: {res.status_code}")
            root = ET.fromstring(res.content)
            err = root.findtext(".//returnAuthMsg") or root.findtext(".//errMsg")
            if err:
                print(f"   ⚠️ 인증 메시지: {err}")
                continue
            code = root.findtext(".//header/resultCode")
            total = root.findtext(".//body/totalCount") or "0"
            if code == "00":
                print(f"   ✅ 성공! 전체 건수: {int(total):,}건")
                for el in root.findall(".//body/items/item")[:3]:
                    name = el.findtext("npayKorNm") or el.findtext("divCd1Nm") or "-"
                    hosp = el.findtext("yadmNm") or ""
                    amt = el.findtext("curAmt") or ""
                    print(f"      - {hosp} {name} {amt}")
                success = True
            else:
                print(f"   ❌ 오류코드 [{code}]: {root.findtext('.//header/resultMsg')}")
        except Exception as exc:
            print(f"   ❌ 실패: {exc}")

    if not success:
        sys.exit(1)

if __name__ == "__main__":
    run_test()
