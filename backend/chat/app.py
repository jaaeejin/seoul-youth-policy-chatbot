"""POST /chat, POST /feedback  (3주차: RAG)

/chat 흐름
  1. 요청 검사 → 질문의 주민등록번호·전화번호·이메일 형식을 가린다.
  2. 질문을 Titan Text Embeddings V2로 벡터로 바꾼다.
  3. S3 Vectors에서 비슷한 조각을 찾는다. 나이·대상·모집 중 조건과, 질문에 정책 이름이 있으면 그 정책으로 좁힌다.
  4. 거리가 기준(MAX_DISTANCE)보다 먼 조각은 버린다. 남은 조각이 없으면 모델을 부르지 않고 "근거를 찾지 못했다"고 답한다.
  5. Nova Lite에 조각만 근거로 답하게 하고, 답변의 [번호]를 출처 카드로 바꾼다.
  6. 가린 질문 · 쓴 조각 ID · 응답 시간 · 토큰 수를 익명 기록으로 남긴다(90일 뒤 TTL 삭제). 검색 조건은 저장하지 않는다.
/feedback: 답변 평가(도움 됐어요 / 아니에요)를 해당 기록에 붙인다.
"""
import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

import rag

KST = timezone(timedelta(hours=9))
RETRY = Config(retries={"max_attempts": 3, "mode": "adaptive"}, read_timeout=25)

ddb = boto3.resource("dynamodb")
POLICIES = ddb.Table(os.environ["POLICIES_TABLE"])
LOGS = ddb.Table(os.environ["CHATLOGS_TABLE"])
bedrock = boto3.client("bedrock-runtime", config=RETRY)
s3v = boto3.client("s3vectors", config=RETRY)

TTL_DAYS = int(os.environ.get("LOG_TTL_DAYS", "90"))
EMBED_MODEL_ID = os.environ.get("EMBED_MODEL_ID", "amazon.titan-embed-text-v2:0")
EMBED_DIMENSION = int(os.environ.get("EMBED_DIMENSION", "1024"))
CHAT_MODEL_ID = os.environ.get("CHAT_MODEL_ID", "apac.amazon.nova-lite-v1:0")
VECTOR_BUCKET = os.environ.get("VECTOR_BUCKET", "")
VECTOR_INDEX = os.environ.get("VECTOR_INDEX", "policy-chunks")
TOP_K = int(os.environ.get("TOP_K", "5"))
MAX_DISTANCE = float(os.environ.get("MAX_DISTANCE", "0.8"))
NOTICE = "최종 자격은 공고 원문과 담당 기관에서 확인하세요."

_cache = {"at": 0, "items": []}


def _resp(status, body):
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json; charset=utf-8"},
        "body": json.dumps(body, ensure_ascii=False, default=str),
    }


def load_policies():
    """정책 목록(20여 건)은 컨테이너에 5분 캐시한다."""
    if time.time() - _cache["at"] > 300:
        items, kwargs = [], {}
        while True:
            page = POLICIES.scan(**kwargs)
            items += page.get("Items", [])
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        _cache.update(at=time.time(), items=items)
    return _cache["items"]


def embed(text: str):
    res = bedrock.invoke_model(
        modelId=EMBED_MODEL_ID, contentType="application/json", accept="application/json",
        body=json.dumps({"inputText": text, "dimensions": EMBED_DIMENSION, "normalize": True}),
    )
    return json.loads(res["body"].read())["embedding"]


def search(vector, flt, top_k=None):
    kwargs = dict(vectorBucketName=VECTOR_BUCKET, indexName=VECTOR_INDEX, queryVector={"float32": vector},
                  topK=top_k or TOP_K, returnMetadata=True, returnDistance=True)
    if flt:
        kwargs["filter"] = flt
    return s3v.query_vectors(**kwargs).get("vectors", [])


