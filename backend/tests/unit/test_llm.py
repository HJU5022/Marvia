"""services/llm.py 재시도 테스트 (C-6). 키 없이 돈다: OpenRouter 호출(_call_once)을 가짜로 바꾼다.

확인하는 것: 500·503이면 한 번 더 부르고(429는 test_llm_rate_limit.py), 400 같은 건 바로 올리고, 두 번 다 실패하면 포기한다.
모델 이름이 claude-로 시작하면 Claude(Anthropic)로 직접, 아니면 OpenRouter로 간다. 보낼 때 모양 바꾸기와 답 읽기도 본다.
"""
import json
import sys
from types import SimpleNamespace

import anthropic
import httpx2
import pydantic
import pytest
from freezegun import freeze_time

from backend.app.services import llm
from evals.run_eval import FREEZE_IGNORE


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    # 재시도 대기(2초)를 테스트에서는 없앤다
    monkeypatch.setattr(llm, "RETRY_WAIT_SEC", 0)
    monkeypatch.setenv("LLM_MODEL", "test/model")


def _fake(monkeypatch, outcomes):
    """outcomes를 순서대로 돌려주는 가짜 _call_once. 예외면 raise, 아니면 return."""
    calls = []

    def fake_call_once(kwargs):
        calls.append(kwargs)
        out = outcomes[len(calls) - 1]
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(llm, "_call_once", fake_call_once)
    return calls


def test_retries_once_on_overload_then_succeeds(monkeypatch):
    calls = _fake(monkeypatch, [llm.LLMError("overloaded", code=503), llm.LLMResult(content="ok")])
    result = llm.chat([{"role": "user", "content": "hi"}])
    assert result.content == "ok"
    assert result.attempts == 2
    assert len(calls) == 2


def test_retries_once_on_500_then_succeeds(monkeypatch):
    """Vertex는 과부하를 500으로 준다 (평가 3.8 Flash B09). 503과 같이 한 번 더 부른다."""
    calls = _fake(monkeypatch, [llm.LLMError("overloaded", code=500), llm.LLMResult(content="ok")])
    result = llm.chat([{"role": "user", "content": "hi"}])
    assert result.content == "ok" and result.attempts == 2
    assert len(calls) == 2


def test_does_not_retry_bad_request(monkeypatch):
    calls = _fake(monkeypatch, [llm.LLMError("bad schema", code=400), llm.LLMResult(content="never")])
    with pytest.raises(llm.LLMError) as e:
        llm.chat([{"role": "user", "content": "hi"}])
    assert e.value.code == 400
    assert len(calls) == 1


def test_gives_up_after_max_attempts(monkeypatch):
    # 과부하(503)는 MAX_ATTEMPTS번에서 멈춘다. 429는 더 기다려 보므로 test_llm_rate_limit.py에서 따로 본다
    calls = _fake(monkeypatch, [llm.LLMError("busy", code=503), llm.LLMError("busy", code=503)])
    with pytest.raises(llm.LLMError):
        llm.chat([{"role": "user", "content": "hi"}])
    assert len(calls) == llm.MAX_ATTEMPTS == 2


def test_uses_model_a_when_model_omitted(monkeypatch):
    calls = _fake(monkeypatch, [llm.LLMResult(content="ok")])
    llm.chat([{"role": "user", "content": "hi"}])
    assert calls[0]["model"] == "test/model"


def test_missing_key_or_model_is_llm_error(monkeypatch):
    """키나 모델이 없으면 서버가 500을 내지 않고 LLMError로 올린다. 라우터가 partial로 받는다."""
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(llm.LLMError):
        llm.chat([{"role": "user", "content": "hi"}])

    monkeypatch.delenv("LLM_MODEL", raising=False)
    with pytest.raises(llm.LLMError):
        llm.chat([{"role": "user", "content": "hi"}])


# ── 어디로 보내나: "claude-" 앞머리면 Claude 직접, 아니면 OpenRouter ──────────

