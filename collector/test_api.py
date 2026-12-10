"""얼마케어(ulmacare.com) - 심평원 비급여 OpenAPI 1분 연결 테스트"""
import os
import sys
import xml.etree.ElementTree as ET
import requests
from dotenv import load_dotenv

load_dotenv()

BASE_URL = "https://apis.data.go.kr/B551182/nonPaymentDamtInfoService"
API_KEY = os.getenv("HIRA_API_KEY", "").strip()


def test_hira_api() -> None:
    if not API_KEY or "여기에_" in API_KEY:
        print("❌ .env 파일에 HIRA_API_KEY (Decoding 키)를 먼저 입력해 주세요.")
        sys.exit(1)

    url = f"{BASE_URL}/getNonPaymentItemHospDtlList"
    params = {
        "serviceKey": API_KEY,
        "pageNo": 1,
        "numOfRows": 5,
    }

    print("🔍 심평원 비급여 OpenAPI 연결 테스트 중...")
    try:
        res = requests.get(url, params=params, timeout=15)
        res.raise_for_status()
    except requests.RequestException as exc:
        print(f"❌ 네트워크 요청 실패: {exc}")
        sys.exit(1)

    try:
        root = ET.fromstring(res.content)
    except ET.ParseError:
        print("❌ XML 파싱 실패. 원본 응답 일부:")
        print(res.text[:400])
        sys.exit(1)

    # 공공데이터포털 게이트웨이 오류 확인
    err_msg = root.findtext(".//errMsg")
    auth_msg = root.findtext(".//returnAuthMsg")
    if err_msg or auth_msg:
        print(f"⚠️ API 인증 응답: {err_msg or ''} / {auth_msg or ''}")
        if auth_msg and "NOT_REGISTERED" in auth_msg:
            print("💡 자동승인 직후에는 실제 서버 반영까지 1~2시간 걸릴 수 있습니다. 잠시 후 다시 실행해 보세요.")
        sys.exit(1)

    result_code = root.findtext(".//header/resultCode")
    result_msg = root.findtext(".//header/resultMsg")
    total_count = root.findtext(".//body/totalCount") or "0"

    if result_code != "00":
        print(f"❌ 심평원 응답 오류: [{result_code}] {result_msg}")
        sys.exit(1)

    print(f"✅ 심평원 OpenAPI 정상 연결! (전체 데이터 건수: {int(total_count):,}건)")
    print("-" * 60)
    for idx, item in enumerate(root.findall(".//body/items/item"), start=1):
        yadm = item.findtext("yadmNm", "-")
        sido = item.findtext("sidoCdNm", "")
        sggu = item.findtext("sgguCdNm", "")
        npay = item.findtext("npayKorNm", "-")
        amt = item.findtext("curAmt", "0")
        print(f"{idx}. [{sido} {sggu}] {yadm} | {npay} | {int(amt):,}원")
    print("-" * 60)
    print("🎉 테스트 성공! 이제 D1 데이터베이스 생성 및 전체 수집 봇으로 넘어갈 수 있습니다.")


if __name__ == "__main__":
    test_hira_api()