def generate(user_message: str):
    res = bedrock.converse(
        modelId=CHAT_MODEL_ID,
        system=[{"text": rag.SYSTEM_PROMPT}],
        messages=[{"role": "user", "content": [{"text": user_message}]}],
        inferenceConfig={"maxTokens": 1500, "temperature": 0.0},
    )
    text = "".join(c.get("text", "") for c in res["output"]["message"]["content"]).strip()
    if res.get("stopReason") == "max_tokens":      # 길이 제한에 걸려 잘린 답변은 마지막 완성 문장까지만 쓴다
        text = rag.trim_to_sentence(text)
    usage = dict(res.get("usage", {}), stopReason=res.get("stopReason"))
    return text, usage


def source_card(no, ev, policies_by_id, today):
    meta = ev.get("metadata", {})
    p = policies_by_id.get(meta.get("policyId"), {})
    return {
        "no": no,
        "policyId": meta.get("policyId"),
        "name": p.get("name", meta.get("policyId")),
        "agency": p.get("agency"),
        "year": p.get("year"),
        "section": meta.get("section"),
        "excerpt": rag.excerpt(meta.get("text", "")),
        "deadline": p.get("deadline"),
        "period": p.get("period"),
        "status": rag.deadline_status(p.get("deadline"), today, p.get("period")),
        "url": p.get("url"),
        "applyUrl": p.get("applyUrl"),
        "distance": round(ev.get("distance", 0), 4),
    }


def chat(body):
    started = time.time()
    req = rag.parse_request(body)
    masked = rag.mask_pii(req["question"])
    today = datetime.now(KST).date()

    policies = load_policies()
    by_id = {p["policyId"]: p for p in policies}
    named = rag.match_policy_names(masked, policies)
    # "주거 지원만 알려줘"처럼 분야 이름을 그대로 말하면 그 분야 안에서 찾는다 (정책 이름이 있으면 이름이 우선)
    category = None if named else rag.detect_category(masked)
    flt = rag.build_filter(req["age"], req["target"], req["openOnly"], today, named or None, category)

    vector = embed(rag.query_for_embedding(masked))
    broad = bool(category or req["openOnly"])     # "주거 지원만", "지금 신청 가능한 것만" 같은 목록형 질문은 더 넓게 찾는다
    results = search(vector, flt, top_k=10 if broad else None)
    if (named or category) and not results:   # 이름 · 분야로 좁혔는데 아무것도 없으면 그 조건만 풀어 다시 찾는다
        flt = rag.build_filter(req["age"], req["target"], req["openOnly"], today)
        results = search(vector, flt)
    # 키워드 보조 검색: 질문에 정책의 '관련 말'(취준생, 우울 등)이 있으면 그 정책들 안에서 한 번 더 찾아 합친다.
    # 벡터 검색만으로는 상위 5개 밖으로 밀리는 정책(예: '취업 준비' 질문의 청년수당)을 놓치지 않기 위함
    kw_hits = set() if named else rag.match_policy_keywords(masked, policies)
    for pid in sorted(kw_hits):      # 정책마다 가장 가까운 조각 1개씩 (한데 묶어 찾으면 가까운 정책이 자리를 다 차지함)
        kw_flt = rag.build_filter(req["age"], req["target"], req["openOnly"], today, {pid})
        results = rag.merge_results(results, search(vector, kw_flt, top_k=1))
    evidence = rag.select_evidence(results, MAX_DISTANCE, keep=8 if broad else TOP_K + 2)
    # 자격 · 기준을 묻는데 1등 정책의 '지원 대상' 조각이 빠졌으면(한 정책 3조각 제한 등) 찾아서 더한다
    elig_pid = rag.needs_eligibility(masked, evidence)
    if elig_pid:
        extra = rag.pick_eligibility(results, elig_pid, MAX_DISTANCE) or rag.pick_eligibility(
            search(vector, rag.build_filter(policy_ids={elig_pid}), top_k=10), elig_pid, MAX_DISTANCE)
        if extra:
            evidence.append(extra)

    usage, cited = {}, []
    if not evidence:
        answer = rag.NOT_FOUND_FULL
        sources = []
    else:
        conditions = ", ".join(x for x in [
            f"만 {req['age']}세" if req["age"] else "",
            req["target"] or "",
            "모집 중인 공고만" if req["openOnly"] else "",
        ] if x)
        prompt = rag.build_prompt(masked, evidence, by_id, today, conditions)
        answer, usage = generate(prompt)
        answer = rag.polish_answer(rag.strip_bad_citations(answer, len(evidence)))
        cited = rag.cited_numbers(answer, len(evidence))
        if rag.is_not_found(answer):      # 모델이 근거 없음으로 판단한 경우도 같은 안내 문구로
            answer, sources = rag.NOT_FOUND_FULL, []
        else:
            # 답변에 붙은 번호의 조각만 출처로 보여 준다. 번호를 하나도 안 붙였으면 검색 상위 조각을 보여 준다
            nums = sorted(cited) or list(range(1, min(3, len(evidence)) + 1))
            sources = [source_card(n, evidence[n - 1], by_id, today) for n in nums]
            # 모델이 '지난 공고'라고 알리지 않아도, 마감된 공고를 근거로 썼으면 코드에서 반드시 덧붙인다
            answer = rag.add_closed_notice(answer, sources)

    latency_ms = int((time.time() - started) * 1000)
    log_id = str(uuid.uuid4())
    LOGS.put_item(Item={
        "logId": log_id,
        "question": masked,
        "retrieved": [{"key": r.get("key"), "distance": str(round(r.get("distance", 0), 4))} for r in results],
        "sourceIds": [s["policyId"] for s in sources],
        "answerChars": len(answer),
        "inputTokens": usage.get("inputTokens", 0),
        "outputTokens": usage.get("outputTokens", 0),
        "latencyMs": latency_ms,
        "createdAt": int(time.time()),
        "expiresAt": int(time.time()) + TTL_DAYS * 86400,
    })
    # notFound · sources는 CloudWatch 지표 필터(근거 없음 비율, 출처 수)가 읽는다
    print(json.dumps({"chat": {"logId": log_id, "retrieved": len(results), "evidence": len(evidence),
                               "notFound": 0 if sources else 1, "sources": len(sources),
                               "cited": cited, "named": sorted(named), "keywordHits": sorted(kw_hits), "latencyMs": latency_ms,
                               "usage": usage}}, ensure_ascii=False))

    return {
        "logId": log_id,
        "question": masked,
        "answer": answer,
        "sources": sources,
        "retrieved": len(results),
        "usedChunks": len(evidence),
        "notice": NOTICE,
        "model": CHAT_MODEL_ID if evidence else None,
        "latencyMs": latency_ms,
    }


