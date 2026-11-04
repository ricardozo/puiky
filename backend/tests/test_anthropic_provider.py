"""Proveedor Claude y respaldo a Qwen: sin red, con un cliente falso."""

from types import SimpleNamespace as NS

import pytest

from app.nlu.anthropic_provider import (
    AnthropicLLMProvider,
    FallbackLLMProvider,
    LLMUnavailable,
    _mensajes_a_anthropic,
    _tools_a_anthropic,
)
from app.nlu.provider import LLMResponse
from app.nlu.tools import openai_tools


class _ClienteFalso:
    def __init__(self, resp=None, error=None):
        self.llamadas: list[dict] = []
        self._resp, self._error = resp, error
        self.messages = NS(create=self._create)

    def _create(self, **kw):
        self.llamadas.append(kw)
        if self._error:
            raise self._error
        return self._resp


def _resp(content, stop="end_turn"):
    usage = NS(
        input_tokens=100,
        output_tokens=20,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=7000,
    )
    return NS(content=content, stop_reason=stop, usage=usage)


def test_conversion_mensajes_con_tools() -> None:
    msgs = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "gasté 20 mil"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_0", "type": "function",
                 "function": {"name": "registrar_gasto", "arguments": {"monto": 20000}}},
                {"id": "call_1", "type": "function",
                 "function": {"name": "consultar_saldo", "arguments": {}}},
            ],
        },
        {"role": "tool", "tool_call_id": "call_0", "content": '{"ok":true}'},
        {"role": "tool", "tool_call_id": "call_1", "content": '{"ok":true}'},
    ]
    system, out = _mensajes_a_anthropic(msgs)
    assert system == "SYS"
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    # assistant sin texto: solo bloques tool_use (no hay bloque de texto vacío)
    assert [b["type"] for b in out[1]["content"]] == ["tool_use", "tool_use"]
    assert out[1]["content"][0]["input"] == {"monto": 20000}
    # los dos resultados viajan juntos en un único mensaje de usuario
    assert [b["type"] for b in out[2]["content"]] == ["tool_result", "tool_result"]


def test_tools_formato_claude_y_cache_en_el_ultimo() -> None:
    tools = _tools_a_anthropic(openai_tools(), "5m")
    assert all({"name", "description", "input_schema"} <= set(t) for t in tools)
    assert "cache_control" in tools[-1]
    assert all("cache_control" not in t for t in tools[:-1])


def test_chat_parsea_texto_y_tool_calls_y_manda_cache() -> None:
    cli = _ClienteFalso(
        _resp([
            NS(type="text", text="Listo"),
            NS(type="tool_use", name="registrar_gasto", input={"monto": 5}),
        ])
    )
    p = AnthropicLLMProvider("k", "claude-sonnet-5-5", client=cli, precios={"input": 2})
    r = p.chat([{"role": "system", "content": "S"}, {"role": "user", "content": "hola"}],
               openai_tools())
    assert r.content == "Listo"
    assert r.tool_calls[0].name == "registrar_gasto"
    assert r.tool_calls[0].arguments == {"monto": 5}
    kw = cli.llamadas[0]
    assert kw["system"][0]["cache_control"]["type"] == "ephemeral"
    assert "tool_choice" not in kw
    assert kw["extra_body"]["thinking"] == {"type": "between_tools"}


def test_segunda_pasada_sin_tools_reenvia_tools_y_prohibe_usarlas() -> None:
    cli = _ClienteFalso(_resp([NS(type="text", text="ok")]))
    p = AnthropicLLMProvider("k", "m", client=cli)
    p.chat([{"role": "user", "content": "x"}], [])
    kw = cli.llamadas[0]
    assert kw["tools"] and kw["tool_choice"] == {"type": "none"}


def test_error_y_refusal_se_convierten_en_no_disponible() -> None:
    p = AnthropicLLMProvider("k", "m", client=_ClienteFalso(error=RuntimeError("boom")))
    with pytest.raises(LLMUnavailable):
        p.chat([{"role": "user", "content": "x"}], [])
    p = AnthropicLLMProvider("k", "m", client=_ClienteFalso(_resp([], stop="refusal")))
    with pytest.raises(LLMUnavailable):
        p.chat([{"role": "user", "content": "x"}], [])


class _Prov:
    def __init__(self, texto=None, falla=None):
        self.n, self._texto, self._falla = 0, texto, falla

    def chat(self, messages, tools):
        self.n += 1
        if self._falla:
            raise LLMUnavailable(self._falla)
        return LLMResponse(content=self._texto)


def test_fallback_usa_qwen_y_no_insiste_si_falta_saldo() -> None:
    claude, qwen = _Prov(falla="BadRequestError: credit balance is too low"), _Prov("qwen")
    fb = FallbackLLMProvider(claude, qwen, cooldown=60)
    assert fb.chat([], []).content == "qwen"
    assert fb.chat([], []).content == "qwen"
    assert claude.n == 1  # el segundo mensaje ni intentó Claude (cooldown)


def test_fallback_transitorio_reintenta_claude_en_el_siguiente() -> None:
    claude, qwen = _Prov(falla="APITimeoutError: timeout"), _Prov("qwen")
    fb = FallbackLLMProvider(claude, qwen)
    fb.chat([], [])
    fb.chat([], [])
    assert claude.n == 2


def test_fallback_prefiere_claude_si_responde() -> None:
    claude, qwen = _Prov("claude"), _Prov("qwen")
    assert FallbackLLMProvider(claude, qwen).chat([], []).content == "claude"
    assert qwen.n == 0
