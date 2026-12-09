"""AWS 없이 돌리는 단위 테스트: python tests/test_logic.py  (pytest로도 실행 가능)"""
import importlib.util
import json
import os
import sys
import types
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# boto3 · botocore 가짜 모듈 (네트워크 없이 import만 되게)
fake_boto3 = types.ModuleType("boto3")
fake_boto3.resource = lambda *a, **k: types.SimpleNamespace(Table=lambda name: None)
fake_boto3.client = lambda *a, **k: None
sys.modules["boto3"] = fake_boto3
fake_bc = types.ModuleType("botocore")
fake_bc_config = types.ModuleType("botocore.config")
fake_bc_config.Config = lambda **k: None
fake_bc_exc = types.ModuleType("botocore.exceptions")


class ClientError(Exception):
    def __init__(self, code="X"):
        self.response = {"Error": {"Code": code}}


fake_bc_exc.ClientError = ClientError
sys.modules.update({"botocore": fake_bc, "botocore.config": fake_bc_config, "botocore.exceptions": fake_bc_exc})
os.environ.update(POLICIES_TABLE="t", CHATLOGS_TABLE="t", EMBED_MODEL_ID="m", VECTOR_BUCKET="b", VECTOR_INDEX="i")


def load(folder, module="app"):
    path = ROOT / "backend" / folder
    sys.path.insert(0, str(path))
    spec = importlib.util.spec_from_file_location(f"{folder}_{module}", path / f"{module}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.path.remove(str(path))
    return mod


policies = load("policies")
rag = load("chat", "rag")
chat = load("chat")
docparse = load("ingest", "docparse")
DOCS = sorted((ROOT / "data" / "docs").glob("*.md"))


# ---------- 모집 상태 ----------
def test_deadline_status():
    today = date(2026, 12, 2)
    assert policies.deadline_status(None, today) == "상시"
    assert policies.deadline_status("2026-12-01", today) == "마감"
    assert policies.deadline_status("2026-12-09", today) == "마감 임박"
    assert policies.deadline_status("2026-12-10", today) == "모집 중"


def test_chat_uses_same_deadline_rule():
    today = date(2026, 12, 2)
    for d in [None, "2026-11-30", "2026-12-02", "2026-12-09", "2026-12-31"]:
        assert rag.deadline_status(d, today) == policies.deadline_status(d, today)


# ---------- 문서 읽기 · 분할 ----------
def test_all_docs_parse_and_chunk():
    assert len(DOCS) >= 15, "문서가 15건 이상 있어야 함"
    ids = set()
    for p in DOCS:
        meta, body = docparse.parse_doc(p.read_text(encoding="utf-8"))
        assert meta["policyId"] == p.stem, f"{p.name}: 파일 이름과 policyId가 다름"
        assert meta["policyId"] not in ids
        ids.add(meta["policyId"])
        assert meta["url"].startswith("https://")
        assert 0 <= meta["ageMin"] <= meta["ageMax"] <= 99
        assert set(meta["targets"]) <= {"학생", "취업준비생", "직장인"}
        if meta.get("deadline"):
            date.fromisoformat(meta["deadline"])
        chunks = docparse.make_chunks(meta, body)
        assert 1 <= len(chunks) <= 12
        for c in chunks:
            assert c["text"].startswith(f"[{meta['name']}]")
            assert len(c["text"]) <= docparse.MAX_CHARS + 80
            # 벡터 필터 메타데이터는 2KB 제한 (text는 필터에 안 쓰는 키)
            small = {"policyId": meta["policyId"], "category": meta["category"], "section": c["section"],
                     "ageMin": meta["ageMin"], "ageMax": meta["ageMax"], "targets": meta["targets"]}
            assert len(json.dumps(small, ensure_ascii=False).encode()) < 2048


def test_keywords_only_in_embedding_text():
    meta, body = docparse.parse_doc((ROOT / "data" / "docs" / "seoul-youth-rent-2026.md").read_text(encoding="utf-8"))
    assert "자취" in meta["keywords"]
    for c in docparse.make_chunks(meta, body):
        assert "관련 말: " in c["embedText"] and "자취" in c["embedText"]
        assert "관련 말" not in c["text"]


def test_long_section_is_cut_with_overlap():
    meta = {"policyId": "x-test", "name": "테스트"}
    body = "## 긴 항목\n" + "\n".join(f"{i:03d} " + "가" * 60 for i in range(30))
    chunks = docparse.make_chunks(meta, body)
    assert len(chunks) >= 3
    assert all(len(c["text"]) <= docparse.MAX_CHARS + 20 for c in chunks)
    # 앞 조각의 끝부분이 다음 조각 앞에 다시 나온다 (겹침)
    tail = chunks[0]["text"][-50:]
    assert tail in chunks[1]["text"]


def test_short_section_merges_into_previous():
    meta = {"policyId": "x-test", "name": "테스트"}
    body = "## 지원 내용\n" + "내용 " * 50 + "\n## 문의\n콜센터 120"
    chunks = docparse.make_chunks(meta, body)
    assert len(chunks) == 1 and "[문의]" in chunks[0]["text"]


def test_parse_doc_errors():
    for bad in ["내용만 있음", "---\nname: x\n---\n본문", "---\npolicyId: BAD ID\nname: a\nagency: b\ncategory: c\nurl: d\n---\n"]:
        try:
            docparse.parse_doc(bad)
        except ValueError:
            continue
        raise AssertionError(f"오류가 나야 함: {bad!r}")


def test_deadline_num():
    assert docparse.deadline_num(None) == 99991231
    assert docparse.deadline_num("2026-08-31") == 20260831


# ---------- 요청 검사 · 개인정보 ----------
def test_chat_rejects_bad_body():
    for body in ["[1]", '{"question": 123}', "{}", "not json", '{"question": "a", "filters": {"age": "abc"}}',
                 '{"question": "a", "filters": {"target": "군인"}}', '{"question": "a", "filters": {"openOnly": "yes"}}',
                 '{"question": "' + "가" * 501 + '"}']:
        assert chat.handler({"body": body, "rawPath": "/chat"}, None)["statusCode"] == 400, body


def test_feedback_rejects_bad_body():
    for body in ["{}", '{"logId": "x", "helpful": true}', '{"logId": "3f1c2c6e-0000-4000-8000-000000000000", "helpful": "yes"}']:
        assert chat.handler({"body": body, "rawPath": "/feedback"}, None)["statusCode"] == 400, body


def test_parse_request_ok():
    r = rag.parse_request({"question": "  월세  ", "filters": {"age": "27", "target": "직장인", "openOnly": True}})
    assert r == {"question": "월세", "age": 27, "target": "직장인", "openOnly": True}


def test_mask_pii():
    s = rag.mask_pii("내 번호 010-1234-5678, 01098765432, 주민번호 990101-1234567, a.b@c.com")
    assert "010" not in s and "990101" not in s and "@" not in s
    assert s.count("[전화번호]") == 2 and "[주민번호]" in s and "[이메일]" in s


# ---------- 검색 필터 · 근거 판단 ----------
def test_build_filter():
    assert rag.build_filter() is None
    assert rag.build_filter(target="학생") == {"targets": {"$eq": "학생"}}
    f = rag.build_filter(age=27, target="직장인", open_only=True, today=date(2026, 12, 2), policy_ids={"b", "a"})
    assert f == {"$and": [{"ageMin": {"$lte": 27}}, {"ageMax": {"$gte": 27}}, {"targets": {"$eq": "직장인"}},
                          {"deadlineNum": {"$gte": 20261202}}, {"policyId": {"$in": ["a", "b"]}}]}


def test_detect_category():
    assert rag.detect_category("지금 신청할 수 있는 주거 지원만 알려줘") == "주거"
    assert rag.detect_category("금융 지원 뭐 있어") == "금융"
    assert rag.detect_category("주거랑 일자리 지원") is None
    assert rag.detect_category("자취하는데 월세 지원") is None
    f = rag.build_filter(open_only=True, today=date(2026, 12, 2), category="주거")
    assert f == {"$and": [{"category": {"$eq": "주거"}}, {"deadlineNum": {"$gte": 20261202}}]}


def test_match_policy_names():
    ps = [{"policyId": "allow", "name": "서울시 청년수당"}, {"policyId": "rent", "name": "서울시 청년월세 지원"},
          {"policyId": "sesac", "name": "서울시 청년취업사관학교 (SeSAC)"}]
    assert rag.match_policy_names("청년수당 신청 언제야?", ps) == {"allow"}
    assert rag.match_policy_names("청년 월세 지원 조건", ps) == {"rent"}
    assert rag.match_policy_names("청년취업사관학교 캠퍼스", ps) == {"sesac"}
    assert rag.match_policy_names("자취하는데 돈 지원", ps) == set()


def test_status_without_deadline():
    today = date(2026, 12, 2)
    for mod in (policies, rag):
        assert mod.deadline_status(None, today, "상시") == "상시"
        assert mod.deadline_status(None, today, "상시 (서울주거포털 공고 확인)") == "상시"
        assert mod.deadline_status(None, today, "각 기관 모집공고에 따름") == "수시 공고"
        assert mod.deadline_status(None, today, "청년 1순위 수시 모집") == "수시 공고"
        assert mod.deadline_status(None, today, "해당 없음 (안내 문서)") == "안내"


def test_match_policy_keywords_and_merge():
    ps = [{"policyId": "allow", "keywords": ["취업 준비", "취준생", "미취업"]},
          {"policyId": "kuk", "keywords": ["취업 준비", "구직"]},
          {"policyId": "mind", "keywords": ["우울", "불안"]}]
    assert rag.match_policy_keywords("취업 준비 중인데 받을 수 있는 지원", ps) == {"allow", "kuk"}
    assert rag.match_policy_keywords("요즘 우울해서", ps) == {"mind"}
    assert rag.match_policy_keywords("날씨 어때", ps) == set()
    merged = rag.merge_results([{"key": "a"}, {"key": "b"}], [{"key": "b"}, {"key": "c"}])
    assert [r["key"] for r in merged] == ["a", "b", "c"]


def test_select_evidence():
    rs = [{"key": "a", "distance": 0.7}, {"key": "b", "distance": 0.3}, {"key": "c", "distance": 0.5}, {"key": "d"}]
    assert [r["key"] for r in rag.select_evidence(rs, 0.6)] == ["b", "c"]
    assert rag.select_evidence(rs, 0.1) == []
    # 3주차에 실제로 잰 거리: '우울해서 상담' 1등 0.784 + 비슷한 조각, '날씨' 1등 0.867
    mind = [{"key": "m0", "distance": 0.784}, {"key": "m2", "distance": 0.837}, {"key": "m1", "distance": 0.849},
            {"key": "x", "distance": 0.88}]
    assert [r["key"] for r in rag.select_evidence(mind, 0.8)] == ["m0", "m2", "m1"]
    many = [{"key": f"a{i}", "distance": 0.5 + i / 100, "metadata": {"policyId": "a"}} for i in range(5)] + \
           [{"key": "b0", "distance": 0.6, "metadata": {"policyId": "b"}}]
    assert [r["key"] for r in rag.select_evidence(many, 0.8)] == ["a0", "a1", "a2", "b0"]
    weather = [{"key": "w", "distance": 0.867}, {"key": "w2", "distance": 0.868}]
    assert rag.select_evidence(weather, 0.8) == []


# ---------- 프롬프트 · 출처 번호 ----------
def test_eligibility_added_for_condition_question():
    """4주차 오답 재현: 보증료 질문에서 지원 대상(#001, 0.7598)이 한 정책 3조각 제한에 밀려 빠졌다."""
    def ch(i, d, sec):
        return {"key": f"seoul-jeonse-guarantee-fee#{i:03d}", "distance": d,
                "metadata": {"policyId": "seoul-jeonse-guarantee-fee", "section": sec}}
    rs = [ch(2, 0.6133, "지원 내용"), ch(3, 0.7416, "신청 기간과 방법"), ch(4, 0.743, "제출서류"),
          ch(0, 0.7596, "한눈에 보기"), ch(1, 0.7598, "지원 대상")]
    ev = rag.select_evidence(rs, 0.8, keep=7)
    assert [e["key"][-3:] for e in ev] == ["002", "003", "004"]          # 고치기 전 근거: 지원 대상 없음
    q = "보증료 지원받으려면 보증금이 얼마 이하여야 해?"
    assert rag.needs_eligibility(q, ev) == "seoul-jeonse-guarantee-fee"
    assert rag.pick_eligibility(rs, "seoul-jeonse-guarantee-fee", 0.8)["key"].endswith("#001")
    assert rag.needs_eligibility("청년월세 신청은 어디서 해?", ev) is None   # 조건을 묻지 않으면 그대로
    assert rag.needs_eligibility(q, ev + [rs[4]]) is None                  # 이미 있으면 더하지 않음
    assert rag.pick_eligibility([ch(5, 0.7, "제외 대상")], "seoul-jeonse-guarantee-fee", 0.8) is None
    assert rag.pick_eligibility([ch(1, 0.85, "지원 대상")], "seoul-jeonse-guarantee-fee", 0.8) is None  # 거리 기준은 지킴
    assert "제한이 없다" in rag.SYSTEM_PROMPT


def test_build_prompt_marks_closed():
    ev = [{"metadata": {"policyId": "p1", "text": "[청년수당] 지원 대상\n만 19~34세"}}]
    by_id = {"p1": {"name": "서울시 청년수당", "agency": "서울시", "deadline": "2026-05-29", "period": "2026.5.27~5.29"}}
    p = rag.build_prompt("청년수당 받을 수 있어?", ev, by_id, date(2026, 12, 2), "만 27세")
    assert "[1] 정책: 서울시 청년수당" in p and "모집 상태: 마감" in p and "만 27세" in p and "[질문]" in p


def test_citations():
    a = "월세를 지원해요 [1]. 이사비도 있어요 [2, 3]. 잘못된 번호 [9]. 다시 [1]."
    assert rag.cited_numbers(a, 3) == [1, 2, 3]
    assert "[9]" not in rag.strip_bad_citations(a, 3)
    assert "[2, 3]" in rag.strip_bad_citations(a, 3)
    assert rag.strip_bad_citations("내용 [2, 7]", 3) == "내용 [2]"
    assert rag.is_not_found("등록된 공고에서 근거를 찾지 못했어요.")
    assert not rag.is_not_found("월세 지원이 있어요 [1]. " * 5)


def test_polish_answer():
    # 3주차 실제 답변에 나온 문장들
    a = ("- 나이: 21~24세 청년, 2023~2025년에 이미 선정된 사람은 신청할 수 없다.\n"
         "- 소득: 피부양자이면 부양자 건강보험료로 판단한다. [2]\n"
         "[서울시 희망두배 청년통장]은 저축한 금액만큼 적립해 주는 지원이에요 [3].\n"
         "온라인으로 신청할 수 있습니다.\n"
         "지원을 받을 수 있다면 좋겠어요.")
    out = rag.polish_answer(a)
    assert "신청할 수 없어요." in out and "판단해요. [2]" in out
    assert "서울시 희망두배 청년통장은" in out and "[3]" in out
    assert "신청할 수 있어요." in out
    assert "있다면" in out          # 문장 끝이 아니면 바꾸지 않음
    out2 = rag.polish_answer("**행복주택**\n소득 기준으로 '150% 이하'를 쓴다. 1인 가구는 68,641원 이하이에요. 공공임대주택이에요.")
    assert "**" not in out2 and "쓴다" not in out2 and "이하예요" in out2 and "공공임대주택이에요" in out2


def test_excerpt():
    t = "[서울시 청년월세 지원] 지원 대상\n- 나이: 만 19~39세\n- 거주: 서울\n[문의]\n콜센터"
    assert rag.excerpt(t) == "나이: 만 19~39세 · 거주: 서울 · 콜센터"
    assert rag.excerpt("[a] b\n" + "가" * 200).endswith("…")


def test_trim_to_sentence():
    cut = "국민취업지원제도는 상시 신청할 수 있어요 [1].\n서울시 청년수당은 지난 공고예요. 다"
    assert rag.trim_to_sentence(cut) == "국민취업지원제도는 상시 신청할 수 있어요 [1].\n서울시 청년수당은 지난 공고예요."
    assert rag.trim_to_sentence("짧은 답") == "짧은 답"


def test_closed_notice_added_once():
    srcs = [{"no": 1, "name": "서울시 청년수당", "status": "마감", "period": "2026.5.27~5.29"},
            {"no": 2, "name": "서울시 청년수당", "status": "마감", "period": "2026.5.27~5.29"},
            {"no": 3, "name": "국민취업지원제도", "status": "상시"}]
    out = rag.add_closed_notice("청년수당은 월 50만원이에요 [1].", srcs)
    assert out.count("지난 공고") == 1 and "2026.5.27~5.29" in out and "[1]" in out
    assert rag.add_closed_notice("지난 공고예요 [1].", srcs) == "지난 공고예요 [1]."
    assert rag.add_closed_notice("상시예요 [3].", srcs[2:]) == "상시예요 [3]."


def test_query_for_embedding_drops_pii_marks():
    q = rag.query_for_embedding(rag.mask_pii("자취 시작하는데 월세 지원 있어? 내 번호는 010-1234-5678"))
    assert q == "자취 시작하는데 월세 지원 있어?"
    assert rag.query_for_embedding("[전화번호]") == "[전화번호]"


# ---------- 배포 스크립트 ----------
def test_deploy_script_steps():
    """3주차 배포에서 문서 업로드 단계가 빠진 채 배포된 일을 다시 막는 검사."""
    sh = (ROOT / "scripts" / "deploy.sh").read_bytes()
    assert b"\r\n" not in sh, "deploy.sh는 LF 줄바꿈이어야 CloudShell에서 돈다"
    text = sh.decode("utf-8")
    for step in ["sync_policies.py", "raw/docs/", "wait_ingest.py", "show_answer.py", "create-invalidation", "--parameter-overrides MaxDistance="]:
        assert step in text, f"deploy.sh에 {step} 단계가 없음"
    import re as _re
    for script in set(_re.findall(r"scripts/(\w+\.(?:py|sh))", text)):
        assert (ROOT / "scripts" / script).exists(), f"없는 스크립트: {script}"


def test_docs_not_gitignored():
    """.gitignore의 docs/ 규칙이 data/docs까지 막아 CloudShell에 문서가 안 올라간 일을 다시 막는 검사."""
    import subprocess
    try:
        r = subprocess.run(["git", "check-ignore", "-q", "data/docs/seoul-youth-rent-2026.md"], cwd=ROOT)
    except FileNotFoundError:
        return  # git이 없는 환경이면 건너뜀
    assert r.returncode == 1, "data/docs가 .gitignore에 걸려 저장소에 안 올라감"


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
    print(f"ok ({len(tests)} tests, {len(DOCS)} docs)")
