"""대표 질문을 API에 보내 답변 · 근거 · 거리를 확인한다 (근거 기준값 조정, 보고서 캡처용).

사용: python3 scripts/ask.py <API 주소> [질문 ...]   질문을 안 주면 tests/questions.json의 대표 질문 전체
"""
import json
import pathlib
import sys
import urllib.request

api = sys.argv[1].rstrip("/")
qs = sys.argv[2:]
if not qs:
    qs = json.loads((pathlib.Path(__file__).parent.parent / "tests" / "questions.json").read_text(encoding="utf-8"))
for q in qs:
    body = q if isinstance(q, dict) else {"question": q}
    req = urllib.request.Request(api + "/chat", data=json.dumps(body).encode(), headers={"content-type": "application/json"})
    try:
        j = json.loads(urllib.request.urlopen(req, timeout=40).read())
    except urllib.error.HTTPError as e:
        j = json.loads(e.read() or b"{}")
    print("=" * 70)
    print("Q:", body["question"], body.get("filters", ""))
    if "error" in j:
        print("오류:", j["error"])
        continue
    print("A:", j["answer"])
    print(f"   검색 {j['retrieved']} · 근거 {j['usedChunks']} · {j['latencyMs']}ms")
    for s in j["sources"]:
        print(f"   [{s['no']}] {s['name']} / {s['section']} / {s['status']} / 거리 {s['distance']}")
