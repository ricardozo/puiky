"""Tests del agente (sin BD ni modelo): mapa de funciones, atajos, memoria y
el bucle de varios pasos con un proveedor guionado."""

from unittest.mock import MagicMock

import pytest

from app.nlu import agente, atajos, catalogo, memoria
from app.nlu.anthropic_provider import _cachear_ultimo, _mensajes_a_anthropic
from app.nlu.provider import LLMResponse, ToolCall
from app.nlu.tools import TOOLS, openai_tools


# --- Mapa de funciones -------------------------------------------------------


def test_cada_herramienta_esta_en_un_modulo() -> None:
    nombres = {t.name for t in TOOLS}
    en_mapa = [h for m in catalogo.MODULOS for h in m.herramientas]
    assert len(en_mapa) == len(set(en_mapa)), "una herramienta está en dos módulos"
    assert nombres == set(en_mapa)


def test_consultas_pertenecen_a_su_modulo() -> None:
    for m in catalogo.MODULOS:
        assert m.consultas <= set(m.herramientas), m.clave


def test_detectar_modulos() -> None:
    assert "mercado" in catalogo.detectar_modulos("agrega jabón a la lista")
    assert "finanzas" in catalogo.detectar_modulos("gasté 20 mil en almuerzo")
    assert "tareas" in catalogo.detectar_modulos("arranca el pomodoro en informe")


# --- Atajos -------------------------------------------------------------------


@pytest.mark.parametrize(
    "texto,productos",
    [
        ("Agrega bolsas para basura a la lista.", ["bolsas para basura"]),
        ("añade estropajo, jabón de ropa y jabón de manos a la lista de mercado", ["estropajo", "jabón de ropa", "jabón de manos"]),
        ("pon leche en la lista del súper", ["leche"]),
    ],
)
def test_atajo_agregar(texto: str, productos: list[str]) -> None:
    a = atajos.resolver(texto)
    assert a is not None
    assert a.llamadas[0].name == "agregar_a_lista"
    assert a.llamadas[0].arguments["productos"] == productos


@pytest.mark.parametrize(
    "texto", ["Muestra la lista acá.", "muéstrame el estado de la lista de mercado", "¿qué hay en la lista?"]
)
def test_atajo_ver_lista(texto: str) -> None:
    a = atajos.resolver(texto)
    assert a is not None and a.llamadas[0].name == "ver_lista_compra"


@pytest.mark.parametrize(
    "texto",
    [
        "Añadir estropajo, añadir jabón de ropa, añadir jabón de manos.",  # sin «lista»: decide el modelo
        "gasté 20 mil en mercado",
        "agrega una tarea a la lista de pendientes del proyecto",
    ],
)
def test_sin_atajo(texto: str) -> None:
    a = atajos.resolver(texto)
    assert a is None or a.llamadas[0].name != "ver_lista_compra"
    if a is not None:  # «...a la lista de pendientes del proyecto» no debe atajarse
        pytest.fail(f"atajó «{texto}» como {a.llamadas[0].name}")


# --- Memoria ------------------------------------------------------------------


def test_sanear_quita_huerfanos() -> None:
    msgs = [
        {"role": "assistant", "content": "hola"},  # no puede abrir la conversación
        {"role": "user", "content": "agrega leche"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "a", "type": "function", "function": {"name": "x", "arguments": {}}},
                {"id": "b", "type": "function", "function": {"name": "y", "arguments": {}}},
            ],
        },
        {"role": "tool", "tool_call_id": "a", "content": "{}"},
        {"role": "tool", "tool_call_id": "zzz", "content": "{}"},
    ]
    out = memoria._sanear(msgs)
    assert out[0]["role"] == "user"
    assert [c["id"] for c in out[1]["tool_calls"]] == ["a"]
    assert [m.get("tool_call_id") for m in out if m["role"] == "tool"] == ["a"]


# --- Bucle --------------------------------------------------------------------


class Guion:
    """Proveedor que responde una secuencia fija y registra lo que recibe."""

    def __init__(self, respuestas: list[LLMResponse]) -> None:
        self.respuestas = list(respuestas)
        self.llamadas: list[tuple[list[dict], list[dict]]] = []

    def chat(self, messages, tools):
        self.llamadas.append(([dict(m) for m in messages], tools))
        return self.respuestas.pop(0)


def _turno(texto: str) -> agente._Turno:
    msg = {"role": "user", "content": texto}
    return agente._Turno(texto=texto, user_msg=msg, user_msg_envio=msg)


@pytest.fixture
def dispatch_falso(monkeypatch):
    llamadas = []

    def falso(db, name, args):
        llamadas.append(name)
        if name == "ver_lista_compra":
            return {"ok": True, "hay_compra_en_curso": True, "items": [{"producto": "jabón", "comprado": False}]}
        if name == "eliminar_tarea":
            return {"ok": True, "confirmar": {"tipo": "task", "id": "1", "que": "la tarea"}}
        return {"ok": True}

    monkeypatch.setattr(agente, "dispatch", falso)
    return llamadas


