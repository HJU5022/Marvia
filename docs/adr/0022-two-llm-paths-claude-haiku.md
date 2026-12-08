# 0022. LLM 길을 OpenRouter와 Claude 직접 두 개로 두고, 서비스 모델을 Claude Haiku 5.5로 바꾼다

상태: 채택 (2026-12-03). 평가셋 30건 결과는 아래 결과 절.

## 맥락
- OpenRouter 잔액을 계속 채우기 어렵다. Vertex AI 길은 GCP 크레딧(2026-12-09 종료)에 기대고 있었다.
- 개발은 Claude 구독으로 하지만 구독 로그인은 서비스에 쓸 수 없다. 제품을 만드는 개발자는 API 키를 쓴다 (Claude Code 법적 고지, 2026-12-03 확인).

## 결정
- 모델 이름이 `claude-`로 시작하면 서버가 Anthropic API를 공식 SDK(`anthropic`)로 직접 부른다. 키는 `MARVIA_ANTHROPIC_API_KEY`(Console API 키, 사용 한도를 건다). SDK와 Claude Code가 기본으로 읽는 `ANTHROPIC_API_KEY`와 이름을 달리해, 개발 셸에 `.env`가 들어가도 Claude Code가 이 키로 과금되지 않게 한다. 그 밖의 이름은 지금처럼 OpenRouter로 간다 (`backend/app/services/llm.py` `_call_once`, `_call_claude`).
- 클라이언트는 키와 주소를 코드가 명시해 만든다. 환경에 다른 Anthropic 로그인 정보나 주소가 있어도 따라가지 않는다 (`_anthropic_client`).
- Vertex AI 길(`vertex/`)과 google-auth 의존성은 지웠다.
- 서비스 모델(`LLM_MODEL`)은 `claude-haiku-5-5`로 한다.
- 대화 안의 메시지 모양은 OpenAI 형식 그대로 두고, Claude로 보낼 때만 바꾼다 (`_claude_request`). 도구를 부른 Claude 답은 원본 블록(생각 블록 포함)을 다음 라운드에 고치지 않고 보낸다.
- 구조화 출력 스키마도 보낼 때만 사본을 바꾼다 (`_claude_format`). 실제 호출에서 Claude가 거절한 두 모양 때문이다. null을 허용하는 값 목록 칸(`type: [string, null]` + `enum`)은 `anyOf`(값 목록 | null)로 보낸다. 합집합 칸이 16개를 넘는 스키마(서류 칸 18개)는 null 허용 글자 칸을 글자 칸으로 보내고 받은 `""`를 null로 되돌린다. 답 모양은 계속 강제된다.
- 지시문과 Skill 문서(system)에 캐시 표시를 단다. 짧게 고르거나 옮겨 적는 호출 6개(배 고르기, 서류 칸, 기억, 제목, 의도, 항구)는 생각 강도 low, 나머지는 모델 기본값(medium)이다 (`llm_config.LOW_EFFORT`).
- 안전 거절(`stop_reason: refusal`)은 `LLMError(kind="refusal")`로 올리고 다시 묻지 않는다. 과부하 529는 500·503처럼 한 번 더 부른다.
- Anthropic은 응답에 금액을 주지 않아 토큰×단가로 계산해 Langfuse에 남긴다 (`llm_config.CLAUDE_PRICES`).
- 평가 채점 모델(`EVAL_GRADER_MODEL`)은 서비스 모델과 다른 모델로 쓴다. 처음엔 다른 회사 모델을 OpenRouter로 부르기로 했다가, OpenRouter 키가 비어 있고 이전 채점 모델(`google/gemini-2.5-flash`)이 OpenRouter 목록에서 빠져 같은 Claude 키로 더 큰 모델(`claude-opus-5-5`)을 부르는 쪽으로 바꿨다. 같은 회사 모델이라 자기 선호 편향이 남을 수 있어, 이 채점 점수(customs_explanation)는 다른 회사 모델로 채점한 이전 결과와 바로 비교하지 않는다.

## 대안
- OpenRouter로 Claude 부르기: 코드는 그대로지만 OpenRouter 잔액에 계속 기댄다.
- Claude 길만 두고 OpenRouter 지우기: 다른 회사 채점 모델과 비교 모델을 부를 길이 없어진다.
- Claude 구독 로그인으로 서비스 부르기: 약관상 안 된다.

## 결과
- 좋아진 것: OpenRouter 잔액 없이 서비스가 돈다. Vertex 길이 빠져 호출 코드가 하나 줄었다.
- 대가: 지금까지 Gemini·GPT로 잰 평가 숫자([EVAL_REPORT.md](../../EVAL_REPORT.md))는 이 모델의 숫자가 아니다. 다시 잰다. 토큰을 세는 법이 모델마다 달라 하루 토큰 한도(`DAILY_TOKENS_PER_USER`)도 실측 뒤 다시 본다.
- 측정: 평가셋 30건, 구성 b ([evals/results/b_20261208_1952.json](../../evals/results/b_20261208_1952.json)). 비교 기준은 같은 30건을 `google/gemini-3.5-flash-lite`로 잰 [b_20261011_1454.json](../../evals/results/b_20261011_1454.json).

| 지표 | claude-haiku-5-5 | gemini-3.5-flash-lite |
|---|---|---|
| 정답과 완전히 일치 | 30/30 | 30/30 |
| 게이트 4개 | 모두 통과 | 모두 통과 |
| 통관 해설 점수 (채점 20건) | 0.95 (`claude-opus-5-5` 채점) | 1.0 (`google/gemini-2.5-flash` 채점) |
| 지연 p50 / p95 | 7,474 / 14,542 ms | 2,116 / 5,530 ms |
| LLM 비용 (채점 제외) | $0.025 | $0.048 |
| 출력 토큰 (생각 포함) | 37,836 | 5,834 |
| 입력 중 캐시 읽기 | 406,573 / 429,503 | 149,318 / 244,107 |
| 검증 재시도 (모두 재시도로 통과) | 3건 (N02, B09, F02) | 1건 (F02) |

- 판정 결과는 그대로다. 지연은 p50 기준 약 3.5배, 출력 토큰은 약 6.5배로 늘었다. p95 14,542 ms는 SDD 7절 출시 게이트(정상 경로 15초 이하) 안이지만 여유가 0.5초다.
- 비용이 줄어든 것은 입력의 95%가 캐시 읽기였기 때문이다. 같은 토큰을 캐시 없이 단가표(`llm_config.CLAUDE_PRICES`)로 셈하면 약 $0.062로 Gemini보다 많다.
- 해설 점수는 채점 모델이 달라 바로 비교하지 않는다. 0점 1건(N03)은 해설이 단계 뜻(배가 입항했다)에 "부산항에 들어왔다"를 덧붙였다는 채점이다. 부산은 판정 입력에 있던 항구지만, 같은 응답의 답(answer)은 배가 아직 부산 앞에 있다고 말한다.

## 근거
- `backend/app/services/llm.py`, `backend/app/services/llm_config.py`, `backend/tests/unit/test_llm.py`
- claude-api 문서: Haiku 5.5 이전 안내(생각 블록 되돌리기, effort, refusal), 프롬프트 캐시, 오류 코드 529
- 대체한 결정: [0012](0012-service-model-gemini-flash-lite.md)
