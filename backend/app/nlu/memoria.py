"""Memoria persistente del agente, por conversación.

Cada canal identifica su conversación con una clave estable
(«telegram:<chat_id>», «whatsapp:<wa_id>», «web:<usuario>»). Se guardan los
turnos completos —texto del usuario, herramientas llamadas con sus resultados
y respuesta final— en la tabla `agent_message` del inquilino.

Al cargar se devuelven los últimos N turnos COMPLETOS (nunca un tool_result
huérfano) y solo los recientes: tras `agente_memoria_horas` sin actividad la
conversación empieza en limpio, para que el modelo no arrastre (ni vuelva a
contestar) preguntas de hace horas.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.agent_messages import AgentMessage
from app.timeutils import now_local

# Resultados de herramientas viejos se recortan: el detalle completo solo
# importa en el turno en que se produjo.
_MAX_RESULTADO_VIEJO = 1500


def _recortar(msg: dict) -> dict:
    if msg.get("role") == "tool":
        c = msg.get("content") or ""
        if len(c) > _MAX_RESULTADO_VIEJO:
            msg = {**msg, "content": c[:_MAX_RESULTADO_VIEJO] + "…(recortado)"}
    return msg


def cargar(db: Session, conversacion: str, max_turnos: int) -> list[dict]:
    """Mensajes de los últimos `max_turnos` turnos recientes, del más viejo al
    más nuevo, en el formato interno del orquestador."""
    if not conversacion or max_turnos <= 0:
        return []
    horas = get_settings().agente_memoria_horas
    desde = now_local() - timedelta(hours=horas)
    filas = list(
        db.execute(
            select(AgentMessage)
            .where(
                AgentMessage.conversacion == conversacion,
                AgentMessage.creado >= desde,
            )
            .order_by(AgentMessage.creado.desc())
            .limit(max_turnos * 12)
        ).scalars()
    )
    filas.reverse()
    turnos: list[uuid.UUID] = []
    for f in filas:
        if not turnos or turnos[-1] != f.turno:
            turnos.append(f.turno)
    elegidos = set(turnos[-max_turnos:])
    out = [_recortar(dict(f.contenido)) for f in filas if f.turno in elegidos]
    # Un turno que quedó a medias (p. ej. error a mitad) podría terminar con un
    # tool_use sin su resultado: se descarta para no romper la API.
    return _sanear(out)


def _sanear(msgs: list[dict]) -> list[dict]:
    """Quita tool_calls sin resultado y resultados sin tool_call."""
    ids_resultado = {m.get("tool_call_id") for m in msgs if m.get("role") == "tool"}
    ids_llamada: set[str] = set()
    out: list[dict] = []
    for m in msgs:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            calls = [c for c in m["tool_calls"] if c["id"] in ids_resultado]
            ids_llamada |= {c["id"] for c in calls}
            m = {**m, "tool_calls": calls}
            if not calls:
                m.pop("tool_calls")
                if not m.get("content"):
                    continue
        elif m.get("role") == "tool" and m.get("tool_call_id") not in ids_llamada:
            continue
        out.append(m)
    # La API exige empezar con un mensaje del usuario.
    while out and out[0].get("role") != "user":
        out.pop(0)
    return out


def guardar_turno(db: Session, conversacion: str, mensajes: list[dict]) -> None:
    """Guarda los mensajes de un turno (en orden). Nunca rompe el turno: si la
    escritura falla, se pierde la memoria de ese turno, no la respuesta."""
    if not conversacion or not mensajes:
        return
    turno = uuid.uuid4()
    try:
        for m in mensajes:
            limpio = {k: v for k, v in m.items() if k != "raw"}
            # JSONB necesita valores serializables (fechas, Decimal → texto).
            limpio = json.loads(json.dumps(limpio, ensure_ascii=False, default=str))
            db.add(
                AgentMessage(
                    conversacion=conversacion,
                    turno=turno,
                    rol=limpio.get("role", "?"),
                    contenido=limpio,
                )
            )
        db.commit()
    except Exception:
        db.rollback()
        import logging

        logging.getLogger("puiky.agente").exception("No pude guardar la memoria")


# Mensaje «de usuario» con que se guarda un aviso que Puiky mandó por su
# cuenta (pomodoro, recordatorio): la API exige que el turno empiece por user.
AVISO = "[Aviso automático de Puiky]"


def anotar(db: Session, conversacion: str, usuario: str, asistente: str) -> None:
    """Registra en la memoria una acción hecha fuera del chat (p. ej. el botón
    de confirmar un borrado), para que el agente no la siga dando por pendiente."""
    guardar_turno(
        db,
        conversacion,
        [{"role": "user", "content": usuario}, {"role": "assistant", "content": asistente}],
    )


def olvidar(db: Session, conversacion: str) -> int:
    """Borra la memoria de una conversación (comando «/nuevo» del bot)."""
    filas = list(
        db.execute(
            select(AgentMessage).where(AgentMessage.conversacion == conversacion)
        ).scalars()
    )
    for f in filas:
        db.delete(f)
    db.commit()
    return len(filas)
