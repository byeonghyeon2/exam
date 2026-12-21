# 출제 가능 문제·해설 점검

기준: 2026-12-20 17:00:22 KST 운영 읽기 전용 추출본. 계정·인증·학습 기록은 추출하지 않았다.

## 범위와 결과

- 현재 출제 조건을 만족하는 문제 239개를 문제·보기·정답 버전·한국어 해설 기준으로 검사했다.
- 완료 한국어 해설 220개, 미완료/누락 19개다. 유료 AI 호출은 하지 않았다.
- 정답 문자와 해설의 정답 표기가 일치하는 것만으로 기술적 타당성을 보장하지 않는다. 020·218번은 양쪽이 같은 잘못된 답을 가리키는 사례다.
- 구조·필드·OCR 검사는 전체 대상에 적용했다. AWS 의미론의 공식 문서 대조는 아래 고위험 후보에 적용했으며, 239개 모두의 기술적 정답을 새로 인증했다는 뜻은 아니다.

## 정답·해설 교정 승인 대상

| 원본 번호 / DB ID | 현재 → 권고 | 근거 |
|---|---|---|
| 020 / 452 | D → C | 크롤러는 스키마/메타데이터를 카탈로그에 기록한다. 행의 날짜 관계 검증과 실패 레코드 분리는 Glue Data Quality의 행 단위 평가가 요구에 맞는다. |
| 218 / 648 | C → B | Athena의 Spark 사용은 Apache Spark 엔진을 지정한 작업 그룹에서 구성한다. 데이터 소스 등록과 다르다. |

공식 근거:

- [Glue 크롤러 동작](https://docs.aws.amazon.com/glue/latest/dg/add-crawler.html)
- [Glue Data Quality CustomSQL 행 단위 결과](https://docs.aws.amazon.com/glue/latest/dg/dqdl-rule-types-CustomSql.html)
- [Athena Spark 작업 그룹](https://docs.aws.amazon.com/athena/latest/ug/notebooks-spark-getting-started.html)

두 항목은 이전 답·해설을 보존하고, 교정 사유와 전후 원문을 함께 저장한다. 과거 채점 기록을 재계산하지 않는다. 운영 적용 여부는 별도 실행 영수증으로 확인한다.

### 로컬 반영·검증 결과

- 운영 추출본을 별도의 로컬 MySQL 검증 DB로 가져와 두 항목의 정답과 한국어 해설을 교정했다. 기존 로컬 DB 및 운영 DB는 변경하지 않았다.
- 두 항목 모두 실제 MySQL에서 이전 정답·해설 복원을 검증한 뒤 검증 트랜잭션을 롤백했다. 검증 DB에는 교정된 C/B가 유지된다.
- Before/After 이력은 두 건이며, 정답 버전은 덮어쓰지 않고 추가했다.
- 나머지 완료 해설 218건은 본문을 유지하고 검토 매니페스트로 현재 문제·정답 버전에 연결했다. 교정 두 건을 합친 완료 해설 220건의 연결 검사가 통과했다.
- 운영 반영은 아직 미실행이다. 운영 적용 직전 원문·정답 버전·해설 지문이 일치하는지 다시 검사해야 한다.

## OCR/표현 후보

| 원본 번호 / DB ID | 발견 내용 |
|---|---|
| 034 / 466 | `1AM policy` → `IAM policy` |
| 055 / 487 | `1AM role` → `IAM role` |
| 071 / 503 | `AW5 account` → `AWS account` |
| 093 / 525 | `gzjg compression` → `gzip compression` 후보 |
| 100 / 532 | `1AM roles` → `IAM roles` |
| 168 / 599 | `Amazon 53` → `Amazon S3` |
| 192 / 622 | `Amazon 53 bucket` → `Amazon S3 bucket` |
| 198 / 628 | `QuickSgqht`/`QuickSiqht` → `QuickSight`; `1AM role` → `IAM role` |
| 223 / 653 | `PvSpark proqram` → `PySpark program` 후보; 보기 해설의 같은 표기도 확인 필요 |
| 236 / 666 | `AW5 Glue` → `AWS Glue` |
| 255 / 685 | `AW5 Glue` → `AWS Glue` |
| 260 / 690 | `1AM role` → `IAM role` |

추가 표현 검토: 176 / 606의 선택지 A는 사용자 정의 Python 라이브러리를 Glue **연결**에 포함한다고 되어 있다. [공식 문서](https://docs.aws.amazon.com/glue/latest/dg/aws-glue-programming-python-libraries.html)는 작업의 `--additional-python-modules` 또는 `--extra-py-files` 설정을 안내한다. 정답 문자를 유지하려고 잘못된 표현을 정당화하지 않으며, 교정 전 원문·의도를 먼저 확인한다.

`53`은 실제 수량일 수도 있어 숫자 전체를 일괄 치환하지 않는다. 후보 목록은 운영 수정 완료 목록이 아니다.

## 완료 한국어 해설이 없는 문제

DB ID: 433, 444, 454, 469, 475, 489, 504, 506, 519, 522, 566, 601, 630, 641, 663, 665, 707, 724, 727.

기존 해설에는 정답 버전 연결 정보가 없다. 새 검증을 운영에 켜기 전에 관리자가 검토한 명시적 매니페스트로 연결 정보를 채운다. 매니페스트는 현 원문·정답 버전·해설의 해시와 대조하며, 내용 변경·버전 변경이 발견되면 중단한다. 해설 문장에서 추측한 정답을 자동 승인하거나 기존 해설을 일괄 재생성하지 않는다.