class _FakeClient:
    """create()에 들어온 인자를 기억하고, 최소 모양의 응답을 돌려주는 가짜 OpenAI 클라이언트."""

    def __init__(self, usage=None):
        self.sent = None
        self.usage = usage  # 응답에 실을 토큰 사용량. 없으면 None
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.sent = kwargs
        msg = SimpleNamespace(content="ok", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=self.usage,
                               model=kwargs["model"], id="req-1", model_extra={})


def _usage(prompt, completion, reasoning):
    """OpenAI 형식 사용량. 생각 토큰은 completion_tokens_details에 따로 온다."""
    return SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion,
                           completion_tokens_details=SimpleNamespace(reasoning_tokens=reasoning))


class _FakeClaude:
    """messages.create()에 들어온 인자를 기억하고 replies를 순서대로 돌려주는 가짜 Anthropic 클라이언트. 예외면 raise."""

    def __init__(self, *replies):
        self.sent = []
        self.replies = list(replies)
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.sent.append(kwargs)
        out = self.replies[len(self.sent) - 1]
        if isinstance(out, Exception):
            raise out
        return out


def _claude_usage(fresh=10, output=5, read=0, write=0):
    return SimpleNamespace(input_tokens=fresh, output_tokens=output, cache_read_input_tokens=read,
                           cache_creation_input_tokens=write)


def _claude_reply(*blocks, stop="end_turn", usage=None, model="claude-haiku-5-5", category=None):
    return SimpleNamespace(id="msg_1", model=model, content=list(blocks), stop_reason=stop,
                           stop_details=SimpleNamespace(category=category) if category else None,
                           usage=usage or _claude_usage())


def _text_block(text):
    return SimpleNamespace(type="text", text=text)


def _thinking_block():
    # Haiku 5.5는 생각 글을 빼고 서명만 준다 (문서: thinking text is omitted by default)
    return SimpleNamespace(type="thinking", thinking="", signature="sig")


def _tool_block(id_, name, args):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=args)


def _use_claude(monkeypatch, *replies):
    fake = _FakeClaude(*replies)
    monkeypatch.setattr(llm, "_anthropic_client", lambda: fake)
    monkeypatch.setattr(llm, "_client", lambda: pytest.fail("OpenRouter로 가면 안 된다"))
    return fake


def test_claude_prefix_goes_to_claude_not_openrouter(monkeypatch):
    fake = _use_claude(monkeypatch, _claude_reply(_text_block("ok")))
    result = llm._call_once({"model": "claude-haiku-5-5", "messages": [{"role": "user", "content": "hi"}]})
    assert fake.sent[0]["model"] == "claude-haiku-5-5" and result.content == "ok" and result.provider == "anthropic"


def test_other_models_still_go_to_openrouter(monkeypatch):
    """claude-로 시작하지 않으면 이전과 똑같이 OpenRouter로, 같은 옵션으로 간다. OpenRouter의 Claude 이름도 OpenRouter다."""
    fake = _FakeClient()
    monkeypatch.setattr(llm, "_client", lambda: fake)
    monkeypatch.setattr(llm, "_anthropic_client", lambda: pytest.fail("Claude 직접 길로 가면 안 된다"))
    for model in ("openai/gpt-4o-mini", "anthropic/claude-haiku-4.5"):
        llm._call_once({"model": model, "messages": []})
        assert fake.sent["model"] == model
        assert fake.sent["extra_body"] == {"provider": {"require_parameters": True}}


