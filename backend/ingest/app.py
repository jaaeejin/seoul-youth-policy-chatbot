"""문서 처리 Lambda (3주차)

S3 문서 버킷 raw/docs/*.md 에 정책 문서가 올라오면 실행된다.
  1. 문서를 읽어 메타데이터와 본문을 나눈다.
  2. '## 항목' 단위로 나누고, 긴 항목은 700자 이하(앞뒤 100자 겹침)로 자른다.
  3. 조각마다 Titan Text Embeddings V2로 1024차원 벡터를 만든다.
  4. S3 Vectors 인덱스에 벡터 + 메타데이터를 넣는다. 같은 정책의 이전 조각 중 남는 것은 지운다.
  5. 조각 결과를 processed/chunks/{policyId}.json 으로 남기고, DynamoDB 정책 목록을 갱신한다.
"""
import json
import os
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

import boto3
from botocore.config import Config

from docparse import deadline_num, make_chunks, parse_doc

KST = timezone(timedelta(hours=9))
RETRY = Config(retries={"max_attempts": 6, "mode": "adaptive"})

s3 = boto3.client("s3")
bedrock = boto3.client("bedrock-runtime", config=RETRY)
s3v = boto3.client("s3vectors", config=RETRY)
POLICIES = boto3.resource("dynamodb").Table(os.environ["POLICIES_TABLE"])

EMBED_MODEL_ID = os.environ["EMBED_MODEL_ID"]
EMBED_DIMENSION = int(os.environ.get("EMBED_DIMENSION", "1024"))
VECTOR_BUCKET = os.environ["VECTOR_BUCKET"]
VECTOR_INDEX = os.environ["VECTOR_INDEX"]


def embed(text: str):
    res = bedrock.invoke_model(
        modelId=EMBED_MODEL_ID,
        contentType="application/json",
        accept="application/json",
        body=json.dumps({"inputText": text, "dimensions": EMBED_DIMENSION, "normalize": True}),
    )
    vec = json.loads(res["body"].read())["embedding"]
    if len(vec) != EMBED_DIMENSION:
        raise RuntimeError(f"임베딩 차원 {len(vec)} ≠ {EMBED_DIMENSION}")
    return vec


def ingest_object(bucket: str, key: str):
    started = time.time()
    raw = s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf-8")
    meta, body = parse_doc(raw)
    chunks = make_chunks(meta, body)
    pid = meta["policyId"]

    vectors = []
    for c in chunks:
        vectors.append({
            "key": c["key"],
            "data": {"float32": embed(c["embedText"])},
            # 필터에 쓰는 값은 작게(인덱스 필터 메타데이터 2KB 제한), 원문은 필터에 안 쓰는 text 키로
            "metadata": {
                "policyId": pid,
                "category": meta["category"],
                "section": c["section"],
                "chunkNo": c["chunkNo"],
                "ageMin": meta["ageMin"],
                "ageMax": meta["ageMax"],
                "targets": meta["targets"],
                "deadlineNum": deadline_num(meta.get("deadline")),
                "text": c["text"],
            },
        })
    for i in range(0, len(vectors), 100):            # PutVectors는 한 번에 최대 500개
        s3v.put_vectors(vectorBucketName=VECTOR_BUCKET, indexName=VECTOR_INDEX, vectors=vectors[i:i + 100])

    # 문서를 고쳐 조각 수가 줄었으면 이전 조각 중 남는 것을 지운다
    old = POLICIES.get_item(Key={"policyId": pid}).get("Item") or {}
    old_count = int(old.get("chunkCount", 0))
    stale = [f"{pid}#{n:03d}" for n in range(len(chunks), old_count)]
    if stale:
        s3v.delete_vectors(vectorBucketName=VECTOR_BUCKET, indexName=VECTOR_INDEX, keys=stale)

    s3.put_object(
        Bucket=bucket,
        Key=f"processed/chunks/{pid}.json",
        Body=json.dumps({"meta": meta, "source": key, "chunks": chunks}, ensure_ascii=False, indent=1).encode("utf-8"),
        ContentType="application/json; charset=utf-8",
    )

    item = {k: v for k, v in meta.items() if v not in (None, "", [])}
    item.update({
        "chunkCount": len(chunks),
        "sourceKey": key,
        "ingestedAt": datetime.now(KST).isoformat(timespec="seconds"),
    })
    POLICIES.put_item(Item=item)

    result = {"policyId": pid, "chunks": len(chunks), "removed": len(stale), "ms": int((time.time() - started) * 1000)}
    print(json.dumps({"ingested": result}, ensure_ascii=False))
    return result


def handler(event, context):
    results = []
    for rec in event.get("Records", []):
        bucket = rec["s3"]["bucket"]["name"]
        key = urllib.parse.unquote_plus(rec["s3"]["object"]["key"])
        if not key.endswith(".md"):
            continue
        results.append(ingest_object(bucket, key))
    return {"results": results}
