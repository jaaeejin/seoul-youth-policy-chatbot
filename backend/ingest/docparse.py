"""정책 문서(.md) 읽기와 분할. AWS 없이 도는 순수 함수만 둔다 (단위 테스트 대상).

문서 형식
  ---
  policyId: seoul-youth-rent-2026
  name: 서울시 청년월세 지원
  ...            (key: value 한 줄씩, 목록은 쉼표로 구분)
  ---
  # 제목
  ## 항목 제목      ← 이 단위로 나눈다
  본문
"""
import re

LIST_KEYS = {"targets", "aliases", "keywords"}
INT_KEYS = {"year", "ageMin", "ageMax"}
REQUIRED = ("policyId", "name", "agency", "category", "url")

MAX_CHARS = 700      # 조각 하나의 최대 글자 수 (1주차 기획: 500~800자)
OVERLAP = 100        # 긴 항목을 자를 때 앞 조각과 겹치는 글자 수
MIN_CHARS = 120      # 이보다 짧은 항목은 앞 조각에 붙인다 (예: 문의)


def parse_doc(raw: str):
    """front matter(메타데이터)와 본문을 나눈다."""
    raw = raw.replace("\r\n", "\n").lstrip("﻿")
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", raw, re.S)
    if not m:
        raise ValueError("문서 맨 앞에 --- 로 감싼 메타데이터가 없어요.")
    meta = {}
    for line in m.group(1).split("\n"):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise ValueError(f"메타데이터 줄 형식 오류: {line!r}")
        key, value = key.strip(), value.strip()
        if key in LIST_KEYS:
            meta[key] = [v.strip() for v in value.split(",") if v.strip()]
        elif key in INT_KEYS:
            meta[key] = int(value) if value else None
        else:
            meta[key] = value or None
    missing = [k for k in REQUIRED if not meta.get(k)]
    if missing:
        raise ValueError(f"필수 메타데이터 없음: {', '.join(missing)}")
    if not re.fullmatch(r"[a-z0-9-]{3,64}", meta["policyId"]):
        raise ValueError("policyId는 영문 소문자·숫자·하이픈 3~64자")
    meta.setdefault("ageMin", 0)
    meta.setdefault("ageMax", 99)
    meta["ageMin"] = 0 if meta["ageMin"] is None else meta["ageMin"]
    meta["ageMax"] = 99 if meta["ageMax"] is None else meta["ageMax"]
    meta.setdefault("targets", ["학생", "취업준비생", "직장인"])
    return meta, m.group(2).strip()


def split_sections(body: str):
    """'## 제목' 기준으로 (제목, 본문) 목록을 만든다. '# 제목'은 버린다."""
    sections, title, buf = [], None, []
    for line in body.split("\n"):
        if line.startswith("## "):
            if title is not None or any(x.strip() for x in buf):
                sections.append((title or "개요", "\n".join(buf).strip()))
            title, buf = line[3:].strip(), []
        elif line.startswith("# "):
            continue
        else:
            buf.append(line)
    if title is not None or any(x.strip() for x in buf):
        sections.append((title or "개요", "\n".join(buf).strip()))
    return [(t, b) for t, b in sections if b]


def _cut(text: str, max_chars: int, overlap: int):
    """긴 본문을 줄 경계에서 max_chars 이하로 자르고, 앞 조각 끝 overlap자를 다음 조각 앞에 붙인다."""
    lines, pieces, cur = text.split("\n"), [], ""
    for line in lines:
        while len(line) > max_chars:          # 한 줄이 너무 길면 강제로 자른다
            head, line = line[:max_chars], line[max_chars - overlap:]
            if cur:
                pieces.append(cur)
                cur = ""
            pieces.append(head)
        cand = f"{cur}\n{line}" if cur else line
        if len(cand) > max_chars and cur:
            pieces.append(cur)
            tail = cur[-overlap:]
            cur = f"{tail}\n{line}"
        else:
            cur = cand
    if cur.strip():
        pieces.append(cur)
    return pieces


def make_chunks(meta: dict, body: str, max_chars=MAX_CHARS, overlap=OVERLAP, min_chars=MIN_CHARS):
    """항목 단위로 조각을 만든다. 조각 앞에 [정책명] 항목명을 붙여 검색 때 문맥을 잃지 않게 한다."""
    merged = []
    for title, text in split_sections(body):
        if merged and len(text) < min_chars and len(merged[-1][1]) + len(text) < max_chars:
            prev_title, prev_text = merged[-1]
            merged[-1] = (f"{prev_title} · {title}", f"{prev_text}\n[{title}]\n{text}")
        else:
            merged.append((title, text))

    # 임베딩에만 '관련 말'(사용자가 실제로 쓰는 말: 자취, 우울 등)을 덧붙인다.
    # 공고문 말투와 질문 말투가 달라 검색 거리가 멀어지는 것을 줄이기 위함. 화면 · 모델에는 원문만 쓴다
    kw = ", ".join(meta.get("keywords") or [])
    chunks = []
    for title, text in merged:
        for piece in _cut(text, max_chars, overlap):
            n = len(chunks)
            text_out = f"[{meta['name']}] {title}\n{piece.strip()}"
            chunks.append({
                "key": f"{meta['policyId']}#{n:03d}",
                "chunkNo": n,
                "section": title,
                "text": text_out,
                "embedText": f"{text_out}\n관련 말: {kw}" if kw else text_out,
            })
    return chunks


def deadline_num(deadline) -> int:
    """마감일을 숫자(YYYYMMDD)로. 상시(마감일 없음)는 99991231 → '모집 중만 보기' 필터에 남는다."""
    if not deadline:
        return 99991231
    return int(str(deadline).replace("-", ""))