def test_claude_request_shape(monkeypatch):
    """OpenAI 형식 대화를 Claude 요청으로 바꾼다: system 분리(캐시 표시), 도구 정의, 도구 호출과 결과 묶기,
    구조화 출력과 생각 강도는 output_config, 도구를 그만 부르게 하는 tool_choice."""
    fake = _use_claude(monkeypatch, _claude_reply(_text_block("{}")))
    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    tools = [{"type": "function", "function": {"name": "check_cargo", "description": "화물 조회",
                                               "parameters": {"type": "object", "properties": {"bl_ref": {"type": "string"}}}}},
             {"type": "function", "function": {"name": "recall_memo", "parameters": {"type": "object", "properties": {}}}}]
    messages = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "기억"},
        {"role": "user", "content": "자료"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "check_cargo", "arguments": '{"bl_ref": "[BL1]"}'}},
            {"id": "c2", "type": "function", "function": {"name": "recall_memo", "arguments": ""}}]},
        {"role": "tool", "tool_call_id": "c1", "content": '{"ok": true}'},
        {"role": "tool", "tool_call_id": "c2", "content": '{"memo": []}'},
    ]
    llm.chat(messages, model="claude-haiku-5-5", response_format={"type": "json_schema", "json_schema": {
        "name": "x", "strict": True, "schema": schema}}, tools=tools, tool_choice="none", effort="low")
    sent = fake.sent[0]
    assert sent["system"] == [{"type": "text", "text": "SYS", "cache_control": {"type": "ephemeral"}}]
    assert sent["messages"] == [
        {"role": "user", "content": "기억"},
        {"role": "user", "content": "자료"},
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "c1", "name": "check_cargo", "input": {"bl_ref": "[BL1]"}},
            {"type": "tool_use", "id": "c2", "name": "recall_memo", "input": {}}]},
        {"role": "user", "content": [  # 이어진 도구 결과는 user 메시지 하나로
            {"type": "tool_result", "tool_use_id": "c1", "content": '{"ok": true}'},
            {"type": "tool_result", "tool_use_id": "c2", "content": '{"memo": []}'}]},
    ]
    assert sent["tools"] == [
        {"name": "check_cargo", "description": "화물 조회",
         "input_schema": {"type": "object", "properties": {"bl_ref": {"type": "string"}}}},
        {"name": "recall_memo", "description": "", "input_schema": {"type": "object", "properties": {}}}]
    assert sent["tool_choice"] == {"type": "none"}
    assert sent["output_config"] == {"format": {"type": "json_schema", "schema": schema}, "effort": "low"}
    assert sent["max_tokens"] == llm.ANTHROPIC_MAX_TOKENS
    assert not any(key.startswith("_") for key in sent)  # 호출별 상한·생각 강도는 API에 보내지 않는다


def _nodes(schema):
    """스키마 안의 모든 dict 칸을 꺼낸다."""
    if isinstance(schema, dict):
        yield schema
        for value in schema.values():
            yield from _nodes(value)
    elif isinstance(schema, list):
        for value in schema:
            yield from _nodes(value)


@pytest.mark.parametrize("name", ["JUDGE_SCHEMA", "PICK_SCHEMA", "FOLLOW_UP_SCHEMA", "DOC_EXTRACT_SCHEMA",
                                  "MEMORY_SCHEMA", "TITLE_SCHEMA", "GRADE_SCHEMA", "CHAT_ROUTE_SCHEMA",
                                  "CHAT_AGENT_SCHEMA", "PORT_MATCH_SCHEMA"])
