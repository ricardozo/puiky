"""Cliente HTTP a la API de Puiky (capa NLU). El bot no habla con la BD.

Se autentica ante la API con el token de servicio (llamante interno de
confianza), enviado como `Authorization: Bearer <service_token>`.
"""

from __future__ import annotations

import httpx

# El LLM real (Qwen) puede tardar; damos margen amplio.
_TIMEOUT = httpx.Timeout(300.0)

# tipo de entidad -> ruta base de la API (para borrados confirmados)
_RUTAS = {
    "note": "/notes",
    "task": "/tasks",
    "project": "/projects",
    "notebook": "/notebooks",
    "portfolio": "/portfolios",
    "reminder": "/reminders",
    "responsibility": "/responsibilities",
    "budget": "/budgets",
    "transaction": "/transactions",
}


class PuikyClient:
    def __init__(self, base_url: str, service_token: str = "") -> None:
        self._base = base_url.rstrip("/")
        self._headers = (
            {"Authorization": f"Bearer {service_token}"} if service_token else {}
        )

    def _hdr(self, tenant_user: str | None) -> dict:
        """Cabeceras con el token de servicio + el inquilino a operar.

        El backend acota la sesión al schema de ese usuario (`X-Tenant-User`)."""
        h = dict(self._headers)
        if tenant_user:
            h["X-Tenant-User"] = tenant_user
        return h

    async def interpret(
        self,
        texto: str,
        historial: list | None = None,
        tenant_user: str | None = None,
        conversacion: str | None = None,
    ) -> dict:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
            r = await c.post(
                f"{self._base}/nlu/interpret",
                json={
                    "texto": texto,
                    "historial": historial or [],
                    "conversacion": conversacion,
                },
                headers=self._hdr(tenant_user),
            )
            r.raise_for_status()
            return r.json()

    async def reiniciar(self, conversacion: str, tenant_user: str | None = None) -> None:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
            r = await c.post(
                f"{self._base}/nlu/reiniciar",
                json={"conversacion": conversacion},
                headers=self._hdr(tenant_user),
            )
            r.raise_for_status()

    async def anotar(
        self, conversacion: str, usuario: str, asistente: str, tenant_user: str | None = None
    ) -> None:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
            r = await c.post(
                f"{self._base}/nlu/anotar",
                json={"conversacion": conversacion, "usuario": usuario, "asistente": asistente},
                headers=self._hdr(tenant_user),
            )
            r.raise_for_status()

    async def transcribe(
        self, audio: bytes, filename: str = "voz.ogg", tenant_user: str | None = None
    ) -> str:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
            files = {"file": (filename, audio, "audio/ogg")}
            r = await c.post(
                f"{self._base}/nlu/transcribe",
                files=files,
                headers=self._hdr(tenant_user),
            )
            r.raise_for_status()
            return r.json().get("texto", "")

    async def delete_entity(
        self, tipo: str, entidad_id: str, tenant_user: str | None = None
    ) -> None:
        base = _RUTAS.get(tipo)
        if base is None:
            raise ValueError(f"Tipo no borrable: {tipo}")
        async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
            r = await c.delete(
                f"{self._base}{base}/{entidad_id}", headers=self._hdr(tenant_user)
            )
            r.raise_for_status()

    async def create_transaction(
        self, payload: dict, tenant_user: str | None = None
    ) -> dict:
        """Crea un movimiento (lo usa la confirmación de gastos grandes)."""
        async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
            r = await c.post(
                f"{self._base}/transactions",
                json=payload,
                headers=self._hdr(tenant_user),
            )
            r.raise_for_status()
            return r.json()
