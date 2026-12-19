# GPT 해설 단일 파일 작업

## 대상 및 안전 기준

- 현재 학습 출제 조건을 통과하고 한국어 해설 행이 없는 문제만 추출한다.
- 출제 제외, 기존 해설(complete/stale 등 상태와 무관)은 자동 변경하지 않는다.
- 사용자/계정/학습 기록/DB 접속 정보는 추출하지 않는다.
- GPT에 전달하는 파일은 프롬프트와 실제 입력을 합친 Markdown 하나다.
- 돌려받는 파일은 `explanation-results.json` 하나다. GPT 대화 여러 개로 나누지 않는다.
- manifest, 모든 결과 식별자, 현재 문제·보기·정답 버전 fingerprint를 검증한다.
- `ready`만 삽입하고 `review_required`는 결과 파일에 보존한다. 출제 상태는 변경하지 않는다.
- 기존 해설 덮어쓰기, 질문/정답 변경, AI 호출, 서비스 재시작은 없다.
- 구조 검증은 사실 검증을 대체하지 않는다. 적재 전 해설의 기술적 정확성을 검토한다.
- fingerprint는 원본 변경 감지용이며 전자서명이 아니다. 원본 요청 파일도 검토를 위해 보관한다.

## 추출

백엔드 경로에서 해당 환경 설정을 로딩한 Python으로 실행한다.

```bash
PYTHONPATH=. .venv/bin/python scripts/explanation_bundle.py export \
  --certification DEA-C01 \
  --prompt ../docs/explanation-bundle-prompt.txt \
  --output /tmp/exam-gpt-request.md
```

기존 output 파일이 있으면 덮어쓰지 않고 실패한다. 다른 파일명을 사용한다.
생성된 요청 파일 하나를 GPT에 첨부한다. 결과 전체를 JSON 파일 하나로 다운로드한다.
불확실한 문항은 review_required로 반환하도록 지시되어 있다.

## 가져오기

반드시 실제 적재 대상 DB 환경에서 먼저 읽기 전용 검증한다.

```bash
PYTHONPATH=. .venv/bin/python scripts/explanation_bundle.py import \
  --file /path/explanation-results.json
```

내용 검토·DB 백업·운영 변경 승인을 거친 뒤에만 실제 적재한다.
model에는 실제 해설을 작성한 모델의 식별값을 입력한다. 서버의 기본 모델로 추정하지 않는다.

```bash
PYTHONPATH=. .venv/bin/python scripts/explanation_bundle.py import \
  --file /path/explanation-results.json --model ACTUAL_MODEL_LABEL --apply
```

전체 파일 검증 후 단일 트랜잭션으로 삽입한다. 실패하면 세션 종료 시 롤백된다.
정상 적재 후 동일 파일 재실행은 동일 내용의 완료 행을 already_applied로 판정한다.
다른 해설이 생성되었거나 원본이 변경되었으면 덮어쓰지 않고 중단한다.
운영에 이미 있는 해설을 상태와 관계없이 보존·제외하려면 `--skip-existing`을 추가한다.
이 옵션은 실행 시점의 DB를 다시 조회하며 기존 행을 수정하지 않는다.
신규 삽입 대상의 원본 변경 검사는 그대로 유지한다.
완료 후 DB를 재조회해 pending=0을 확인한다.

DB 해설은 기존 화면 필드에 맞춰 저장되므로 프론트엔드 배포나 서비스 재시작이 필요 없다.
사용자는 해설 조회를 다시 요청해야 새 데이터를 받는다.