def test_claude_schema_has_no_enum_with_type_list(monkeypatch, name):
    """실측(12-03 실제 호출): Claude 구조화 출력은 type이 ["string", "null"]인 칸에 enum을 달면 400으로 거절한다
    ("Enum value 'fine' does not match declared type"). 보낼 때 그런 칸을 anyOf(값 목록 | null)로 바꾼다.
    공용 스키마는 OpenRouter 길도 쓰므로 원본은 그대로 둔다."""
    fake = _use_claude(monkeypatch, _claude_reply(_text_block("{}")))
    schema = getattr(llm, name)
    before = json.dumps(schema, sort_keys=True)
    llm.chat([{"role": "user", "content": "x"}], model="claude-haiku-5-5", response_format={
        "type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}})
    sent = fake.sent[0]["output_config"]["format"]["schema"]
    assert not [n for n in _nodes(sent) if "enum" in n and isinstance(n.get("type"), list)]
    assert json.dumps(schema, sort_keys=True) == before


def test_claude_schema_nullable_enum_becomes_any_of(monkeypatch):
    fake = _use_claude(monkeypatch, _claude_reply(_text_block("{}")))
    schema = {"type": "object", "additionalProperties": False, "required": ["verdict"], "properties": {
        "verdict": {"type": ["string", "null"], "enum": ["fine", "act", None], "description": "등급"}}}
    llm.chat([{"role": "user", "content": "x"}], model="claude-haiku-5-5", response_format={
        "type": "json_schema", "json_schema": {"name": "x", "strict": True, "schema": schema}})
    verdict = fake.sent[0]["output_config"]["format"]["schema"]["properties"]["verdict"]
    assert verdict == {"description": "등급",
                       "anyOf": [{"type": "string", "enum": ["fine", "act"]}, {"type": "null"}]}


def _unions(schema) -> int:
    """Claude가 세는 '합집합 칸' 수: type이 목록이거나 anyOf가 있는 칸."""
    return sum(1 for n in _nodes(schema) if isinstance(n.get("type"), list) or "anyOf" in n)


def test_claude_over_union_limit_uses_blank_strings_and_reads_back_none(monkeypatch):
    """실측(12-03 실제 호출): 합집합 칸이 16개를 넘으면 Claude가 400으로 거절한다 (서류 칸 18개).
    넘을 때만 null 허용 글자 칸을 글자 칸으로 보내고("" = 없음), 받은 답의 ""는 null로 되돌린다. 답 모양은 그대로 강제된다."""
    reply = {key: "" for key in llm.DOC_EXTRACT_SCHEMA["properties"]}
    reply.update(voyage="0012W", doc_kind="bl", to_order_bank=None, incoterm=None)
    fake = _use_claude(monkeypatch, _claude_reply(_text_block(json.dumps(reply))))
    before = json.dumps(llm.DOC_EXTRACT_SCHEMA, sort_keys=True)
    result = llm.chat([{"role": "user", "content": "x"}], model="claude-haiku-5-5", response_format={
        "type": "json_schema", "json_schema": {"name": "doc", "strict": True, "schema": llm.DOC_EXTRACT_SCHEMA}})
    sent = fake.sent[0]["output_config"]["format"]["schema"]
    assert _unions(llm.DOC_EXTRACT_SCHEMA) > llm.CLAUDE_UNION_LIMIT >= _unions(sent)
    assert sent["properties"]["vessel"]["type"] == "string"
    assert "anyOf" in sent["properties"]["doc_kind"]  # 값 목록 칸은 null을 그대로 받는다
    got = json.loads(result.content)
    assert got["vessel"] is None and got["contact_phone"] is None
    assert (got["voyage"], got["doc_kind"], got["to_order_bank"]) == ("0012W", "bl", None)
    assert llm.DocFieldsOutput.model_validate(got).vessel is None
    assert json.dumps(llm.DOC_EXTRACT_SCHEMA, sort_keys=True) == before


def test_claude_under_union_limit_keeps_null_and_empty_string(monkeypatch):
    """한도 안이면 바꾸지 않는다. 빈 글자도 그대로 둔다."""
    schema = {"type": "object", "additionalProperties": False, "required": ["note"],
              "properties": {"note": {"type": ["string", "null"]}}}
    fake = _use_claude(monkeypatch, _claude_reply(_text_block('{"note": ""}')))
    result = llm.chat([{"role": "user", "content": "x"}], model="claude-haiku-5-5", response_format={
        "type": "json_schema", "json_schema": {"name": "x", "strict": True, "schema": schema}})
    assert fake.sent[0]["output_config"]["format"]["schema"] == schema
    assert json.loads(result.content) == {"note": ""}


def test_prebuilt_sdk_models_read_answers_under_frozen_clock(monkeypatch):
    """평가 실행기는 시계를 문항 시각으로 멈춘 채(freezegun) 서버를 부른다. SDK는 답을 읽는 모델을 처음 쓸 때 만드는데,
    그때가 멈춘 시계 안이면 PydanticSchemaGenerationError로 문항이 error가 된다 (12-08 평가 N05 실측).
    멈추기 전에 prebuild_sdk_models()로 다 만들어 두면 멈춘 시계 안에서도 SDK가 답을 읽는다. 진짜 SDK에 가짜 HTTP 답을 준다."""
    llm.prebuild_sdk_models()
    incomplete = [obj for name, module in list(sys.modules.items()) if name.startswith("anthropic.types")
                  for obj in vars(module).values()
                  if isinstance(obj, type) and issubclass(obj, pydantic.BaseModel) and not obj.__pydantic_complete__]
    assert incomplete == []
    body = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
            "content": [{"type": "thinking", "thinking": "x", "signature": "sig"}, {"type": "text", "text": "{}"}],
            "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}}
    real = anthropic.Anthropic
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, json=body))
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: real(http_client=httpx2.Client(transport=transport), **kw))
    monkeypatch.setenv("MARVIA_ANTHROPIC_API_KEY", "test-service-key")
    # 평가 실행기와 같은 제외 목록으로 멈춘다. 빼면 freezegun이 langfuse.api를 훑다가 같은 오류로 멈춘다
    with freeze_time("2026-09-22T03:00:00Z", tick=True, ignore=FREEZE_IGNORE):
        result = llm.chat([{"role": "user", "content": "x"}], model="claude-haiku-5-5")
    assert result.content == "{}" and result.provider == "anthropic"


