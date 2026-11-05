"""Envío de notificaciones. Real (Telegram) y colector (para tests/dev)."""

from __future__ import annotations

from typing import Protocol


class Notifier(Protocol):
    async def send(self, chat_id: int, texto: str) -> None: ...


class TelegramNotifier:
    """Envía por Telegram con el token del bot. `sendMessage` no choca con el
    `getUpdates` del bot: pueden correr a la vez con el mismo token."""

    def __init__(self, token: str) -> None:
        from telegram import Bot

        self._bot = Bot(token)

    async def send(self, chat_id: int, texto: str) -> None:
        await self._bot.send_message(chat_id=chat_id, text=texto)


class MemoriaNotifier:
    """Envuelve otro notifier y deja cada aviso en la memoria del agente de esa
    conversación, para que una respuesta corta («para la tarea», «ya lo hice»)
    se entienda en contexto. Usa su propia sesión: si anotar falla, no se
    deshace nada del job (p. ej. la marca de «avisado»)."""

    def __init__(self, inner: Notifier, schema: str) -> None:
        self._inner = inner
        self._schema = schema

    async def send(self, chat_id: int, texto: str) -> None:
        await self._inner.send(chat_id, texto)
        try:
            from sqlalchemy import text

            from app.database import SessionLocal
            from app.nlu import memoria

            with SessionLocal() as db:
                db.execute(text(f'SET search_path TO "{self._schema}", public'))
                memoria.anotar(db, f"telegram:{chat_id}", memoria.AVISO, texto)
        except Exception:
            import logging

            logging.getLogger("puiky.scheduler").warning("No pude anotar el aviso en la memoria")


class CollectorNotifier:
    """No envía nada; acumula los mensajes. Para verificar sin Telegram."""

    def __init__(self) -> None:
        self.enviados: list[tuple[int, str]] = []

    async def send(self, chat_id: int, texto: str) -> None:
        self.enviados.append((chat_id, texto))
