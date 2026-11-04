"""Proveedor de LLM con Claude (API de Anthropic) y respaldo automático a Qwen.

- AnthropicLLMProvider: traduce el formato interno del orquestador (estilo
  Ollama/OpenAI: mensajes `system|user|assistant|tool`, tools `{"type":"function"}`)
  al de la Messages API de Claude, con prompt caching sobre tools + system.
- FallbackLLMProvider: si Claude falla (sin saldo, sin red, rechazo, 5xx), la
  petición se atiende con el proveedor local (Qwen) sin que el usuario lo note.

Cada llamada deja una línea `LLM_USAGE ...` en el log con tokens y costo estimado,
para medir cuánto gasta Puiky de verdad (`docker compose logs app | grep LLM_USAGE`).
"""

from __future__ import annotations

import logging
import time
from typing import Any

from app.nlu.provider import LLMProvider, LLMResponse, ToolCall

log = logging.getLogger("puiky.llm")
# uvicorn solo muestra WARNING+ de los loggers propios: sin handler propio, las
# líneas LLM_USAGE (INFO) se perdían y no se podía medir el gasto.
if not log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s %(name)s %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)
    log.propagate = False


class LLMUnavailable(Exception):
    """Claude no pudo atender la petición (la capa de respaldo debe tomar el relevo)."""


def _tools_a_anthropic(tools: list[dict], ttl: str) -> list[dict]:
    """Formato OpenAI → Claude. El último tool lleva el punto de caché: cachea
    todas las herramientas (el bloque más grande y más estable del prompt)."""
    out: list[dict] = []
    for t in tools:
        f = t["function"]
        out.append(
            {
                "name": f["name"],
                "description": f.get("description", ""),
                "input_schema": f.get("parameters") or {"type": "object", "properties": {}},
            }
        )
    if out:
        out[-1]["cache_control"] = {"type": "ephemeral", "ttl": ttl}
    return out


def _mensajes_a_anthropic(messages: list[dict]) -> tuple[str, list[dict]]:
    """Separa el system y convierte turnos/tool calls/resultados al formato Claude.

    Los resultados de varias tools consecutivas van juntos en UN mensaje de
    usuario (requisito de la API para no romper el uso paralelo de tools)."""
    system_parts: list[str] = []
    out: list[dict] = []

    def _agregar(rol: str, bloques: list[dict]) -> None:
        if not bloques:
            return
        if out and out[-1]["role"] == rol:
            out[-1]["content"].extend(bloques)
        else:
            out.append({"role": rol, "content": bloques})

    for m in messages:
        rol = m.get("role")
        if rol == "system":
            if m.get("content"):
                system_parts.append(m["content"])
        elif rol == "user":
            if m.get("content"):
                _agregar("user", [{"type": "text", "text": m["content"]}])
        elif rol == "assistant":
            if m.get("raw"):
                # Bloques nativos de Claude del turno en curso (incluido el
                # thinking): se devuelven tal cual, como exige la API.
                _agregar("assistant", list(m["raw"]))
                continue
            bloques: list[dict] = []
            if m.get("content"):
                bloques.append({"type": "text", "text": m["content"]})
            for tc in m.get("tool_calls") or []:
                fn = tc["function"]
                bloques.append(
                    {
                        "type": "tool_use",
                        "id": tc["id"],
                        "name": fn["name"],
                        "input": fn.get("arguments") or {},
                    }
                )
            _agregar("assistant", bloques)
        elif rol == "tool":
            _agregar(
                "user",
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": m["tool_call_id"],
                        "content": m.get("content") or "",
                        **({"is_error": True} if m.get("is_error") else {}),
                    }
                ],
            )
    return "\n\n".join(system_parts), out


def _cachear_ultimo(msgs: list[dict], ttl: str) -> list[dict]:
    """Punto de caché en el último bloque: en el bucle del agente, cada vuelta
    reutiliza todo lo anterior (historial + resultados) en vez de pagarlo."""
    if not msgs or not msgs[-1]["content"]:
        return msgs
    ultimo = dict(msgs[-1])
    bloques = list(ultimo["content"])
    if bloques[-1].get("type") in ("text", "tool_result"):
        bloques[-1] = {**bloques[-1], "cache_control": {"type": "ephemeral", "ttl": ttl}}
    ultimo["content"] = bloques
    return msgs[:-1] + [ultimo]


def _bloque_a_dict(b: Any) -> dict:
    """Bloque de respuesta del SDK → dict reenviable a la API."""
    if isinstance(b, dict):
        return b
    if hasattr(b, "model_dump"):
        return b.model_dump(exclude_none=True)
    return dict(vars(b))


