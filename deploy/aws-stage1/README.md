# 1단계 배포: S3 + EC2 + Lambda + Claude API

사진은 S3에, 앱(Nginx·FastAPI·PostgreSQL)은 퍼블릭 EC2 한 대에 두고, 사진 분석은 S3 업로드 이벤트로 실행되는 Lambda가 Claude API로 한다.

```
사용자 → EC2(Nginx·FastAPI·PostgreSQL) → S3(display.jpg 저장)
                 ↑                              │ 업로드 이벤트
                 └──── 분석 결과(토큰) ──── Lambda ──→ Claude API
```

- 리전은 모두 버지니아 북부(`us-east-1`)다. 수업 계정은 다른 리전에 리소스를 만들 수 없다(RestrictRegionVirginia 정책). VPC는 기본 VPC의 퍼블릭 서브넷만 쓴다.
- Claude는 사진의 장면·태그·인원 수만 분류한다. 사람이 누구인지는 판별하지 않으므로 인물 연결은 앱에서 직접 지정한다.
- 아래 `BUCKET`, `ACCOUNT_ID`, `EC2_IP` 같은 대문자 값은 본인 값으로 바꾼다.

## 0. 준비물

| 항목 | 내용 |
| --- | --- |
| 권한 | EC2·S3·Lambda·기존 역할 연결(`iam:PassRole`)·CloudWatch Logs·Budgets. 역할 생성은 막혀 있어 멘토가 준비한 Nxt 역할을 쓴다 |
| Claude API 키 | 강사에게 받는다. 채팅·저장소에 붙여 넣지 않고 Lambda 환경 변수에만 넣는다 |
| 내부 토큰 | `openssl rand -hex 32` 로 만든 값. EC2 `.env`와 Lambda에 같은 값을 넣는다 |

## 1. 예산 알림

콘솔 → Billing → Budgets 에서 월 예산(예: 1만 원)과 80% 알림을 만든다.

## 2. S3 버킷

```bash
# us-east-1 에서는 LocationConstraint 를 지정하면 오류가 난다
aws s3api create-bucket --bucket BUCKET --region us-east-1
aws s3api put-public-access-block --bucket BUCKET --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
```

사진은 공개하지 않는다. 앱이 권한을 확인한 뒤 120초짜리 서명 URL로만 내려준다.

## 3. IAM 역할

수업 계정에서는 IAM 역할을 새로 만들 수 없다(`iam:CreateRole` 거부). 역할을 만들지 않고 멘토가 준비한 기존 Nxt 역할을 쓴다.

| 용도 | 역할 | 비고 |
| --- | --- | --- |
| Lambda | `Nxt-Lambda-S3-ReadWrite` | `AmazonS3ReadOnlyAccess` + `AWSLambdaBasicExecutionRole` |
| EC2 | 멘토 확인 필요 | 인스턴스 프로파일이 이미 붙어 있으면 그대로 쓴다. `ControlOnlyOwnResources` 정책 때문에 소유자 태그 규칙도 멘토 확인 필요 |

EC2와 Lambda 모두 액세스 키 없이 역할로 S3에 접근한다. `iam/` 아래 정책 JSON은 역할을 직접 만들 수 있는 계정에서 쓰는 참고용이다.

## 4. EC2

- AMI: Amazon Linux 2023, 유형: `t3.small` 이상, 기본 VPC의 퍼블릭 서브넷, 공인 IP 자동 할당
- IAM 인스턴스 프로파일: 3장 참고(기존 프로파일 사용, 멘토 확인 필요)
- 보안 그룹 인바운드: HTTP 80 (0.0.0.0/0), SSH 22 (**내 IP만**). PostgreSQL 5432는 열지 않는다
- 사용자 데이터: `ec2-user-data.sh` 내용을 붙여 넣는다 (Docker, Compose, 스왑, 저장소 clone)

## 5. 찍 배포 (EC2에 SSH 접속 후)

