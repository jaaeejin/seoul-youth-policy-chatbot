"""data/docs에 없는 정책을 정책 테이블과 벡터 인덱스에서 지운다 (2주차 예시 정책 정리 포함).

사용: python3 scripts/sync_policies.py <정책 테이블> <문서 폴더> <벡터 버킷> <인덱스> [리전]
"""
import pathlib
import re
import sys

import boto3


def doc_ids(folder):
    ids = set()
    for p in pathlib.Path(folder).glob("*.md"):
        m = re.search(r"^policyId:\s*(\S+)", p.read_text(encoding="utf-8"), re.M)
        if m:
            ids.add(m.group(1))
    return ids


def main():
    table_name, folder, vbucket, vindex = sys.argv[1:5]
    region = sys.argv[5] if len(sys.argv) > 5 else "ap-northeast-2"
    table = boto3.resource("dynamodb", region_name=region).Table(table_name)
    s3v = boto3.client("s3vectors", region_name=region)
    keep = doc_ids(folder)
    if not keep:
        # 문서 폴더가 비었거나 잘못된 경로면 정책 전체를 지우게 되므로 멈춘다
        sys.exit(f"{folder}에서 문서를 찾지 못해 정리를 멈춥니다.")
    items = table.scan(ProjectionExpression="policyId, chunkCount").get("Items", [])
    removed = []
    for it in items:
        pid = it["policyId"]
        if pid in keep:
            continue
        n = int(it.get("chunkCount", 0))
        if n:
            keys = [f"{pid}#{i:03d}" for i in range(n)]
            s3v.delete_vectors(vectorBucketName=vbucket, indexName=vindex, keys=keys)
        table.delete_item(Key={"policyId": pid})
        removed.append(pid)
    print(f"문서 {len(keep)}건 · 정리한 정책 {len(removed)}건 {removed if removed else ''}")


if __name__ == "__main__":
    main()
