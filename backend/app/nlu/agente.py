"""El agente de Puiky: entiende lo que pides y actúa sobre toda la app.

Reemplaza la «ronda única» del orquestador original por un BUCLE: el modelo
llama herramientas, ve los resultados y sigue hasta terminar el pedido (p. ej.
«agrega jabón y muéstrame la lista» = agregar → ver la lista → responder).

Dos perfiles sobre el mismo bucle, la misma memoria y el mismo mapa de
funciones (`catalogo.py`):

- **Completo (Claude):** ve todas las herramientas, un prompt que describe la
  app y el estado actual, y hasta `agente_max_pasos` rondas.
- **Local (Qwen):** respaldo cuando Claude no responde. Para un modelo pequeño
  se le facilita el trabajo: atajos deterministas para los comandos más
  comunes, solo las herramientas de los módulos que tocan el mensaje, un prompt
  corto, pocas rondas y las correcciones deterministas de sus fallos conocidos.

La memoria es persistente (`memoria.py`): se guarda el turno completo, con las
herramientas llamadas y lo que devolvieron, no solo el texto.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.finances import Account, Category
from app.models.market import MarketProduct
from app.models.notebooks import Notebook
from app.models.portfolios import Portfolio
from app.models.projects import Project
from app.models.responsibilities import Responsibility
from app.nlu import atajos, catalogo, memoria
from app.nlu.anthropic_provider import LLMUnavailable
from app.nlu.orchestrator import (
    _PEGADO,
    Accion,
    InterpretResult,
    _confirmacion_dinero,
    _confirmacion_fallback,
    _corregir_magnitud,
    _corregir_tool_calls,
    _respuesta_no_confiable,
    _tool_calls_desde_texto,
)
from app.nlu.provider import LLMProvider, ToolCall, get_proveedores
from app.nlu.tools import dispatch, openai_tools
from app.timeutils import now_local

log = logging.getLogger("puiky.agente")
if not log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s %(name)s %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)
    log.propagate = False

_DINERO = {"registrar_gasto", "registrar_ingreso", "transferir", "consultar_saldo"}
_CONTEXTO = re.compile(r"\[(?:ahora|estado):[^\]]*\]")
_LINK_MD = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
# Hasta cuándo (time.monotonic) no se intenta Claude tras una falla persistente.
_saltar_claude_hasta = [0.0]


# ---------------------------------------------------------------------------
# Contexto: lo que el modelo necesita saber de la app y del usuario
# ---------------------------------------------------------------------------


def _nombres(db: Session, stmt) -> str:
    try:
        return ", ".join(x for x in db.execute(stmt).scalars()) or "(ninguno)"
    except Exception:
        db.rollback()
        return "(no disponible)"


def _entidades(db: Session, modulos: list[str] | None = None) -> str:
    """Nombres de las cosas del usuario (para resolver «la cuenta de ahorros»
    sin preguntar). Con `modulos`, solo las de esos módulos (perfil local)."""

    def quiere(*claves: str) -> bool:
        return modulos is None or any(c in modulos for c in claves)

    lineas: list[str] = []
    if quiere("finanzas", "responsabilidades", "mercado"):
        lineas.append(f"- Cuentas: {_nombres(db, select(Account.nombre).order_by(Account.nombre))}")
        lineas.append(
            "- Categorías: "
            + _nombres(
                db,
                select(Category.nombre).where(Category.activa.is_(True)).order_by(Category.nombre),
            )
        )
    if quiere("tareas", "proyectos"):
        lineas.append(
            "- Proyectos activos: "
            + _nombres(
                db,
                select(Project.nombre).where(Project.estado != "terminado").order_by(Project.nombre),
            )
        )
    if quiere("proyectos"):
        lineas.append(f"- Portafolios: {_nombres(db, select(Portfolio.nombre).order_by(Portfolio.nombre))}")
    if quiere("notas"):
        lineas.append(f"- Cuadernos: {_nombres(db, select(Notebook.nombre).order_by(Notebook.nombre))}")
    if quiere("mercado"):
        lineas.append(
            "- Productos de mercado (catálogo): "
            + _nombres(
                db,
                select(MarketProduct.nombre)
                .where(MarketProduct.activo.is_(True))
                .order_by(MarketProduct.nombre),
            )
        )
    if quiere("responsabilidades", "finanzas"):
        lineas.append(
            "- Pagos recurrentes (responsabilidades): "
            + _nombres(db, select(Responsibility.nombre).order_by(Responsibility.nombre))
        )
    return "\n".join(lineas)


def estado_actual(db: Session) -> str:
    """Foto de lo que está pasando AHORA en la app. Va en el mensaje del
    usuario (no en el system) para no romper el caché del prompt."""
    partes: list[str] = []
    try:
        from app.services import market as market_svc

        trip = market_svc.get_open_trip(db)
        if trip is None:
            partes.append("Lista de compra: no hay una en curso.")
        else:
            items = sorted(trip.items, key=lambda i: i.orden)
            pend = [i.nombre for i in items if not i.comprado]
            comp = [i.nombre for i in items if i.comprado]
            txt = f"Lista de compra en curso: {len(items)} productos"
            if pend:
                txt += f"; por comprar: {', '.join(pend)}"
            if comp:
                txt += f"; ya comprados: {', '.join(comp)}"
            partes.append(txt + ".")
    except Exception:
        db.rollback()
    try:
        from app.services import time_entries as time_svc

        e = time_svc.current_entry(db)
        if e is not None:
            minutos = round((now_local() - e.inicio).total_seconds() / 60)
            partes.append(f"Cronómetro corriendo: «{e.tarea}» desde hace {minutos} min.")
    except Exception:
        db.rollback()
    try:
        from app.services import tasks as task_svc

        hoy_fecha = now_local().date()
        foco = [t.titulo for t in task_svc.list_pendientes(db) if t.foco_fecha == hoy_fecha]
        if foco:
            partes.append(f"En foco hoy 🎯: {', '.join(foco)}.")
        hoy = task_svc.list_hoy(db)
        if hoy:
            titulos = ", ".join(t.titulo for t in hoy[:6])
            mas = f" y {len(hoy) - 6} más" if len(hoy) > 6 else ""
            partes.append(f"Tareas vencidas o que vencen hoy ({len(hoy)}): {titulos}{mas}.")
    except Exception:
        db.rollback()
    try:
        from app.services import reminders as rem_svc

        venc = rem_svc.list_due(db)
        if venc:
            partes.append(f"Recordatorios vencidos sin resolver: {len(venc)}.")
    except Exception:
        db.rollback()
    return " ".join(partes)


def _prompt_completo(db: Session) -> str:
    return f"""Eres Puiky, el asistente personal de esta persona: su «segundo cerebro». Te habla por Telegram, WhatsApp o la web, a menudo con notas de voz transcritas automáticamente (puede haber palabras mal transcritas: interprétalas con sentido común). Tu trabajo es ayudarle de verdad, actuando sobre su app con las herramientas.