class AnthropicLLMProvider:
    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        effort: str = "medium",
        max_tokens: int = 2048,
        cache_ttl: str = "5m",
        precios: dict[str, float] | None = None,
        client: Any = None,
    ) -> None:
        if client is None:
            import anthropic  # import perezoso: solo si se usa este backend

            # max_retries=1: ante una caída preferimos pasar pronto a Qwen.
            client = anthropic.Anthropic(api_key=api_key, timeout=60.0, max_retries=1)
        self._client = client
        self._model = model
        self._effort = effort
        self._max_tokens = max_tokens
        self._ttl = cache_ttl
        # USD por millón de tokens
        self._precios = precios or {}

    def chat(self, messages: list[dict], tools: list[dict]) -> LLMResponse:
        system, msgs = _mensajes_a_anthropic(messages)
        tool_choice: dict | None = None
        if not tools:
            # Segunda pasada (solo redactar). La API exige declarar las tools si el
            # historial trae tool_use/tool_result; se reenvían las mismas (así
            # además se reutiliza el caché) y se prohíbe llamarlas.
            from app.nlu.tools import openai_tools

            tools = openai_tools()
            tool_choice = {"type": "none"}

        kwargs: dict[str, Any] = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "system": [
                {
                    "type": "text",
                    "text": system,
                    "cache_control": {"type": "ephemeral", "ttl": self._ttl},
                }
            ],
            "messages": _cachear_ultimo(msgs, self._ttl),
            "tools": _tools_a_anthropic(tools, self._ttl),
            # Sonnet 5.5: sin razonamiento largo (rápido y barato; la tarea es
            # elegir tools). `between_tools` no admite otros campos y exige
            # effort ≤ high. Va por extra_body para no depender de la versión del SDK.
            "extra_body": {
                "thinking": {"type": "between_tools"},
                "output_config": {"effort": self._effort},
            },
        }
        if tool_choice:
            kwargs["tool_choice"] = tool_choice

        t0 = time.monotonic()
        try:
            resp = self._client.messages.create(**kwargs)
        except Exception as e:  # SDK: errores tipados; aquí todo cuenta como "no disponible"
            raise LLMUnavailable(f"{type(e).__name__}: {e}") from e

        if getattr(resp, "stop_reason", None) == "refusal":
            raise LLMUnavailable("Claude rechazó la petición (refusal)")

        self._registrar_uso(resp, time.monotonic() - t0)

        texto: list[str] = []
        calls: list[ToolCall] = []
        raw: list[dict] = []
        for b in resp.content:
            if b.type == "text":
                texto.append(b.text)
            elif b.type == "tool_use":
                calls.append(
                    ToolCall(
                        name=b.name,
                        arguments=dict(b.input or {}),
                        id=getattr(b, "id", None),
                    )
                )
            raw.append(_bloque_a_dict(b))
        contenido = "".join(texto).strip() or None
        return LLMResponse(
            content=contenido, tool_calls=calls, raw=raw, proveedor="claude"
        )

    def _registrar_uso(self, resp: Any, segundos: float) -> None:
        u = resp.usage
        entrada = getattr(u, "input_tokens", 0) or 0
        salida = getattr(u, "output_tokens", 0) or 0
        c_escrito = getattr(u, "cache_creation_input_tokens", 0) or 0
        c_leido = getattr(u, "cache_read_input_tokens", 0) or 0
        p = self._precios
        usd = (
            entrada * p.get("input", 0)
            + salida * p.get("output", 0)
            + c_escrito * p.get("cache_write", 0)
            + c_leido * p.get("cache_read", 0)
        ) / 1_000_000
        log.info(
            "LLM_USAGE model=%s in=%d cache_write=%d cache_read=%d out=%d "
            "usd=%.5f secs=%.1f",
            self._model, entrada, c_escrito, c_leido, salida, usd, segundos,
        )


class FallbackLLMProvider:
    """Prueba el proveedor primario; si no está disponible, usa el de respaldo.

    Si el fallo parece persistente (clave inválida, sin saldo), no se insiste con
    el primario durante `cooldown` segundos para no sumar latencia a cada mensaje."""

    def __init__(
        self, primary: LLMProvider, fallback: LLMProvider, cooldown: float = 300.0
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._cooldown = cooldown
        self._skip_until = 0.0

    def chat(self, messages: list[dict], tools: list[dict]) -> LLMResponse:
        if time.monotonic() >= self._skip_until:
            try:
                return self._primary.chat(messages, tools)
            except LLMUnavailable as e:
                msg = str(e).lower()
                persistente = any(
                    k in msg
                    for k in ("authentication", "permission", "credit", "balance", "billing")
                )
                if persistente:
                    self._skip_until = time.monotonic() + self._cooldown
                log.warning(
                    "Claude no disponible, uso Qwen%s: %s",
                    f" (sin reintentar Claude por {self._cooldown:.0f}s)" if persistente else "",
                    e,
                )
        return self._fallback.chat(messages, tools)
