"""Puente MCP entre Claude Duet (voz) y el agente de Puiky.

Duet (nube de Anthropic) llama a este servidor por HTTP remoto; aquí se le pasa
el texto al agente de Puiky (`POST /nlu/interpret`) y se devuelve su respuesta
en texto corto y sin formato, para que Duet la lea en voz alta.

Configuración (entorno):
  PUIKY_API_URL   API de Puiky vista desde este contenedor (def. http://app:8000)
  SERVICE_TOKEN   token de servicio de la instancia (el mismo del .env de Puiky)
  TENANT_USER     UUID del usuario de Puiky en cuyo nombre se actúa
  MCP_TOKEN       secreto que Duet debe presentar (Authorization: Bearer ...)
  CONVERSACION    id de la memoria del agente (def. duet:ricardozo)
"""

from __future__ import annotations

import hmac
import os
import re

import httpx
from mcp.server.fastmcp import FastMCP
from starlette.responses import JSONResponse

API = os.environ.get("PUIKY_API_URL", "http://app:8000").rstrip("/")
CONVERSACION = os.environ.get("CONVERSACION", "duet:ricardozo")

mcp = FastMCP(
    "Puiky",
    instructions=(
        "Puiky es el segundo cerebro del usuario: sus tareas, notas, proyectos, "
        "finanzas, recordatorios y pagos recurrentes. Para CUALQUIER cosa de eso "
        "(tareas de hoy, añadir un gasto, anotar algo, recordatorios, saldos) usa "
        "la herramienta `puiky` pasándole lo que dijo el usuario con sus palabras; "
        "no respondas de memoria ni busques en otro lado."
    ),
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8100")),
    stateless_http=True,
    json_response=True,
)

# Emojis y símbolos decorativos, y marcas de formato markdown: para voz sobran.
_DECORACION = re.compile(r"[\U0001F000-\U0001FAFF☀-➿⬀-⯿️]")
_MARKDOWN = re.compile(r"[*_`#>]+")


def para_voz(texto: str) -> str:
    """Texto corto y limpio, apto para que Duet lo lea en voz alta."""
    texto = _DECORACION.sub("", texto)
    texto = _MARKDOWN.sub("", texto)
    texto = re.sub(r"^\s*[-•]\s+", "", texto, flags=re.MULTILINE)
    texto = re.sub(r"\n{2,}", "\n", texto)
    return texto.strip()


def _cabeceras() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {os.environ['SERVICE_TOKEN']}",
        "X-Tenant-User": os.environ["TENANT_USER"],
    }


async def _post(ruta: str, cuerpo: dict) -> httpx.Response:
    async with httpx.AsyncClient(timeout=120.0) as c:
        return await c.post(f"{API}{ruta}", json=cuerpo, headers=_cabeceras())


@mcp.tool()
async def puiky(texto: str) -> str:
    """Habla con Puiky, el asistente donde el usuario tiene organizado todo:
    tareas, notas, proyectos, finanzas, recordatorios y pagos. Pásale lo que
    dijo el usuario con sus propias palabras (ej. «las tareas de hoy», «gasté
    20 mil en mercado con efectivo»). Puiky ejecuta la acción y responde."""
    try:
        r = await _post("/nlu/interpret", {"texto": texto, "conversacion": CONVERSACION})
        r.raise_for_status()
    except httpx.HTTPError as e:
        return f"No pude hablar con Puiky ahora mismo ({type(e).__name__}). Inténtalo de nuevo."
    return para_voz(r.json().get("respuesta", "")) or "Listo."


@mcp.tool()
async def puiky_reiniciar() -> str:
    """Olvida el hilo de la conversación con Puiky y empieza en limpio."""
    try:
        r = await _post("/nlu/reiniciar", {"conversacion": CONVERSACION})
        r.raise_for_status()
    except httpx.HTTPError as e:
        return f"No pude reiniciar la conversación ({type(e).__name__})."
    return "Conversación reiniciada."


@mcp.custom_route("/health", methods=["GET"])
async def salud(_request):
    return JSONResponse({"ok": True})


class _Bearer:
    """Middleware ASGI: exige `Authorization: Bearer <MCP_TOKEN>` (comparación
    en tiempo constante). Si MCP_TOKEN no está definido, rechaza todo."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] != "/health":
            esperado = os.environ.get("MCP_TOKEN", "")
            dado = dict(scope["headers"]).get(b"authorization", b"").decode()
            ok = esperado and hmac.compare_digest(dado, f"Bearer {esperado}")
            if not ok:
                await JSONResponse({"error": "no autorizado"}, status_code=401)(
                    scope, receive, send
                )
                return
        await self.app(scope, receive, send)


def crear_app():
    return _Bearer(mcp.streamable_http_app())


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(crear_app(), host="0.0.0.0", port=mcp.settings.port)
