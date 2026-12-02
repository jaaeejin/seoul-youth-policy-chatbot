"""GET /health, GET /policies

/health   : 배포 확인용. 리전·시각·정책 테이블 연결 상태를 돌려준다.
/policies : DynamoDB 정책 목록과 신청 기간 상태(모집 중 / 마감 임박 / 마감 / 상시)를 돌려준다.
            정책 목록은 문서 처리 Lambda(ingest)가 문서를 적재할 때 채운다.
"""
import json
import os
from datetime import date, datetime, timezone, timedelta

import boto3

KST = timezone(timedelta(hours=9))
TABLE = boto3.resource("dynamodb").Table(os.environ["POLICIES_TABLE"])


def _resp(status, body):
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json; charset=utf-8"},
        "body": json.dumps(body, ensure_ascii=False, default=str),
    }


def deadline_status(deadline, today: date, period=None) -> str:
    """신청 마감일로 모집 상태를 정한다 (policies 함수와 chat 함수가 같은 규칙을 쓴다).

    마감일이 없으면 신청 기간 설명(period)을 보고 상시 / 수시 공고(공고가 날 때마다 모집) / 안내(안내 문서)로 나눈다.
    """
    if not deadline:
        p = period or ""
        if "해당 없음" in p:
            return "안내"
        if "상시" not in p and ("공고" in p or "수시" in p):
            return "수시 공고"
        return "상시"
    d = date.fromisoformat(str(deadline))
    if d < today:
        return "마감"
    if (d - today).days <= 7:
        return "마감 임박"
    return "모집 중"


def handler(event, context):
    path = event.get("rawPath", "")
    today = datetime.now(KST).date()

    if path.endswith("/health"):
        try:
            count = TABLE.scan(Select="COUNT")["Count"]
            db = "ok"
        except Exception as e:  # 테이블 연결 실패도 그대로 보여준다
            count, db = None, f"error: {type(e).__name__}"
        return _resp(200, {
            "service": "seoul-youth-policy-chatbot",
            "status": "ok",
            "region": os.environ.get("AWS_REGION"),
            "time": datetime.now(KST).isoformat(timespec="seconds"),
            "policiesTable": db,
            "policyCount": count,
        })

    items = TABLE.scan().get("Items", [])
    for it in items:
        it["status"] = deadline_status(it.get("deadline"), today, it.get("period"))
    # 신청할 수 있는 것부터: 마감 임박 → 모집 중 → 상시 → 수시 공고 → 안내 → 마감
    order = {"마감 임박": 0, "모집 중": 1, "상시": 2, "수시 공고": 3, "안내": 4, "마감": 5}
    items.sort(key=lambda x: (order[x["status"]], x.get("category", ""), x.get("name", "")))
    return _resp(200, {"count": len(items), "policies": items})