La app tiene estos módulos:
{catalogo.mapa_para_prompt()}

Las cosas de esta persona:
{_entidades(db)}

Cómo trabajar:
- Responde al ÚLTIMO mensaje. El historial es contexto para entender referencias («eso», «el segundo», «sí»), no una lista de pendientes: no repitas respuestas ni datos de turnos anteriores a menos que te los pidan de nuevo.
- Termina el pedido completo antes de responder. Si te piden varias cosas, hazlas todas. Si para responder necesitas consultar algo, consúltalo con la herramienta en este mismo turno; nunca cierres con «voy a consultar…» o «ahora lo reviso».
- Cuando pidan ver algo («muéstrame la lista», «qué tengo hoy»), muestra el contenido en tu respuesta, no solo un resumen.
- Todo dato o acción que afirmes debe venir de una herramienta (de este turno o de un resultado anterior visible en el historial). Si una herramienta falla, dilo con claridad y propone cómo seguir.
- El estado actual de la app llega al final del mensaje del usuario, entre corchetes, junto con la fecha y hora. Úsalo para no preguntar lo que ya sabes; para cifras exactas (saldos, montos) consulta la herramienta. No lo comentes si no tiene que ver con lo que pidió.
- Convierte «mañana», «el viernes», etc. a fechas ISO 8601 con offset -05:00 a partir de la fecha actual.
- Cambia solo lo que te piden: no toques fechas, estados u otros campos que la persona no mencionó. Si no hay una herramienta para lo que pide, dilo y sugiere hacerlo en la app; no lo aproximes con otra herramienta que haga algo distinto.
- Si una herramienta falla, cuenta el error tal cual; no inventes la causa ni propongas renombrar o cambiar cosas que no te pidieron.
- Un mensaje que empieza con «[Botón]» es algo que la persona ya hizo con un botón del chat: dalo por hecho.
- «[Aviso automático de Puiky]» marca un aviso que Puiky envió solo (pomodoro, recordatorio); la respuesta siguiente es ese aviso. Si la persona contesta corto después de un aviso, casi siempre habla de eso.
- «Para» al inicio de un mensaje suele ser el verbo parar: «para la tarea», «para el pomodoro» = detener el cronómetro.
- Actúa con el valor más razonable cuando falte un detalle menor. Pregunta solo si falta algo esencial o si la acción mueve dinero o borra y hay ambigüedad real.
- Las herramientas de borrar no borran directamente: le muestran al usuario un botón para confirmar. Los gastos muy grandes también piden confirmación.
- Si la persona quiere verlo en la app, o una lista es demasiado larga para el chat, usa abrir_pantalla y comparte el enlace.

