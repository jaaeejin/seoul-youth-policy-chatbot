"""질문별 검색 거리 분포를 본다 (근거 기준값 MAX_DISTANCE를 정할 때 사용). CloudShell에서 실행.

사용: python3 scripts/probe_search.py [질문 ...]   질문을 안 주면 tests/questions.json 전체
출력: 질문마다 상위 5개 조각의 코사인 거리(작을수록 비슷함)와 조각 키
"""
import json
import pathlib
import sys

import boto3

REGION = "ap-northeast-2"
ACCOUNT = boto3.client("sts").get_caller_identity()["Account"]
bedrock = boto3.client("bedrock-runtime", region_name=REGION)
s3v = boto3.client("s3vectors", region_name=REGION)

qs = sys.argv[1:] or [q["question"] for q in json.loads(
    (pathlib.Path(__file__).parent.parent / "tests" / "questions.json").read_text(encoding="utf-8"))]
for q in qs:
    body = json.dumps({"inputText": q, "dimensions": 1024, "normalize": True})
    vec = json.loads(bedrock.invoke_model(modelId="amazon.titan-embed-text-v2:0", body=body)["body"].read())["embedding"]
    res = s3v.query_vectors(vectorBucketName=f"yp-chatbot-vectors-{ACCOUNT}", indexName="policy-chunks",
                            queryVector={"float32": vec}, topK=5, returnDistance=True)
    print(f"\n{q}")
    for v in res["vectors"]:
        print(f"  {v['distance']:.3f}  {v['key']}")
