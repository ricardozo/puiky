"""Schemas Pydantic de la capa NLU."""

from typing import Any

from pydantic import BaseModel, Field


class Mensaje(BaseModel):
    rol: str  # "user" | "assistant"
    texto: str


class InterpretRequest(BaseModel):
    texto: str = Field(min_length=1)
    # Turnos previos de la conversación (memoria), del más viejo al más nuevo.
    historial: list[Mensaje] = []
    # Conversación persistente («telegram:<chat>», «whatsapp:<wa_id>», «web:…»).
    # Si viene, la memoria la lleva el servidor y `historial` se ignora.
    conversacion: str | None = Field(default=None, max_length=120)


class AccionOut(BaseModel):
    tool: str
    argumentos: dict[str, Any]
    resultado: dict[str, Any]


class InterpretResponse(BaseModel):
    respuesta: str
    acciones: list[AccionOut] = []
    pantallas: list[str] = []  # enlaces a la web que el agente sugiere abrir
    proveedor: str = ""  # claude | local | atajo


class ReiniciarRequest(BaseModel):
    conversacion: str = Field(min_length=1, max_length=120)


class AnotarRequest(BaseModel):
    """Algo que pasó fuera del chat (un botón) y el agente debe saber."""
    conversacion: str = Field(min_length=1, max_length=120)
    usuario: str = Field(min_length=1, max_length=500)
    asistente: str = Field(min_length=1, max_length=500)


class TranscribeResponse(BaseModel):
    texto: str


class VoiceResponse(InterpretResponse):
    texto: str  # lo que se transcribió del audio