def test_bucle_encadena_varios_pasos(dispatch_falso) -> None:
    """El caso real que falló: agregar y LUEGO mostrar la lista, en un turno."""
    p = Guion(
        [
            LLMResponse(tool_calls=[ToolCall("agregar_a_lista", {"productos": ["jabón"]}, id="t1")], raw=[{"type": "tool_use", "id": "t1"}]),
            LLMResponse(content="Consulto la lista", tool_calls=[ToolCall("ver_lista_compra", {}, id="t2")]),
            LLMResponse(content="Tu lista:\n• jabón"),
        ]
    )
    turno = _turno("agrega jabón y muéstrame la lista")
    r = agente._bucle(MagicMock(), p, "sys", [], turno, openai_tools(), 8, local=False)
    assert r == "Tu lista:\n• jabón"
    assert dispatch_falso == ["agregar_a_lista", "ver_lista_compra"]
    # Las herramientas siguen disponibles en cada vuelta (antes se prohibían).
    assert all(tools for _, tools in p.llamadas)
    # El id y los bloques nativos de Claude vuelven sin cambios.
    segunda = p.llamadas[1][0]
    asist = [m for m in segunda if m["role"] == "assistant"][0]
    assert asist["raw"] == [{"type": "tool_use", "id": "t1"}]
    assert [m for m in segunda if m["role"] == "tool"][0]["tool_call_id"] == "t1"


def test_bucle_corta_en_confirmacion(dispatch_falso) -> None:
    p = Guion([LLMResponse(tool_calls=[ToolCall("eliminar_tarea", {"tarea": "x"})])])
    turno = _turno("borra la tarea x")
    agente._bucle(MagicMock(), p, "sys", [], turno, openai_tools(), 8, local=False)
    assert len(p.llamadas) == 1
    assert turno.confirmaciones_pendientes()


def test_bucle_limite_de_pasos(dispatch_falso) -> None:
    sigue = LLMResponse(tool_calls=[ToolCall("ver_lista_compra", {})])
    p = Guion([sigue, sigue, LLMResponse(content="resumen final")])
    turno = _turno("muéstrame la lista")
    r = agente._bucle(MagicMock(), p, "sys", [], turno, openai_tools(), 2, local=True)
    assert r == "resumen final"
    assert p.llamadas[-1][1] == []  # la última vuelta ya sin herramientas


def test_bucle_local_rescata_tool_call_en_texto(dispatch_falso) -> None:
    p = Guion(
        [
            LLMResponse(content='{"name": "ver_lista_compra", "arguments": {}}'),
            LLMResponse(content="Listo"),
        ]
    )
    turno = _turno("muéstrame la lista")
    agente._bucle(MagicMock(), p, "sys", [], turno, openai_tools(), 3, local=True)
    assert dispatch_falso == ["ver_lista_compra"]


def test_turno_para_memoria_no_guarda_el_estado() -> None:
    t = agente._Turno(
        texto="hola",
        user_msg={"role": "user", "content": "hola\n[ahora: x]"},
        user_msg_envio={"role": "user", "content": "hola\n[ahora: x]\n[estado: lista…]"},
    )
    mem = t.para_memoria("¡Hola!")
    assert "[estado" not in mem[0]["content"]
    assert mem[-1] == {"role": "assistant", "content": "¡Hola!"}


# --- Conversión a Claude --------------------------------------------------------


def test_anthropic_reenvia_raw_y_cachea_ultimo() -> None:
    raw = [{"type": "thinking", "thinking": "", "signature": "s"}, {"type": "tool_use", "id": "t1", "name": "x", "input": {}}]
    _, msgs = _mensajes_a_anthropic(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hola"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "x", "arguments": {}}}], "raw": raw},
            {"role": "tool", "tool_call_id": "t1", "content": "{}"},
        ]
    )
    assert msgs[1]["content"] == raw
    cache = _cachear_ultimo(msgs, "5m")
    assert cache[-1]["content"][-1]["cache_control"]["type"] == "ephemeral"
    assert "cache_control" not in msgs[-1]["content"][-1]  # no muta el original


def test_atajo_en_contexto_de_mercado() -> None:
    t = "Añadir estropajo, añadir jabón de ropa, añadir jabón de manos."
    assert atajos.resolver(t) is None  # sin contexto, decide el modelo
    a = atajos.resolver(t, contexto_mercado=True)
    assert a is not None
    assert a.llamadas[0].arguments["productos"] == ["estropajo", "jabón de ropa", "jabón de manos"]
    assert atajos.resolver("agrega una tarea de llamar al banco", contexto_mercado=True) is None
    assert atajos.resolver("añade 20 mil de gasto", contexto_mercado=True) is None


def test_qwen_crear_producto_se_vuelve_lista() -> None:
    from app.nlu.orchestrator import _corregir_tool_calls

    calls = [ToolCall("crear_producto_mercado", {"nombre": "estropajo"}), ToolCall("crear_producto_mercado", {"nombre": "jabón"})]
    out = _corregir_tool_calls("añadir estropajo, añadir jabón", calls)
    assert [c.name for c in out] == ["agregar_a_lista"]
    assert out[0].arguments["productos"] == ["estropajo", "jabón"]
    # Si piden el catálogo explícitamente, se respeta.
    out = _corregir_tool_calls("crea el producto estropajo en el catálogo", calls[:1])
    assert out[0].name == "crear_producto_mercado"


def test_limpia_bloques_de_contexto() -> None:
    assert agente._CONTEXTO.sub("", "Listo [ahora: 2026-11-04T11:35-05:00]").strip() == "Listo"


def test_atajo_para_la_tarea_detiene_el_cronometro():
    from app.nlu.atajos import resolver

    for t in ("para la tarea", "Para el pomodoro.", "detén el cronómetro"):
        a = resolver(t)
        assert a is not None and a.llamadas[0].name == "parar_tiempo", t
    assert resolver("para la tarea de mañana agrega leche") is None


def test_memoria_notifier_envia_aunque_anotar_falle():
    import asyncio

    from app.scheduler.notifier import CollectorNotifier, MemoriaNotifier

    inner = CollectorNotifier()
    # Esquema inexistente: anotar falla, pero el aviso sí sale.
    asyncio.run(MemoriaNotifier(inner, "no_existe").send(1, "hola"))
    assert inner.enviados == [(1, "hola")]
