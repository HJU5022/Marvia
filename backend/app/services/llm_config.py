"""LLM 호출의 주소·재시도·상한 같은 설정 값 (services/llm.py에서 옮김). 값만 있고 동작은 없다. 호출은 llm.py 한 곳에서 한다 (CLAUDE.md)."""
from __future__ import annotations

# OpenRouter는 OpenAI와 같은 요청 형식을 받는다. 그래서 openai SDK에 주소만 바꿔 쓴다 (requirements.txt 주석).
BASE_URL = "https://openrouter.ai/api/v1"

# 모델 이름이 claude-로 시작하면 서버가 Anthropic API를 공식 SDK로 직접 부른다 (12-03 결정: OpenRouter 길과 Claude 직접 길 두 개).
# OpenRouter의 Claude 이름은 "anthropic/claude-..."라 겹치지 않는다. Vertex 길은 GCP 크레딧이 끝나 지웠다.
# 주소를 코드에 고정한다: SDK는 ANTHROPIC_BASE_URL 환경변수가 있으면 그쪽으로 보내는데, 서비스 키가 다른 곳으로 가지 않게 한다
ANTHROPIC_PREFIX = "claude-"
ANTHROPIC_URL = "https://api.anthropic.com"

# Claude는 답 길이 상한(max_tokens)이 필수이고, 생각(thinking) 토큰도 이 안에서 쓴다. 지금 답은 길어야 수천 토큰이라
# 생각까지 넉넉히 둔다. 부르는 쪽이 max_tokens를 주면 그 값을 쓴다 (실패 훈련 judge_truncated)
ANTHROPIC_MAX_TOKENS = 8192

# Claude 생각 강도(effort). 비우면 모델 기본값(Haiku 5.5는 medium). 짧게 고르거나 옮겨 적는 호출(제목·의도·항구·배 고르기·
# 기억·서류 칸)은 low로 부른다. 판정·후속 질문·채팅 에이전트·채점은 기본값. 평가로 다시 정한다 (12-03 시작값)
LOW_EFFORT = "low"

# Claude 단가(USD, 100만 토큰당). Anthropic은 응답에 금액을 주지 않아 토큰×단가로 계산해 Langfuse에 남긴다.
# 캐시 쓰기(5분)는 입력 단가의 1.25배. Haiku 5.5는 입력이 10만 토큰을 넘으면 비싼 단가표를 쓴다.
# 값은 claude-api 문서(2026-11 기준)에서 옮겼다. 바뀌면 여기만 고친다. 표에 없는 모델은 비용을 None으로 둔다
CLAUDE_PRICES = {
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01,
                         "long_from": 100_000, "long_input": 0.50, "long_output": 2.50, "long_cache_read": 0.05},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_read": 0.10},
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_read": 0.20},
}
CACHE_WRITE_RATE = 1.25

# Claude 구조화 출력이 한 스키마에서 받는 합집합 칸(type 목록이나 anyOf) 수의 상한. 넘으면 400이다
# (12-03 실제 호출 오류 문구 "limit: 16 parameters with unions", 서류 칸 스키마가 18개라 걸렸다)
CLAUDE_UNION_LIMIT = 16

# 재시도는 횟수가 아니라 요청당 시간 예산으로 정하기로 했다. 예산 숫자가 정해지기 전까지는
# 최초 1회 + 재시도 1회만 한다. 3회씩 돌리면 사용자가 너무 오래 기다린다.
MAX_ATTEMPTS = 2

# 후속 질문 한 번에 LLM이 도구를 부를 수 있는 횟수(라운드) 상한. 질문 하나에 필요한 도구는 많아야 2~3개다
# (위치 → 거리, 입항 일정). 넘으면 도구 없이 답하게 한다 (_ask_json)
MAX_TOOL_ROUNDS = 3

