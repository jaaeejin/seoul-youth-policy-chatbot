#!/usr/bin/env bash
# AWS CloudShell(서울 리전)에서 실행:
#   git clone https://github.com/jaaeejin/seoul-youth-policy-chatbot.git
#   cd seoul-youth-policy-chatbot && bash scripts/deploy.sh
set -euo pipefail
# CloudShell 기본 로캘에서 한글 출력 · 파일 읽기가 깨지지 않게 UTF-8로 맞춘다
# (템플릿 Description은 이 설정으로도 ??로 저장돼서 영어로 둔다)
export AWS_CLI_FILE_ENCODING=UTF-8 LANG=C.UTF-8 LC_ALL=C.UTF-8 PYTHONUTF8=1

REGION="${AWS_REGION:-ap-northeast-2}"
PROJECT="yp-chatbot"
STAGE="dev"
STACK="${PROJECT}-${STAGE}"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
ARTIFACTS="${PROJECT}-artifacts-${ACCOUNT}-${REGION}"

cd "$(dirname "$0")/.."

echo "== 1. 배포 파일 버킷 준비: ${ARTIFACTS}"
if ! aws s3api head-bucket --bucket "$ARTIFACTS" >/dev/null 2>&1; then
  aws s3api create-bucket --bucket "$ARTIFACTS" --region "$REGION" \
    --create-bucket-configuration LocationConstraint="$REGION" >/dev/null
  aws s3api put-public-access-block --bucket "$ARTIFACTS" \
    --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
fi

echo "== 2. Lambda 코드 패키징"
aws cloudformation package --region "$REGION" \
  --template-file infra/template.yaml \
  --s3-bucket "$ARTIFACTS" --s3-prefix lambda \
  --output-template-file /tmp/packaged.yaml >/dev/null

echo "== 3. CloudFormation 배포: ${STACK} (CloudFront 생성에 몇 분 걸림)"
aws cloudformation deploy --region "$REGION" \
  --template-file /tmp/packaged.yaml --stack-name "$STACK" \
  --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset \
  --parameter-overrides MaxDistance="${MAX_DISTANCE:-0.8}" \
  --tags Project="$PROJECT" Stage="$STAGE" Course=cloud-architecture
# ↑ deploy는 기존 스택의 파라미터를 이전 값 그대로 쓰므로(템플릿 기본값을 바꿔도 반영 안 됨) 조정값은 매번 넘긴다

out() { aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
API_URL="$(out ApiUrl)"; WEB_URL="$(out WebUrl)"; WEB_BUCKET="$(out WebBucketName)"
DIST_ID="$(out DistributionId)"; DOCS_BUCKET="$(out DocsBucketName)"; TABLE="$(out PoliciesTableName)"

echo "== 4. 문서 버킷 폴더(raw/ · processed/) 만들기"
aws s3api put-object --bucket "$DOCS_BUCKET" --key raw/ >/dev/null
aws s3api put-object --bucket "$DOCS_BUCKET" --key processed/ >/dev/null

echo "== 5. 벡터 저장소(S3 Vectors) 인덱스 확인 (Titan V2, 1024차원)"
VBUCKET="${PROJECT}-vectors-${ACCOUNT}"
VINDEX="policy-chunks"
DIM=1024   # Titan Text Embeddings V2 (template.yaml의 EmbedDimension과 같게)
if ! aws s3vectors get-vector-bucket --vector-bucket-name "$VBUCKET" --region "$REGION" >/dev/null 2>&1; then
  aws s3vectors create-vector-bucket --vector-bucket-name "$VBUCKET" --region "$REGION" >/dev/null
fi
CUR_DIM="$(aws s3vectors get-index --vector-bucket-name "$VBUCKET" --index-name "$VINDEX" --region "$REGION" \
  --query 'index.dimension' --output text 2>/dev/null || echo none)"
if [ "$CUR_DIM" != "$DIM" ]; then
  if [ "$CUR_DIM" != "none" ]; then
    # 차원은 바꿀 수 없어서 다시 만든다. 다시 적재하면 되는 단계(3주차 전)에서만 쓴다
    echo "인덱스 차원 ${CUR_DIM} → ${DIM}: 인덱스를 다시 만듦"
    aws s3vectors delete-index --vector-bucket-name "$VBUCKET" --index-name "$VINDEX" --region "$REGION"
  fi
  # 코사인 거리. 원문 조각은 검색 필터에 쓰지 않는 메타데이터로 둔다
  aws s3vectors create-index --vector-bucket-name "$VBUCKET" --index-name "$VINDEX" \
    --data-type float32 --dimension "$DIM" --distance-metric cosine \
    --metadata-configuration '{"nonFilterableMetadataKeys":["text"]}' --region "$REGION" >/dev/null
fi
aws s3vectors get-index --vector-bucket-name "$VBUCKET" --index-name "$VINDEX" --region "$REGION" \
  --query 'index.{index:indexName,dimension:dimension,metric:distanceMetric}' --output text

echo "== 5-1. 정책 문서 올리기 → s3://${DOCS_BUCKET}/raw/docs/ (올라가면 문서 처리 Lambda가 자동 실행)"
STARTED="$(TZ=Asia/Seoul date +%Y-%m-%dT%H:%M:%S)"
# 문서에서 빠진 정책(2주차 예시 포함)을 정책 목록 · 벡터 인덱스에서 정리
python3 scripts/sync_policies.py "$TABLE" data/docs "$VBUCKET" "$VINDEX" "$REGION"
aws s3 cp data/docs/ "s3://${DOCS_BUCKET}/raw/docs/" --recursive --exclude "*" --include "*.md" \
  --content-type "text/markdown; charset=utf-8" >/dev/null
python3 scripts/wait_ingest.py "$TABLE" data/docs "$STARTED" "$REGION"

echo "== 6. 웹 화면 올리기 → ${WEB_BUCKET}"
printf 'window.APP_CONFIG = { apiUrl: "%s" };\n' "$API_URL" > /tmp/config.js
aws s3 cp frontend/index.html "s3://${WEB_BUCKET}/index.html" --content-type "text/html; charset=utf-8" >/dev/null
aws s3 cp /tmp/config.js "s3://${WEB_BUCKET}/config.js" --content-type "application/javascript" --cache-control "no-cache" >/dev/null
aws cloudfront create-invalidation --distribution-id "$DIST_ID" --paths "/*" >/dev/null

echo
echo "API  : ${API_URL}"
echo "WEB  : ${WEB_URL}"
echo
echo "== 7. 동작 확인"
curl -s "${API_URL}/health"; echo
curl -s -X POST "${API_URL}/chat" -H 'content-type: application/json' \
  -d '{"question":"자취 시작하는데 월세 지원 있어? 내 번호는 010-1234-5678"}' | python3 scripts/show_answer.py
