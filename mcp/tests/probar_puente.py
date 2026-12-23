"""Prueba de punta a punta del puente, sin red externa ni secretos reales:
levanta un «Puiky» falso y el servidor MCP, y los usa con un cliente MCP real.

    cd mcp && uv run python tests/probar_puente.py
"""

import asyncio
import os
import sys
import threading
import time

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

visto: dict = {}


async def interpret(request):
    visto["cab"] = dict(request.headers)
    visto["cuerpo"] = await request.json()
    return JSONResponse(
        {"respuesta": "✅ **Tareas de hoy:**\n- Publicar release\n- Cotizar pintura", "acciones": []}
    )


async def reiniciar(request):
    visto["reinicio"] = await request.json()
    return Response(status_code=204)


falso = Starlette(routes=[Route("/nlu/interpret", interpret, methods=["POST"]),
                          Route("/nlu/reiniciar", reiniciar, methods=["POST"])])

os.environ.update(
    PUIKY_API_URL="http://127.0.0.1:9101", SERVICE_TOKEN="svc-test",
    TENANT_USER="11111111-1111-1111-1111-111111111111", MCP_TOKEN="secreto-test",
    PORT="9102", CONVERSACION="duet:prueba",
)
import server  # noqa: E402


def _servir(app, puerto):
    cfg = uvicorn.Config(app, host="127.0.0.1", port=puerto, log_level="error")
    threading.Thread(target=uvicorn.Server(cfg).run, daemon=True).start()


async def main() -> None:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    _servir(falso, 9101)
    _servir(server.crear_app(), 9102)
    time.sleep(1.5)

    assert server.para_voz("✅ **Hola** `x`\n- uno\n\n\n- dos") == "Hola x\nuno\ndos"

    # Sin token → 401; /health abierto.
    async with httpx.AsyncClient() as c:
        assert (await c.post("http://127.0.0.1:9102/mcp", json={})).status_code == 401
        assert (await c.get("http://127.0.0.1:9102/health")).status_code == 200

    h = {"Authorization": "Bearer secreto-test"}
    async with streamablehttp_client("http://127.0.0.1:9102/mcp", headers=h) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            nombres = {t.name for t in (await s.list_tools()).tools}
            assert {"puiky", "puiky_reiniciar"} <= nombres, nombres
            res = await s.call_tool("puiky", {"texto": "las tareas de hoy"})
            texto = res.content[0].text
            assert texto == "Tareas de hoy:\nPublicar release\nCotizar pintura", texto
            await s.call_tool("puiky_reiniciar", {})

    assert visto["cuerpo"] == {"texto": "las tareas de hoy", "conversacion": "duet:prueba"}
    assert visto["cab"]["authorization"] == "Bearer svc-test"
    assert visto["cab"]["x-tenant-user"] == "11111111-1111-1111-1111-111111111111"
    assert visto["reinicio"] == {"conversacion": "duet:prueba"}
    print("OK: puente MCP verificado de punta a punta")


asyncio.run(main())
