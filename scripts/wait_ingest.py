"""문서 처리 Lambda가 모든 문서를 적재할 때까지 기다리고 결과를 표로 보여 준다.

사용: python3 scripts/wait_ingest.py <정책 테이블> <문서 폴더> <시작 시각(KST ISO)> [리전]
"""
import pathlib
import re
import sys
import time

import boto3


def main():
    table_name, folder, started = sys.argv[1:4]
    region = sys.argv[4] if len(sys.argv) > 4 else "ap-northeast-2"
    table = boto3.resource("dynamodb", region_name=region).Table(table_name)
    ids = sorted(re.search(r"^policyId:\s*(\S+)", p.read_text(encoding="utf-8"), re.M).group(1)
                 for p in pathlib.Path(folder).glob("*.md"))
    deadline = time.time() + 300
    while True:
        items = {it["policyId"]: it for it in table.scan().get("Items", [])}
        done = [i for i in ids if items.get(i, {}).get("ingestedAt", "") >= started]
        print(f"\r적재 완료 {len(done)}/{len(ids)}", end="", flush=True)
        if len(done) == len(ids) or time.time() > deadline:
            break
        time.sleep(5)
    print()
    total = 0
    for i in ids:
        it = items.get(i, {})
        n = int(it.get("chunkCount", 0))
        total += n
        mark = "OK " if i in done else "-- "
        print(f"  {mark}{i:<32} 조각 {n:>2}  {it.get('name', '')}")
    print(f"문서 {len(done)}/{len(ids)}건 · 조각(벡터) {total}개")
    if len(done) != len(ids):
        print("적재가 끝나지 않은 문서가 있어요. CloudWatch 로그 /aws/lambda/yp-chatbot-dev-ingest 를 확인하세요.")
        sys.exit(1)


if __name__ == "__main__":
    main()
