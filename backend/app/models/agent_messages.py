"""Memoria del agente conversacional: los mensajes de cada conversación."""

import uuid
from datetime import datetime

from sqlalchemy import UUID, DateTime, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class AgentMessage(Base):
    """Un mensaje de una conversación con el agente (Telegram, WhatsApp, web…).

    Se guarda TODO lo que pasó en el turno, no solo el texto: lo que dijo el
    usuario, las herramientas que llamó el agente con sus argumentos, lo que
    devolvieron y la respuesta final. Así, en el siguiente mensaje, el modelo
    sabe qué hizo de verdad (y no solo lo que dijo que hizo).

    `contenido` es el mensaje en el formato interno del orquestador
    ({"role": ..., "content": ..., "tool_calls": [...]}). `turno` agrupa los
    mensajes de un mismo intercambio, para recortar la memoria por turnos
    completos (nunca deja un tool_result sin su tool_use)."""

    __tablename__ = "agent_message"
    __table_args__ = (
        Index("ix_agent_message_conv_creado", "conversacion", "creado"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    conversacion: Mapped[str] = mapped_column(String(120), nullable=False)
    turno: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    rol: Mapped[str] = mapped_column(String(20), nullable=False)
    contenido: Mapped[dict] = mapped_column(JSONB, nullable=False)
    creado: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )
