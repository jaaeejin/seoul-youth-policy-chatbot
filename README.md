# 서울 청년정책 안내 챗봇

서울에 사는 대학생·사회초년생이 청년 지원 정책을 물으면, 정부·서울시 공식 안내를 근거로 지원 대상·지원 내용·신청 방법을 답하고 원문 출처를 함께 보여주는 RAG 챗봇입니다.
한양대학교 클라우드 아키텍처 과제 (2022066453 이재진).

- 웹: https://d12hf7tom24ez0.cloudfront.net (주소 끝에 `#q=질문` 을 붙이면 바로 질문, `#policies` 는 공고 목록)
- API: https://r9qali8xcf.execute-api.ap-northeast-2.amazonaws.com

## 구조

```
[데이터 준비]
data/docs/*.md ──(deploy.sh가 업로드)──▶ S3 문서 버킷 raw/docs/
                                          │ S3 이벤트
                                          ▼
                     Lambda ingest: 항목 단위 분할(700자·100자 겹침)
                                    → Titan Text Embeddings V2 (1024차원)
                                    → S3 Vectors 인덱스 policy-chunks 적재
                                    → processed/chunks/{정책}.json · DynamoDB 정책 목록

[질문 답변]
CloudFront ─ S3(웹 화면, 비공개 · OAC)
    │
API Gateway (HTTP API, 초당 10건 · 순간 20건 제한)
    ├─ GET  /health · /policies ─ Lambda policies ─ DynamoDB 정책 목록
    ├─ POST /chat ──── Lambda chat: 개인정보 가림 → 질문 임베딩(Titan V2)
    │                    → S3 Vectors 검색(나이·대상·모집 중 필터 + 정책 이름·키워드 보조 검색)
    │                    → 거리 기준 근거 판단(없으면 모델 호출 없이 "찾지 못했어요")
    │                    → Nova Lite 근거 기반 답변 [번호] → 출처 카드 · 마감 공고 안내 → 익명 기록(TTL 90일)
    └─ POST /feedback ─ Lambda chat: 답변 평가(도움 됐어요 / 아니에요)를 기록에 붙임
```

| 폴더 | 내용 |
|---|---|
| `infra/template.yaml` | CloudFormation 템플릿 (S3, CloudFront, DynamoDB, IAM 역할 3개, Lambda 3개, API Gateway, S3 알림, 로그 그룹) |
| `backend/ingest` | 문서 처리 Lambda (`docparse.py`: 문서 읽기 · 분할, `app.py`: 임베딩 · 적재) |
| `backend/chat` | 질문 처리 Lambda (`rag.py`: 필터 · 근거 판단 · 프롬프트 · 출처 번호, `app.py`: Bedrock · S3 Vectors 호출) |
| `backend/policies` | `/health`, `/policies` Lambda |
| `frontend/index.html` | 채팅 화면 (질문 · 조건 · 답변 · 출처 카드 · 평가 · 공고 목록) |
| `data/docs/` | 정책 안내 문서 22건 (청년몽땅정보통 공식 안내 기준으로 정리, 문서마다 출처 URL · 확인일) |
| `scripts/` | `deploy.sh`(배포 · 문서 적재), `ask.py`(대표 질문 확인), `probe_search.py`(검색 거리 확인), `check_env.sh`, `destroy.sh` 등 |
| `tests/` | AWS 없이 도는 단위 테스트, 대표 질문 목록 `questions.json` |

## 정책 문서 형식

```markdown
---
policyId: seoul-youth-rent-2026        # 파일 이름과 같게
name: 서울시 청년월세 지원
agency: 서울특별시 주택실 주택정책관
category: 주거                          # 주거 · 금융 · 일자리 · 생활 · 안내
deadline: 2026-12-31                   # 비우면 상시/수시 공고
period: 2026.1.1~12.31 (…)
ageMin: 19
ageMax: 39
keywords: 자취, 원룸, 월세 부담        # 사용자가 쓰는 말 (임베딩에만 덧붙임)
targets: 학생, 취업준비생, 직장인
url: https://youth.seoul.go.kr/...      # 공고 원문
checkedAt: 2026-12-02
---
# 제목
## 지원 대상      ← 이 단위로 나눠 조각을 만든다
...
```

자료 이용: 청년몽땅정보통 안내 페이지에는 공공누리 표시가 없어 원문을 그대로 옮기지 않고, 대상·금액·기간·방법 같은 사실을 항목별로 다시 정리했다. 화면에는 늘 공고 원문 링크를 함께 보여 준다.

## 모델 (실습 규모라 저렴한 모델 사용)

| 용도 | 모델 | 호출 방법 |
|---|---|---|
| 임베딩 | Amazon Titan Text Embeddings V2 (1024차원) | `amazon.titan-embed-text-v2:0` — 서울 리전 직접 호출 |
| 답변 생성 | Amazon Nova Lite | `apac.amazon.nova-lite-v1:0` — 아시아 태평양 리전 안에서 처리, temperature 0 |

## 배포 (AWS CloudShell, 서울 리전)

```bash
git clone https://github.com/jaaeejin/seoul-youth-policy-chatbot.git
cd seoul-youth-policy-chatbot
bash scripts/deploy.sh                 # 스택 배포 → 문서 업로드 · 적재 대기 → 웹 업로드 → 동작 확인
python3 scripts/ask.py <API 주소>      # 대표 질문 13개 실행
```

근거 기준값은 `MAX_DISTANCE=0.75 bash scripts/deploy.sh` 처럼 바꿀 수 있다(기본 0.8).

## 정리

```bash
bash scripts/destroy.sh
```

## 테스트

```bash
python tests/test_logic.py
```

## 주차별 진행

- [x] 1주차: 서비스 기획 · 아키텍처 설계
- [x] 2주차: AWS 기본 환경 · 개발 환경 · 테스트 API 배포
- [x] 3주차: 정책 문서 22건 · 분할 · Titan V2 임베딩 · S3 Vectors 적재, Nova Lite 근거 기반 답변, 채팅 화면 배포
