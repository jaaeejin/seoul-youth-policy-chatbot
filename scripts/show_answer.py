"""/chat 응답(JSON)을 사람이 읽기 좋게 보여 준다.  curl ... | python3 scripts/show_answer.py"""
import json
import sys

raw = sys.stdin.read()
try:
    j = json.loads(raw)
except json.JSONDecodeError:
    print(raw)
    sys.exit(0)
if "error" in j:
    print("오류:", j["error"])
    sys.exit(0)
print("질문 :", j["question"])
print("답변 :", j["answer"])
print(f"검색 {j['retrieved']}개 → 근거 {j['usedChunks']}개 · 모델 {j.get('model')} · {j['latencyMs']}ms")
for s in j["sources"]:
    print(f"  [{s['no']}] {s['name']} · {s['section']} · {s['status']} ({s.get('period') or '상시'}) · 거리 {s['distance']}")