```bash
cd ~/zzik
cp deploy/aws-stage1/env.aws.example .env
vi .env        # POSTGRES_PASSWORD, S3_BUCKET, INTERNAL_API_TOKEN, ALLOWED_ORIGINS=http://EC2_IP
chmod 600 .env
docker compose up --build -d
curl --fail http://localhost/api/health/ready
```

브라우저에서 `http://EC2_IP` 로 접속해 회원가입 → 앨범 생성 → 사진 업로드 → 보정 → 승인 → 다운로드를 확인한다. 이 시점에는 분석 상태가 "대기"로 남는다(Lambda를 아직 연결하지 않았으므로).

## 6. Lambda

```bash
cd lambda/analyze_photo && zip -j /tmp/analyze_photo.zip handler.py && cd -
aws lambda create-function --function-name kmu-proj-06-zzik-analyze --region us-east-1 \
  --runtime python3.12 --handler handler.lambda_handler --zip-file fileb:///tmp/analyze_photo.zip \
  --role arn:aws:iam::ACCOUNT_ID:role/Nxt-Lambda-S3-ReadWrite --timeout 120 --memory-size 256 \
  --environment "Variables={RESULT_URL=http://EC2_IP/api/internal/analysis-results,CLAUDE_MODEL=claude-haiku-5-5}"
# 한꺼번에 많이 호출되지 않도록 동시 실행 상한
aws lambda put-function-concurrency --function-name kmu-proj-06-zzik-analyze --reserved-concurrent-executions 5
```

- 수업 계정 주의: 만들 때 `--tags` 를 붙이면 `lambda:TagResource` 거부로 생성이 실패한다. 태그 없이 만든 뒤 콘솔 Lambda → Configuration → Tags → Manage tags 에서 `username=kmu-proj-06`, `group=kmu-proj` 를 붙인다. 태그가 없으면 `ControlOnlyOwnResources` 정책 때문에 만든 함수도 조회·수정할 수 없다.
- `--environment` 는 환경 변수 전체를 덮어쓴다. 비밀값이 아닌 `RESULT_URL`·`CLAUDE_MODEL` 등을 먼저 넣고, `CLAUDE_API_KEY`·`INTERNAL_API_TOKEN` 은 마지막에 콘솔(Configuration → Environment variables)에서 추가한다. 터미널 기록에도 남지 않는다.
- `CLAUDE_MODEL` 은 받은 키로 쓸 수 있는 모델 이름으로 맞춘다. 최신 모델 이름은 https://docs.claude.com 에서 확인한다.
- `temperature` 는 보내지 않는다(`CLAUDE_TEMPERATURE` 가 있어도 무시). Claude 5.x 모델(claude-haiku-5-5 포함)은 기본값이 아닌 `temperature` 를 400 Bad Request로 거절한다.

## 7. S3 → Lambda 트리거

```bash
aws lambda add-permission --function-name kmu-proj-06-zzik-analyze --statement-id s3-invoke \
  --action lambda:InvokeFunction --principal s3.amazonaws.com \
  --source-arn arn:aws:s3:::BUCKET --source-account ACCOUNT_ID
# s3-notification.json 의 LAMBDA_ARN 을 함수 ARN 으로 바꾼 뒤
aws s3api put-bucket-notification-configuration --bucket BUCKET \
  --notification-configuration file://deploy/aws-stage1/s3-notification.json
```

트리거는 `moacut/albums/…/display.jpg` 에만 걸린다. 원본(최대 25MB) 대신 1600px 표시용 이미지를 보내 Claude 이미지 한도와 비용을 줄인다.

## 8. 동작 확인