Reglas de cada módulo:
{catalogo.reglas_para_prompt()}

Estilo de respuesta: español de Colombia, tuteando, breve y cálido. Es un chat: texto plano, sin tablas ni encabezados; para listas usa viñetas «•», una por línea. Montos con punto de miles: $1.234.567."""


def _prompt_local(db: Session, modulos: list[str]) -> str:
    return f"""Eres Puiky, un asistente personal. Interpretas lo que dice el usuario y usas las herramientas para actuar.
- Responde solo al último mensaje del usuario.
- Si pide varias cosas, llama todas las herramientas necesarias.
- La fecha y hora actual y el estado de la app llegan al final del mensaje, entre corchetes. Convierte «mañana», «el viernes» a fechas ISO 8601 con offset -05:00.
- Pide un dato solo si de verdad falta.
{_entidades(db, modulos)}
Reglas:
{catalogo.reglas_para_prompt(modulos)}
Responde en español, breve, tuteando, confirmando lo hecho con los datos que devolvieron las herramientas."""


# ---------------------------------------------------------------------------
# El bucle
# ---------------------------------------------------------------------------


@dataclass
class _Turno:
    texto: str
    user_msg: dict  # tal como se guarda en memoria (sin el estado)
    user_msg_envio: dict  # tal como se envía (con el estado actual)
    mensajes: list[dict] = field(default_factory=list)  # assistant/tool del turno
    acciones: list[Accion] = field(default_factory=list)

    def para_memoria(self, respuesta: str) -> list[dict]:
        final = {"role": "assistant", "content": respuesta}
        return [self.user_msg, *self.mensajes, final]

    def confirmaciones_pendientes(self) -> bool:
        return any(
            isinstance(a.resultado, dict)
            and (a.resultado.get("confirmar") or a.resultado.get("confirmar_gasto"))
            for a in self.acciones
        )


def _ejecutar(db: Session, tc: ToolCall) -> dict:
    try:
        return dispatch(db, tc.name, tc.arguments)
    except Exception as e:  # nada de lo que haga una herramienta tumba el turno
        db.rollback()
        log.exception("Herramienta %s falló", tc.name)
        return {"ok": False, "error": f"Error interno en {tc.name}: {type(e).__name__}"}


def _registrar_ronda(db: Session, turno: _Turno, content: str | None, calls: list[ToolCall], raw) -> None:
    ids = [tc.id or f"call_{uuid.uuid4().hex[:10]}" for tc in calls]
    msg: dict[str, Any] = {
        "role": "assistant",
        "content": content or "",
        "tool_calls": [
            {"id": i, "type": "function", "function": {"name": tc.name, "arguments": tc.arguments}}
            for i, tc in zip(ids, calls)
        ],
    }
    if raw:
        msg["raw"] = raw
    turno.mensajes.append(msg)
    for i, tc in zip(ids, calls):
        resultado = _ejecutar(db, tc)
        turno.acciones.append(Accion(tool=tc.name, argumentos=tc.arguments, resultado=resultado))
        turno.mensajes.append(
            {
                "role": "tool",
                "tool_call_id": i,
                "content": json.dumps(resultado, ensure_ascii=False, default=str),
                **({"is_error": True} if not resultado.get("ok", True) else {}),
            }
        )


def _bucle(
    db: Session,
    provider: LLMProvider,
    system: str,
    previos: list[dict],
    turno: _Turno,
    tools: list[dict],
    max_pasos: int,
    local: bool,
) -> str:
    def mensajes() -> list[dict]:
        return [{"role": "system", "content": system}, *previos, turno.user_msg_envio, *turno.mensajes]

    for paso in range(max_pasos):
        resp = provider.chat(mensajes(), tools)
        calls = list(resp.tool_calls)
        if local:
            calls = calls or _tool_calls_desde_texto(resp.content)
            if not calls and not turno.acciones and _respuesta_no_confiable(turno.texto, resp.content or ""):
                # El modelo local «afirmó» algo sin ejecutarlo: un reintento.
                resp = provider.chat(mensajes(), tools)
                calls = list(resp.tool_calls) or _tool_calls_desde_texto(resp.content)
                if not calls:
                    return (
                        "No pude procesar eso ahora mismo. Inténtalo de nuevo en un "
                        "momento, o hazlo desde la web."
                    )
            calls = _corregir_tool_calls(turno.texto, calls)
        else:
            for tc in calls:
                _corregir_magnitud(turno.texto, tc)

        if not calls:
            texto = (resp.content or "").strip()
            if local and (not texto or _tool_calls_desde_texto(texto)):
                return _confirmacion_fallback(turno.acciones)
            return texto or _confirmacion_fallback(turno.acciones)

        _registrar_ronda(db, turno, resp.content, calls, resp.raw)

        if turno.confirmaciones_pendientes():
            # Borrados y gastos grandes: el canal muestra los botones; el
            # modelo no debe seguir como si ya estuviera hecho.
            return "Necesito que lo confirmes con el botón."
        if paso == 0 and all(tc.name in _DINERO for tc in calls):
            # Plata: confirmación armada con el resultado real (cifras exactas).
            directa = _confirmacion_dinero(turno.acciones)
            if directa is not None:
                return directa

    # Se acabaron los pasos: una última llamada sin herramientas para resumir.
    final = provider.chat(mensajes(), [])
    texto = (final.content or "").strip()
    if not texto or _tool_calls_desde_texto(texto):
        return _confirmacion_fallback(turno.acciones)
    return texto


# ---------------------------------------------------------------------------
# Perfil local: elegir módulos
# ---------------------------------------------------------------------------


def _modulos_previos(previos: list[dict]) -> list[str]:
    """Módulos que se usaron en el último turno (para «sí», «el segundo»…)."""
    usados: list[str] = []
    for m in reversed(previos):
        if m.get("role") == "user":
            break
        for c in m.get("tool_calls") or []:
            mod = catalogo.modulo_de(c["function"]["name"])
            if mod and mod not in usados:
                usados.append(mod)
    return usados


def _hablando_de_mercado(previos: list[dict]) -> bool:
    """¿El turno anterior fue sobre la lista de compra?"""
    if "mercado" in _modulos_previos(previos):
        return True
    ultimo_user = next((m for m in reversed(previos) if m.get("role") == "user"), None)
    if ultimo_user is None:
        return False
    return "mercado" in catalogo.detectar_modulos(ultimo_user.get("content") or "")


def _elegir_modulos_llm(provider: LLMProvider, texto: str) -> list[str]:
    claves = [m.clave for m in catalogo.MODULOS if m.clave != "general"]
    tool = {
        "type": "function",
        "function": {
            "name": "elegir_modulos",
            "description": "Indica qué módulos de la app necesita el mensaje.",
            "parameters": {
                "type": "object",
                "properties": {"modulos": {"type": "array", "items": {"type": "string", "enum": claves}}},
                "required": ["modulos"],
            },
        },
    }
    lista = "\n".join(f"- {m.clave}: {m.descripcion}" for m in catalogo.MODULOS if m.clave != "general")
    try:
        resp = provider.chat(
            [
                {"role": "system", "content": f"Clasifica el mensaje en los módulos de la app:\n{lista}\nLlama a elegir_modulos."},
                {"role": "user", "content": texto},
            ],
            [tool],
        )
    except Exception:
        log.exception("El enrutador local falló")
        return []
    for tc in resp.tool_calls or _tool_calls_desde_texto(resp.content):
        if tc.name == "elegir_modulos":
            return [m for m in tc.arguments.get("modulos") or [] if m in claves]
    return []


def _tools_de(modulos: list[str]) -> list[dict]:
    nombres = {h for m in catalogo.MODULOS if m.clave in modulos for h in m.herramientas}
    return [t for t in openai_tools() if t["function"]["name"] in nombres]


# ---------------------------------------------------------------------------
# Entrada
# ---------------------------------------------------------------------------


def _historial_legado(historial: list | None) -> list[dict]:
    """Historial de solo texto que mandan los clientes viejos."""
    out: list[dict] = []
    for m in historial or []:
        rol = getattr(m, "rol", None) or (m.get("rol") if isinstance(m, dict) else None)
        txt = getattr(m, "texto", None) or (m.get("texto") if isinstance(m, dict) else None)
        if rol in ("user", "assistant") and txt:
            out.append({"role": rol, "content": txt})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


def _con_pantallas(respuesta: str, acciones: list[Accion]) -> tuple[str, list[str]]:
    urls = [
        a.resultado["url"]
        for a in acciones
        if a.tool == "abrir_pantalla" and isinstance(a.resultado, dict) and a.resultado.get("url")
    ]
    faltan = [u for u in urls if u not in respuesta]
    if faltan:
        respuesta = (respuesta + "\n" + "\n".join(faltan)).strip()
    return respuesta, urls


def responder(
    db: Session,
    texto: str,
    conversacion: str | None = None,
    historial: list | None = None,
    proveedores: tuple[LLMProvider | None, LLMProvider | None] | None = None,
) -> InterpretResult:
    """Atiende un mensaje del usuario de punta a punta."""
    s = get_settings()
    principal, local = proveedores or get_proveedores()
    texto = _PEGADO.sub(r"\1 \2", texto.strip())
    ahora = now_local().isoformat(timespec="minutes")
    user_msg = {"role": "user", "content": f"{texto}\n[ahora: {ahora}]"}
    estado = estado_actual(db)
    envio = {"role": "user", "content": f"{texto}\n[ahora: {ahora}]" + (f"\n[estado: {estado}]" if estado else "")}
    turno = _Turno(texto=texto, user_msg=user_msg, user_msg_envio=envio)

    def cerrar(respuesta: str, proveedor: str) -> InterpretResult:
        # El modelo local a veces repite los bloques de contexto del mensaje.
        respuesta = _CONTEXTO.sub("", respuesta).strip() or "Listo."
        # Enlaces Markdown [texto](url): en Telegram/WhatsApp se ven crudos.
        respuesta = _LINK_MD.sub(
            lambda m: m.group(2) if m.group(1) == m.group(2) else f"{m.group(1)}: {m.group(2)}",
            respuesta,
        )
        respuesta, urls = _con_pantallas(respuesta, turno.acciones)
        if conversacion:
            memoria.guardar_turno(db, conversacion, turno.para_memoria(respuesta))
        log.info(
            "AGENTE proveedor=%s pasos=%d tools=%s",
            proveedor,
            sum(1 for m in turno.mensajes if m["role"] == "assistant"),
            ",".join(a.tool for a in turno.acciones) or "-",
        )
        return InterpretResult(respuesta=respuesta, acciones=turno.acciones, pantallas=urls, proveedor=proveedor)

    if principal is not None and time.monotonic() < _saltar_claude_hasta[0]:
        principal = None  # falla persistente reciente: directo al local
    if principal is not None:
        previos =memoria.cargar(db, conversacion, s.agente_turnos_memoria) if conversacion else _historial_legado(historial)
        try:
            respuesta = _bucle(
                db, principal, _prompt_completo(db), previos, turno, openai_tools(), s.agente_max_pasos, local=False
            )
            return cerrar(respuesta, "claude")
        except LLMUnavailable as e:
            log.warning("Claude no disponible, sigo con el agente local: %s", e)
            msg = str(e).lower()
            if any(k in msg for k in ("authentication", "permission", "credit", "balance", "billing")):
                # Sin saldo o clave inválida: no insistir en cada mensaje.
                _saltar_claude_hasta[0] = time.monotonic() + 300
            if local is None:
                return cerrar(
                    "No puedo procesar mensajes en este momento. Inténtalo en un rato.",
                    "ninguno",
                )
            # Lo ya ejecutado en este turno se conserva: el agente local sigue
            # desde ahí (sin los bloques nativos de Claude).
            for m in turno.mensajes:
                m.pop("raw", None)

    if local is None:
        return cerrar("No hay un modelo configurado para entender mensajes.", "ninguno")

    previos = memoria.cargar(db, conversacion, s.agente_turnos_memoria_local) if conversacion else _historial_legado(historial)

    if not turno.acciones:
        atajo = atajos.resolver(texto, contexto_mercado=_hablando_de_mercado(previos))
        if atajo is not None:
            _registrar_ronda(db, turno, None, atajo.llamadas, None)
            return cerrar(atajo.redactar(turno.acciones), "atajo")

    modulos = catalogo.detectar_modulos(texto) or _modulos_previos(previos)
    if not modulos:
        modulos = _elegir_modulos_llm(local, texto)
    if not modulos:
        modulos = [m.clave for m in catalogo.MODULOS]
    if "general" not in modulos:
        modulos.append("general")
    tools = _tools_de(modulos)
    respuesta = _bucle(
        db, local, _prompt_local(db, modulos), previos, turno, tools, s.agente_max_pasos_local, local=True
    )
    return cerrar(respuesta, "local")


def reiniciar(db: Session, conversacion: str) -> None:
    memoria.olvidar(db, conversacion)