# 다시 불러 볼 만한 것: 한도 초과(429), 제공사 과부하·게이트웨이(500·502·503).
# 스모크 테스트에서 nemotron 무료가 503 provider_overloaded를 5번 중 3번 냈다.
# 500은 나중에 넣었다. Vertex가 과부하를 500으로 줬고(평가 3.8 Flash B09), _status_kind도 500을 overloaded로
# 분류하는데 재시도만 안 해서 분류와 동작이 어긋나 있었다.
# 529는 Anthropic의 과부하(overloaded_error) 코드다 (claude-api 문서 error-codes).
# 타임아웃은 넣지 않는다. 60초를 한 번 더 기다리면 시간 예산을 넘는다.
RETRYABLE_CODES = {429, 500, 502, 503, 529}

# 레이트 리밋(429)은 다른 실패보다 더 기다려 볼 만하다. 제공사가 "잠깐 뒤에 다시"라고 알려 주는 경우라서다.
# 429면 RETRY_WAIT_SEC부터 두 배씩(2초 → 4초) 기다리며 최초 포함 RATE_LIMIT_ATTEMPTS번까지 부른다.
# 응답에 Retry-After 헤더가 있으면 그 값을 따르되 RATE_LIMIT_MAX_WAIT_SEC를 넘기지 않는다 (사용자가 너무 오래 기다리지 않게).
# 그래도 429면 LLM_FALLBACK_MODEL(.env)이 있을 때 그 모델로 한 번만 더 부른다 (가이드 원칙 2 "레이트 리밋: 큐잉 또는 다른 모델로").
RATE_LIMIT_ATTEMPTS = 3
RATE_LIMIT_MAX_WAIT_SEC = 8.0

# 서버 전체에서 동시에 나가는 LLM 호출 수의 상한(LLM_MAX_CONCURRENCY, .env). 넘으면 자리가 날 때까지 줄을 선다(큐잉).
# 줄에서 QUEUE_WAIT_SEC초를 넘게 기다리면 queue_full로 실패시켜 부르는 쪽의 부분 응답 경로를 탄다.
# 값이 없거나 0이면 줄을 세우지 않는다 (지금까지와 같다)
QUEUE_WAIT_SEC = 20.0

# 끝까지 못 쓰고 끊긴 답의 finish_reason. JSON이 깨졌고 이 값이면 _ask_json이 같은 대화로 한 번 더 묻는다.
# None: 끝 신호 없이 스트림이 끊김 (서류 판독). "error": 제공사가 생성 중 오류로 멈춤 (판정 평가 3회, 74번 중 4번)
# length(토큰 한도)와 stop(정상 종료)은 넣지 않는다. 다시 물어도 같은 한도에 닿거나, 형식 문제라 프롬프트로 고쳐야 한다
CUT_FINISH_REASONS = {None, "error"}

# 판정 LLM 입력에서 뺄 통관 칸. B/L(bl_masked)·MRN·조회 시각 외에, 나중에 붙은 포워더·선사·컨테이너 번호도 뺀다:
# 판정에 쓰이지 않고(프롬프트·평가 결과를 그대로 두려고), 컨테이너 번호는 B/L처럼 화물을 특정하는 번호라 LLM에 줄 수 없다.
# 포워더·선사 이름은 채팅 에이전트가 받는다 (services/chat/chat.py _cargo_summary).
# 품명(goods_name)도 판정에 쓰이지 않아 뺀다. 채팅 에이전트만 받는다
JUDGE_CUSTOMS_EXCLUDE = {"bl_masked", "mrn", "fetched_at", "forwarder_name", "carrier_name", "container_no", "goods_name"}

STAGE_SUSPECT = "(단계 이름 확인 필요)"  # 주입 모양 단계명 대신 LLM에 넘기는 글자 (_clean_customs)

REPLAY_LLM_DIR = "llm"  # replay.REPLAY_DIR 아래 폴더. 평가 실행기가 REPLAY_DIR를 바꿔 끼워도 같이 따라간다