1. 사진을 올리면 수십 초 안에 분석 상태가 "완료"로 바뀌고 장면·태그가 붙는다.
2. 태그 필터와 "혼자/함께" 필터(사람 수 기준)로 분류가 보인다.
3. Lambda 로그: CloudWatch Logs `/aws/lambda/kmu-proj-06-zzik-analyze` 에 `Saved …` 가 찍힌다.
4. 분석 실패 사진은 앱의 "다시 분석"을 누르면 EC2가 S3 객체를 자기 자신에게 복사해 Lambda를 다시 실행한다.

## 9. 문제 해결

| 증상 | 확인할 것 |
| --- | --- |
| 계속 "대기" | S3 트리거 접두사·접미사, Lambda 권한(`add-permission`), Lambda 로그 |
| Lambda 로그에 401 | Lambda와 EC2 `.env` 의 `INTERNAL_API_TOKEN` 이 같은지 |
| Lambda 로그에 연결 시간 초과 | `RESULT_URL` 의 EC2 IP, 보안 그룹 80 포트 |
| 분석 "실패" + `CLAUDE_ANALYSIS_FAILED` | API 키, 모델 이름, 사용량 한도 |
| 로그인 직후 403 | `.env` 의 `ALLOWED_ORIGINS` 가 브라우저 주소(`http://EC2_IP`)와 같은지 |

EC2를 중지했다가 켜면 공인 IP가 바뀐다. 그때는 `.env` 의 `ALLOWED_ORIGINS` 와 Lambda 의 `RESULT_URL` 을 함께 바꾼다.

## 10. 한계와 정리

- 도메인·HTTPS 가 없어 로그인 정보가 HTTP 로 오간다. 실습용으로만 쓰고 실제 비밀번호는 쓰지 않는다.
- EC2 한 대라 단일 장애 지점이다. 이걸 없애는 것이 계획서의 확장 단계(ALB+ASG, RDS, SQS 등)다.
- 실습 후: `docker compose exec -T db pg_dump -U moacut -d moacut -Fc > backup.dump` 로 백업하고, EC2 종료 → S3 객체·버킷 삭제 → Lambda 삭제 순서로 정리한다.

## 얼굴 자동 인식 (서버 내 OpenCV)

- Claude는 사람 위치와 옷차림 설명만 돌려준다. 같은 사람인지 비교하는 일은 EC2의 `api` 컨테이너가 OpenCV YuNet(얼굴 찾기, MIT)과 SFace(얼굴 특징값 128개, Apache-2.0)로 한다. AWS Rekognition은 쓰지 않는다.
- 모델 두 개(약 39MB)는 백엔드 이미지를 빌드할 때 `infra/fetch_face_models.py`가 OpenCV Zoo에서 받고 SHA-256을 확인한다.
- 멤버가 "이 사람은 누구예요?"에서 이름을 붙인 얼굴만 그 인물의 기준이 된다. 닮은 정도(코사인 유사도)가 `FACE_AUTO_MATCH`(기본 0.42) 이상이면 자동으로 이름을 붙이고, `FACE_SUGGEST_MATCH`(기본 0.30) 이상이면 "OO님일까요?"로 묻기만 한다.
- 얼굴 특징값은 DB(`photos.faces`, `people.face_samples`)에만 있고 API 응답에는 나가지 않는다. 앨범 설정에서 "얼굴 자동 인식"을 끄면 모두 삭제된다.
- 기능을 넣기 전에 분석된 사진은 "분석 다시하기"를 누르면 특징값이 생긴다.
- 특징값은 S3의 원본 사진에서 뽑는다(얼굴 주변만 잘라 보고, 1600만 화소가 넘으면 절반 크기로 읽어 메모리를 아낀다). 원본 전체도 YuNet으로 훑어서 Claude 상자와 겹치지 않는 얼굴(신뢰도 `FACE_EXTRA_MIN_SCORE` 0.85 이상, 원본 기준 폭 `FACE_EXTRA_MIN_PX` 40px 이상, 사진당 최대 10개)을 "새로 찾은 얼굴"(`source`/`detector`='opencv')로 추가한다.
- 자동 지정은 세 가지를 모두 넘겨야 한다: 가장 닮은 기준 얼굴 점수, 그 인물의 상위 3개 평균, 1등과 2등 인물의 점수 차(`FACE_MATCH_MARGIN`, 기본 0.05). 하나라도 못 넘으면 "OO님일까요?" 제안만 한다.
- 기준 얼굴은 한 사람당 30장까지다. 넘치면 서로 가장 비슷한 쌍 중 하나를 지워 다양한 각도·조명을 남긴다. 너무 작거나(`FACE_SAMPLE_MIN_PX` 48px 미만) 흐린(`FACE_SAMPLE_MIN_SHARPNESS` 20 미만) 얼굴은 기준으로 저장하지 않는다.
- 멤버의 응답(자동 지정 유지/수정/제외, 제안 수락/거절, 직접 지정)은 점수만 `face_feedback` 테이블(마이그레이션 0005)에 남는다. 특징값은 넣지 않고, 얼굴 자동 인식을 끄면 그 앨범의 기록도 지워진다. 기준값별 정밀도·재현율 확인:

  ```bash
  docker compose cp scripts/evaluate_face_thresholds.py api:/tmp/evaluate_face_thresholds.py
  docker compose exec api python /tmp/evaluate_face_thresholds.py --album <앨범 ID>
  ```