def feedback(body):
    if not isinstance(body, dict) or not isinstance(body.get("logId"), str) or not isinstance(body.get("helpful"), bool):
        raise rag.BadRequest('{"logId": "...", "helpful": true} 형식으로 보내 주세요.')
    try:
        uuid.UUID(body["logId"])
    except ValueError:
        raise rag.BadRequest("logId 형식이 아니에요.")
    try:
        LOGS.update_item(
            Key={"logId": body["logId"]},
            UpdateExpression="SET feedback = :f, feedbackAt = :t",
            ConditionExpression="attribute_exists(logId)",       # 없는 기록을 새로 만들지 않는다
            ExpressionAttributeValues={":f": "helpful" if body["helpful"] else "not_helpful", ":t": int(time.time())},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return _resp(404, {"error": "해당 답변 기록을 찾지 못했어요."})
        raise
    return _resp(200, {"ok": True})


def handler(event, context):
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _resp(400, {"error": "JSON 형식이 아니에요."})
    path = event.get("rawPath", "")
    try:
        if path.endswith("/feedback"):
            return feedback(body)
        return _resp(200, chat(body))
    except rag.BadRequest as e:
        return _resp(400, {"error": str(e)})
    except ClientError as e:
        code = e.response["Error"]["Code"]
        print(json.dumps({"error": code, "message": str(e)}, ensure_ascii=False))
        if code in ("ThrottlingException", "TooManyRequestsException", "ServiceQuotaExceededException"):
            return _resp(503, {"error": "요청이 몰려 답변을 만들지 못했어요. 잠시 뒤 다시 질문해 주세요."})
        return _resp(502, {"error": "답변을 만드는 중 오류가 났어요. 잠시 뒤 다시 질문해 주세요."})
