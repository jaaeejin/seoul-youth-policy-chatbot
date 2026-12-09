"""4주차 운영 점검용 트래픽: 평가 질문 · 반복 질문 · 잘못된 요청 · 동시 요청을 API에 보내고 결과를 JSON으로 남긴다.

사용: python scripts/traffic_test.py <API 주소> <결과 JSON 경로> [단계 ...]
단계: eval(평가 질문 35개) repeat(같은 질문 3번) errors(잘못된 요청) burst(동시 요청) feedback(평가 기록)
단계를 안 주면 전부 차례로 돈다. CloudWatch에서 시간대를 찾기 쉽게 단계마다 시작 · 끝 시각을 적는다.
"""
import concurrent.futures as cf
import json
import pathlib
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta

API = sys.argv[1].rstrip("/")
OUT = pathlib.Path(sys.argv[2])
STEPS = sys.argv[3:] or ["eval", "repeat", "errors", "burst", "feedback"]
ROOT = pathlib.Path(__file__).parent.parent
KST = timezone(timedelta(hours=9))


def now():
    return datetime.now(KST).isoformat(timespec="seconds")


def call(method, path, body=None, raw=None, timeout=40):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(API + path, data=data, method=method, headers={"content-type": "application/json"})
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, text = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read()
    except Exception as e:  # 시간 초과 등
        return {"status": 0, "error": type(e).__name__, "clientMs": int((time.time() - t) * 1000)}
    try:
        j = json.loads(text or b"{}")
    except json.JSONDecodeError:
        j = {"raw": text[:200].decode(errors="replace")}
    j["status"] = status
    j["clientMs"] = int((time.time() - t) * 1000)
    return j


def grade(item, r):
    ids = [s["policyId"] for s in r.get("sources", [])]
    ans = r.get("answer", "")
    if not item["expect"]:
        ok = not ids and not any(f in ans for f in item.get("forbid", []))
        return {"kind": "범위 밖", "retrievalOk": ok, "factsOk": ok, "closedOk": None, "sourceIds": ids}
    hit = any(e in ids for e in item["expect"])
    facts = all(f in ans for f in item["facts"]) if item["facts"] else None
    closed = ("지난 공고" in ans) if item.get("closed") else None
    return {"kind": "근거 있음", "retrievalOk": hit, "factsOk": facts, "closedOk": closed, "sourceIds": ids}


res = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
evalset = json.loads((ROOT / "tests" / "eval_set.json").read_text(encoding="utf-8"))

if "eval" in STEPS:
    rows, start = [], now()
    for item in evalset:
        body = {"question": item["question"], **({"filters": item["filters"]} if "filters" in item else {})}
        r = call("POST", "/chat", body)
        g = grade(item, r)
        rows.append({**item, **g, "status": r["status"], "answer": r.get("answer", r.get("error")),
                     "latencyMs": r.get("latencyMs"), "clientMs": r["clientMs"], "logId": r.get("logId"),
                     "usedChunks": r.get("usedChunks"), "retrieved": r.get("retrieved"),
                     "sources": [{k: s[k] for k in ("no", "policyId", "name", "section", "status", "distance")} for s in r.get("sources", [])]})
        print(f"{item['id']} {r['status']} {r['clientMs']}ms 검색={g['retrievalOk']} 사실={g['factsOk']} 지난공고={g['closedOk']} {g['sourceIds']}")
        time.sleep(1.5)
    res["eval"] = {"start": start, "end": now(), "rows": rows}

if "repeat" in STEPS:
    rows, start = [], now()
    for q in ["자취 시작하는데 월세 지원 있어?", "취업 준비 중인데 받을 수 있는 지원 알려줘", "적금처럼 돈 모으는 청년 지원 있어?"]:
        for i in range(3):
            r = call("POST", "/chat", {"question": q})
            rows.append({"question": q, "try": i + 1, "status": r["status"], "answer": r.get("answer"),
                         "sourceIds": [s["policyId"] for s in r.get("sources", [])], "latencyMs": r.get("latencyMs"), "clientMs": r["clientMs"]})
            print("반복", i + 1, r["status"], r["clientMs"], rows[-1]["sourceIds"])
            time.sleep(1)
    res["repeat"] = {"start": start, "end": now(), "rows": rows}

if "errors" in STEPS:
    cases = [
        ("JSON이 아닌 본문", "POST", "/chat", None, b"question=hi"),
        ("question 없음", "POST", "/chat", {"q": "월세"}, None),
        ("빈 질문", "POST", "/chat", {"question": "   "}, None),
        ("501자 질문", "POST", "/chat", {"question": "월세" * 251}, None),
        ("나이 200", "POST", "/chat", {"question": "월세 지원", "filters": {"age": 200}}, None),
        ("없는 대상", "POST", "/chat", {"question": "월세 지원", "filters": {"target": "주부"}}, None),
        ("없는 경로", "GET", "/admin", None, None),
        ("허용 안 된 메서드", "DELETE", "/chat", None, None),
        ("평가: logId 형식 아님", "POST", "/feedback", {"logId": "abc", "helpful": True}, None),
        ("평가: 없는 기록", "POST", "/feedback", {"logId": "00000000-0000-4000-8000-000000000000", "helpful": True}, None),
        ("개인정보가 든 질문", "POST", "/chat", {"question": "제 번호 010-1234-5678인데 청년수당 받을 수 있어요?"}, None),
    ]
    rows, start = [], now()
    for name, m, p, b, raw in cases:
        r = call(m, p, b, raw)
        rows.append({"case": name, "method": m, "path": p, "status": r["status"],
                     "message": r.get("error") or r.get("message") or (r.get("answer") or "")[:80],
                     "maskedQuestion": r.get("question"), "clientMs": r["clientMs"]})
        print(name, r["status"], rows[-1]["message"])
        time.sleep(0.5)
    res["errors"] = {"start": start, "end": now(), "rows": rows}

if "burst" in STEPS:
    # API 게이트웨이 기본 제한(초당 10, 순간 20)을 넘는 동시 요청을 보내 429 · 지연이 어떻게 나오는지 본다
    out = {}
    for label, path, n, body in [("health 동시 40", "/health", 40, None), ("chat 동시 25", "/chat", 25, {"question": "월세 지원 알려줘"})]:
        start = now()
        with cf.ThreadPoolExecutor(max_workers=n) as ex:
            rs = list(ex.map(lambda _: call("POST" if body else "GET", path, body, timeout=60), range(n)))
        codes = {}
        for r in rs:
            codes[str(r["status"])] = codes.get(str(r["status"]), 0) + 1
        ok = sorted(r["clientMs"] for r in rs if r["status"] == 200)
        out[label] = {"start": start, "end": now(), "codes": codes, "okMs": ok,
                      "errors": [r.get("error") or r.get("message") for r in rs if r["status"] != 200][:5]}
        print(label, codes, ok[:3], ok[-3:])
        time.sleep(5)
    res["burst"] = out

if "feedback" in STEPS and "eval" in res:
    rows = []
    for row in res["eval"]["rows"]:
        if not row.get("logId"):
            continue
        good = bool(row["retrievalOk"]) and row["factsOk"] is not False and row["closedOk"] is not False
        r = call("POST", "/feedback", {"logId": row["logId"], "helpful": good})
        rows.append({"id": row["id"], "helpful": good, "status": r["status"]})
    res["feedback"] = {"time": now(), "rows": rows}
    print("평가 기록", len(rows), sum(r["helpful"] for r in rows))

OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
print("saved", OUT)