## EC2를 다시 켰을 때 (공인 IP 자동 반영)

고정 IP(Elastic IP)는 인스턴스를 꺼 둔 동안에도 요금이 나가서 쓰지 않는다. 대신 IP가 바뀌어도 손댈 곳이 없게 했다.

- API 컨테이너가 시작될 때 인스턴스 메타데이터(IMDSv2)에서 현재 공인 IP를 읽어 `http://<IP>` 를 허용 주소에 더한다. `.env` 의 `ALLOWED_ORIGINS` 는 고치지 않아도 된다.
- Lambda 모드에서는 `s3://BUCKET/moacut/system/server.json` 에 현재 결과 주소를 쓴다. Lambda는 이 파일을 먼저 읽고, 없거나 형식이 이상하면 `RESULT_URL` 을 쓴다. 기존 IAM 정책(`moacut/*` 읽기·쓰기)으로 충분하다.
- 컨테이너는 Docker 재시작 정책으로 부팅 때 자동으로 뜬다. 켠 뒤 EC2 콘솔의 "퍼블릭 IPv4 주소"로 접속하면 된다(주소 자체는 켤 때마다 바뀐다).

## 보정: 피부·얼굴

밝기·채도 외에 색온도, 피부 톤, 피부 매끈하게, 얼굴 갸름하게를 보정본에 저장한다(`versions` 테이블, 마이그레이션 0004).
피부 보정은 얼굴 주변의 피부색 영역에만, 얼굴 갸름하게는 OpenCV가 찾은 얼굴의 볼·턱선에만 적용한다. 얼굴 모델이 없으면 갸름하게는 건너뛴다.
원본 크기 다운로드는 t3.small에서 몇 초 걸릴 수 있지만, 한 번 만든 결과는 S3에 캐시된다.

## 추천 후보(AI Best Pick)

Lambda 모드에서는 worker가 분석을 건너뛰므로, 비슷한 사진 묶기에 쓰는 품질 값(흔들림·노출·perceptual hash)을 업로드 때 EC2에서 Pillow로 계산한다(외부 호출 없음).
눈 감음(`eyes_open`)은 Claude가 얼굴마다 true/false/null로 알려 준다. 품질 값이 없는 예전 사진은 "다시 분석"하면 응답 뒤에 채워지고, 한 번에 채우려면:

```
docker compose cp scripts/backfill_quality.py api:/tmp/backfill_quality.py
docker compose exec api python /tmp/backfill_quality.py --album <앨범 ID>   # 또는 --all
```

대상 장수를 보여 주고 `y` 를 입력해야 시작한다.