def test_claude_answer_reads_blocks_by_type(monkeypatch):
    """생각 블록이 앞에 와도 글 블록만 본문으로 읽는다. 원본 블록은 그대로 들고 다닌다."""
    blocks = (_thinking_block(), _text_block('{"a": 1}'))
    _use_claude(monkeypatch, _claude_reply(*blocks))
    result = llm.chat([{"role": "user", "content": "hi"}], model="claude-haiku-5-5")
    assert result.content == '{"a": 1}' and result.tool_calls == [] and result.finish_reason == "stop"
    assert result.raw_content == list(blocks)


def test_claude_tool_use_becomes_tool_call(monkeypatch):
    _use_claude(monkeypatch, _claude_reply(_thinking_block(), _tool_block("tu1", "check_cargo", {"bl_ref": "[BL1]"}),
                                           stop="tool_use"))
    result = llm.chat([{"role": "user", "content": "hi"}], model="claude-haiku-5-5")
    assert result.content is None and result.finish_reason == "tool_calls"
    assert result.tool_calls == [{"id": "tu1", "name": "check_cargo", "arguments": '{"bl_ref": "[BL1]"}',
                                  "extra_content": None}]


def test_claude_blocks_go_back_unchanged(monkeypatch):
    """도구를 부른 Claude 답은 생각 블록까지 고치지 않고 그대로 되돌려 보낸다 (Haiku 5.5: 빼거나 고치면 오류)."""
    raw = [_thinking_block(), _tool_block("tu1", "check_cargo", {})]
    fake = _use_claude(monkeypatch, _claude_reply(_text_block("{}")))
    llm.chat([{"role": "user", "content": "hi"},
              {"role": "assistant", "content": None, "_claude_content": raw,
               "tool_calls": [{"id": "tu1", "type": "function", "function": {"name": "check_cargo", "arguments": "{}"}}]},
              {"role": "tool", "tool_call_id": "tu1", "content": "{}"}], model="claude-haiku-5-5")
    assert fake.sent[0]["messages"][1] == {"role": "assistant", "content": raw}
    assert fake.sent[0]["messages"][1]["content"][0] is raw[0]


def test_openrouter_never_gets_claude_blocks_or_effort(monkeypatch):
    """대체 모델로 OpenRouter에 가도 Claude 원본 블록과 생각 강도는 보내지 않는다."""
    fake = _FakeClient()
    monkeypatch.setattr(llm, "_client", lambda: fake)
    llm.chat([{"role": "user", "content": "hi"},
              {"role": "assistant", "content": "x", "_claude_content": [_text_block("x")]}],
             model="openai/gpt-4o-mini", effort="low")
    assert all("_claude_content" not in m for m in fake.sent["messages"])
    assert not any(key.startswith("_") or key == "output_config" for key in fake.sent)


def test_claude_max_tokens_is_truncated_length(monkeypatch):
    """상한에서 잘린 답은 finish_reason "length"라야 _ask_json이 truncated로 센다."""
    _use_claude(monkeypatch, _claude_reply(_text_block('{"a"'), stop="max_tokens"))
    assert llm.chat([{"role": "user", "content": "hi"}], model="claude-haiku-5-5").finish_reason == "length"


def test_claude_refusal_is_its_own_failure_and_not_retried(monkeypatch):
    """안전 거절은 HTTP 200으로 온다. 형식 오류로 다시 묻지 않게 kind=refusal로 올리고 재시도하지 않는다."""
    fake = _use_claude(monkeypatch, _claude_reply(stop="refusal", category="cyber"), _claude_reply(_text_block("never")))
    with pytest.raises(llm.LLMError) as e:
        llm.chat([{"role": "user", "content": "hi"}], model="claude-haiku-5-5")
    assert e.value.kind == "refusal" and "cyber" in str(e.value) and len(fake.sent) == 1


def test_claude_overload_529_is_retried(monkeypatch):
    """Anthropic 과부하(529)는 500·503처럼 한 번 더 부른다."""
    overloaded = anthropic.APIStatusError("overloaded", body=None, response=httpx2.Response(
        529, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")))
    fake = _use_claude(monkeypatch, overloaded, _claude_reply(_text_block("ok")))
    result = llm.chat([{"role": "user", "content": "hi"}], model="claude-haiku-5-5")
    assert result.content == "ok" and result.attempts == 2 and len(fake.sent) == 2


def test_claude_tokens_and_cost(monkeypatch):
    """입력 토큰은 캐시 포함 전체로 세고(하루 한도와 같은 뜻), 금액은 단가표로 계산한다.
    Haiku 5.5: 입력 0.10, 캐시 읽기 0.01, 출력 0.50 (100만 토큰당 USD)."""
    _use_claude(monkeypatch, _claude_reply(_text_block("{}"), usage=_claude_usage(fresh=1000, read=9000, write=0, output=500)))
    result = llm.chat([{"role": "user", "content": "hi"}], model="claude-haiku-5-5")
    assert (result.prompt_tokens, result.cached_tokens, result.completion_tokens) == (10000, 9000, 500)
    assert result.cost == pytest.approx((1000 * 0.10 + 9000 * 0.01 + 500 * 0.50) / 1_000_000)


def test_claude_cost_long_prompt_and_unknown_model():
    """입력이 10만 토큰을 넘으면 Haiku 5.5의 비싼 단가표, 캐시 쓰기는 입력 단가의 1.25배. 표에 없는 모델은 None."""
    usage = _claude_usage(fresh=100_000, write=20_000, read=0, output=1000)
    assert llm._claude_cost("claude-haiku-5-5", usage) == pytest.approx(
        (100_000 * 0.50 + 20_000 * 0.50 * 1.25 + 1000 * 2.50) / 1_000_000)
    assert llm._claude_cost("claude-unknown-9", usage) is None


def test_claude_missing_key_is_llm_error(monkeypatch):
    """MARVIA_ANTHROPIC_API_KEY가 없으면 OpenRouter 키가 없을 때와 같이 LLMError. 라우터가 partial로 받는다.
    SDK와 Claude Code가 기본으로 읽는 ANTHROPIC_API_KEY만 있어도 쓰지 않는다 (다른 도구의 키를 집지 않게)."""
    monkeypatch.delenv("MARVIA_ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-other-tool-key")
    with pytest.raises(llm.LLMError, match="MARVIA_ANTHROPIC_API_KEY"):  # 부르기 전에 막힌다 (네트워크 401이 아니라)
        llm.chat([{"role": "user", "content": "hi"}], model="claude-haiku-5-5")


def test_claude_client_uses_only_the_service_key_and_fixed_url(monkeypatch):
    """서비스는 Console API 키(MARVIA_ANTHROPIC_API_KEY)만 쓴다. 다른 키(ANTHROPIC_API_KEY)·로그인 정보(ANTHROPIC_AUTH_TOKEN)나
    다른 주소(ANTHROPIC_BASE_URL)가 환경에 있어도 따라가지 않는다. SDK 재시도는 끈다 (재시도는 chat() 한 곳)."""
    monkeypatch.setenv("MARVIA_ANTHROPIC_API_KEY", "test-service-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-other-tool-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "test-other-login")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.invalid")
    client = llm._anthropic_client()
    assert client.api_key == "test-service-key" and client.auth_token is None
    assert str(client.base_url).startswith("https://api.anthropic.com")
    assert client.max_retries == 0


def test_openrouter_does_not_add_reasoning_tokens(monkeypatch):
    """OpenRouter는 OpenAI 방식대로 completion_tokens에 이미 포함돼 있어 더하지 않는다 (두 번 세지 않게)."""
    monkeypatch.setattr(llm, "_client", lambda: _FakeClient(usage=_usage(14, 219, 191)))
    result = llm._call_once({"model": "openai/gpt-4o-mini", "messages": []})
    assert result.completion_tokens == 219


def test_cached_tokens_are_read_from_prompt_details(monkeypatch):
    """OpenRouter는 캐시에서 읽은 입력 토큰을 prompt_tokens_details.cached_tokens에서 꺼낸다 (4,348 중 3,514)."""
    usage = SimpleNamespace(prompt_tokens=4348, completion_tokens=238, completion_tokens_details=None,
                            prompt_tokens_details=SimpleNamespace(cached_tokens=3514))
    monkeypatch.setattr(llm, "_client", lambda: _FakeClient(usage=usage))
    result = llm._call_once({"model": "openai/gpt-4o-mini", "messages": []})
    assert (result.prompt_tokens, result.cached_tokens) == (4348, 3514)


def test_no_cache_details_means_none(monkeypatch):
    """첫 호출처럼 캐시 정보가 없으면 None. 0과 구분한다 (캐시 칸이 아예 안 온 것)."""
    monkeypatch.setattr(llm, "_client", lambda: _FakeClient(usage=_usage(14, 28, 0)))
    assert llm._call_once({"model": "openai/gpt-4o-mini", "messages": []}).cached_tokens is None


@pytest.mark.parametrize("status, kind", [(429, "rate_limited"), (503, "overloaded"), (500, "overloaded"),
                                          (529, "overloaded"), (401, "auth"), (403, "auth"), (400, "bad_request")])
def test_http_status_maps_to_failure_kind(status, kind):
    """로그에 남길 LLM 실패 종류. 해결책이 종류마다 달라서 코드 대신 이름으로 나눈다."""
    assert llm._status_kind(status) == kind


def test_missing_model_is_not_configured(monkeypatch):
    monkeypatch.delenv("LLM_MODEL", raising=False)
    with pytest.raises(llm.LLMError) as e:
        llm.chat([{"role": "user", "content": "hi"}])
    assert e.value.kind == "not_configured"


def test_answer_without_message_is_empty_not_crash(monkeypatch):
    """Gemini가 생각 토큰으로 한도를 다 쓰면 message 없이 finish_reason=length만 온다 (실패 훈련 judge_truncated).
    전에는 msg.tool_calls에서 AttributeError로 죽어 라우터가 못 잡고 500이 났다. 빈 답으로 받아 truncated로 가게 한다."""
    fake = _FakeClient()
    fake.chat.completions.create = lambda **kwargs: SimpleNamespace(
        choices=[SimpleNamespace(message=None, finish_reason="length")], usage=None,
        model=kwargs["model"], id="req-1", model_extra={})
    monkeypatch.setattr(llm, "_client", lambda: fake)

    result = llm._call_once({"model": "google/gemini-3.5-flash-lite", "messages": []})

    assert result.content is None and result.tool_calls == [] and result.finish_reason == "length"
