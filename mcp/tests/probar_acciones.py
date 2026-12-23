"""Prueba las herramientas directas y las confirmaciones con un cliente MCP real
contra un Puiky falso en memoria. Los cuerpos que recibe se validan con los
esquemas reales del backend.

    cd mcp && uv run python tests/probar_acciones.py
"""

import asyncio
import os
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

RAIZ = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(RAIZ), str(RAIZ.parent / "backend")]

from app.schemas.finances import TransactionCreate  # noqa: E402
from app.schemas.responsibilities import ResponsibilityPay  # noqa: E402
from app.schemas.tasks import TaskCreate, TaskUpdate  # noqa: E402
from app.schemas.time_entries import TimeEntryStart  # noqa: E402

os.environ.update(PUIKY_API_URL="http://127.0.0.1:9111", SERVICE_TOKEN="s", TENANT_USER="u",
                  MCP_TOKEN="t", PORT="9112", CONVERSACION="duet:prueba")
import server  # noqa: E402

HOY = server._hoy()
U = "00000000-0000-0000-0000-0000000000{:02}".format
dia = lambda n: (HOY + timedelta(days=n)).isoformat()  # noqa: E731


def tarea(n, titulo, limite=None, foco=None, rec=None, estado="planeada"):
    return dict(id=U(n), titulo=titulo, proyecto="Portal COLEF", project_id=U(50), estado=estado,
                fecha_limite=limite, foco_fecha=foco, recurrencia=rec, prioridad=None, descripcion=None)


T = [tarea(1, "Cuenta de cobro COLEF", dia(-3), rec="mensual"), tarea(2, "Enviar cuenta de cobro", dia(4)),
     tarea(3, "Cotizar pintura", None, dia(0), estado="en_ejecucion"), tarea(4, "Lejana", dia(30))]
P = [dict(id=U(50), nombre="Portal COLEF", descripcion="Inscripciones", estado="activo", total_tareas=4, tareas_terminadas=1),
     dict(id=U(51), nombre="Viejo", descripcion=None, estado="terminado", total_tareas=1, tareas_terminadas=1)]
C = [dict(id=U(60), nombre="Efectivo", saldo="100000.00"), dict(id=U(61), nombre="Bancolombia", saldo="9000000.00"),
     dict(id=U(62), nombre="Bancolombia ahorros", saldo="0.00")]
K = [dict(id=U(70), nombre="Alimentación", activa=True), dict(id=U(71), nombre="Vieja", activa=False)]
R = [dict(id=U(80), nombre="Arriendo", proximo_venc=dia(2), monto="6000000.00", account_id=U(61), cuenta="Bancolombia"),
     dict(id=U(81), nombre="Internet", proximo_venc=dia(1), monto="90000.00", account_id=U(61), cuenta="Bancolombia"),
     dict(id=U(82), nombre="Luz", proximo_venc=dia(1), monto=None, account_id=None, cuenta=None)]
S = dict(actual=None, tx=[], borrados=[], notas=[], nlu=None, romper=None)


async def api(req):
    m, ruta = req.method, req.url.path
    cuerpo = await req.json() if await req.body() else None
    if S["romper"] and (m, ruta) == S["romper"]:
        return JSONResponse({"detail": "interno"}, status_code=500)
    j, partes = JSONResponse, ruta.strip("/").split("/")
    busca = lambda xs: next(x for x in xs if x["id"] == partes[1])  # noqa: E731
    if m == "GET":
        if partes[0] == "projects" and len(partes) == 2:
            return j({**busca(P), "tasks": T})
        return j({"/tasks/pendientes": [t for t in T if t["estado"] != "terminada"], "/time/actual": S["actual"],
                  "/projects": P, "/accounts": C, "/categories": K, "/responsibilities": R}[ruta])
    if m == "DELETE":
        S["borrados"].append(ruta)
        return Response(status_code=204)
    if ruta == "/tasks":
        d = TaskCreate(**cuerpo)
        T.append(tarea(10 + len(T), d.titulo, d.fecha_limite and d.fecha_limite.isoformat()))
        T[-1]["project_id"] = d.project_id and str(d.project_id)
        return j(T[-1], status_code=201)
    if m == "PUT":
        busca(T).update(TaskUpdate(**cuerpo).model_dump(mode="json", exclude_unset=True))
        return j(busca(T))
    if ruta.endswith("/complete"):
        t = busca(T)
        t.update({"fecha_limite": dia(27)} if t["recurrencia"] else {"estado": "terminada"})
        return j(t)
    ahora = datetime.now(timezone.utc)
    if ruta == "/time/start":
        t = next(x for x in T if x["id"] == str(TimeEntryStart(**cuerpo).task_id))
        S["actual"] = dict(task_id=t["id"], tarea=t["titulo"], inicio=(ahora - timedelta(minutes=12)).isoformat(), fin=None)
        return j(S["actual"], status_code=201)
    if ruta == "/time/stop":
        e, S["actual"] = {**S["actual"], "fin": ahora.isoformat().replace("+00:00", "Z")}, None
        return j(e)
    if ruta == "/transactions":
        d = TransactionCreate(**cuerpo)
        S["tx"].append(d)
        c = next(x for x in C if x["id"] == str(d.account_id))
        c["saldo"] = str(float(c["saldo"]) - float(d.monto))
        return j({}, status_code=201)
    if ruta.endswith("/pay"):
        d, r = ResponsibilityPay(**cuerpo), busca(R)
        r["proximo_venc"] = dia(32)
        S["tx"].append(d)
        return j({"responsabilidad": r, "gasto_creado": True, "monto": str(d.monto), "cuenta": "Bancolombia"})
    if ruta == "/nlu/anotar":
        S["notas"].append(cuerpo)
        return Response(status_code=204)
    if ruta == "/nlu/interpret":
        return j(S["nlu"])
    raise AssertionError((m, ruta))


falso = Starlette(routes=[Route("/{r:path}", api, methods=["GET", "POST", "PUT", "DELETE"])])


def servir(app, puerto):
    cfg = uvicorn.Config(app, host="127.0.0.1", port=puerto, log_level="error")
    threading.Thread(target=uvicorn.Server(cfg).run, daemon=True).start()


async def main():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    servir(falso, 9111)
    servir(server.crear_app(), 9112)
    time.sleep(1.5)
    async with streamablehttp_client("http://127.0.0.1:9112/mcp", headers={"Authorization": "Bearer t"}) as (a, b, _):
        async with ClientSession(a, b) as s:
            await s.initialize()

            async def usa(nombre, **args):
                res = await s.call_tool(nombre, args)
                print(f"· {nombre}: {res.content[0].text}".replace("\n", " / "))
                assert not res.isError, res
                return res.content[0].text

            codigo = lambda t: re.search(r"confirmar: (\w+)\.", t)[1]  # noqa: E731

            # Consultas
            r = await usa("ver_tareas")
            assert "En foco hoy (1)" in r and "Vencidas o para hoy (1)" in r and "Próximos 7 días (1)" in r and "Lejana" not in r
            r = await usa("ver_proyectos")
            assert "1 de 4" in r and "Viejo" not in r
            assert "en ejecución" in await usa("ver_proyectos", proyecto="colef")

            # Tareas y tiempo
            r = await usa("crear_tarea", titulo="Llamar a soporte", proyecto="portal colef", fecha_limite=dia(1),
                          prioridad="alta", en_foco_hoy=True)
            assert T[-1]["project_id"] == U(50) and T[-1]["prioridad"] == "alta" and T[-1]["foco_fecha"] == dia(0)
            await usa("crear_tarea", titulo="Personal")
            assert T[-1]["project_id"] is None
            n = len(T)
            assert "No encontré" in await usa("crear_tarea", titulo="X", proyecto="inexistente") and len(T) == n
            assert "Cuál" in await usa("iniciar_tiempo", tarea="cuenta de cobro") and S["actual"] is None
            await usa("iniciar_tiempo", tarea="cuenta de cobro colef")
            assert S["actual"]["task_id"] == U(1)
            assert "No hice nada" in await usa("completar_tarea", tarea="cuenta de cobro colef", vence=dia(-9))
            assert S["actual"]
            assert "Vuelve el" in await usa("completar_tarea", tarea="cuenta de cobro colef", vence=dia(-3))
            assert S["actual"] is None and T[0]["fecha_limite"] == dia(27)
            assert "No hice nada" in await usa("completar_tarea", tarea="cuenta de cobro colef", vence=dia(-3))
            assert T[0]["fecha_limite"] == dia(27)
            assert "Hecha" in await usa("completar_tarea", tarea="cotizar pintura", vence="sin fecha")
            await usa("iniciar_tiempo", tarea="lejana")
            assert "12 minutos" in await usa("parar_tiempo")
            assert "No había" in await usa("parar_tiempo")

            # Gastos
            await usa("ver_cuentas")
            r = await usa("registrar_movimiento", tipo="gasto", monto=20000, cuenta="efectivo", categoria="alimentacion", nota="mercado")
            assert "Saldo: 80.000 pesos" in r and len(S["tx"]) == 1
            r = await usa("registrar_movimiento", tipo="gasto", monto=5_000_000, cuenta="bancolombia", categoria="alimentacion")
            assert "AÚN NO" in r and len(S["tx"]) == 1
            assert "Registrado" in await usa("confirmar", codigo=codigo(r)) and len(S["tx"]) == 2 and S["notas"]
            assert "No hice nada" in await usa("confirmar", codigo=codigo(r)) and len(S["tx"]) == 2
            r = await usa("registrar_movimiento", tipo="gasto", monto=5_000_000, cuenta="bancolombia", categoria="alimentacion")
            server._pendientes[codigo(r)]["vence"] = 0
            assert "No hice nada" in await usa("confirmar", codigo=codigo(r)) and len(S["tx"]) == 2

            # Pagos recurrentes
            await usa("ver_pagos")
            assert "Pagado Internet" in await usa("registrar_pago", pago="internet", vence=dia(1)) and len(S["tx"]) == 3
            assert "No hice nada" in await usa("registrar_pago", pago="internet", vence=dia(1)) and len(S["tx"]) == 3
            assert "cuánto" in await usa("registrar_pago", pago="luz", vence=dia(1))
            assert "desde cuál" in await usa("registrar_pago", pago="luz", vence=dia(1), monto=50000) and len(S["tx"]) == 3
            r = await usa("registrar_pago", pago="arriendo", vence=dia(2))
            assert "AÚN NO" in r and R[0]["proximo_venc"] == dia(2)
            await usa("confirmar", codigo=codigo(r))
            assert R[0]["proximo_venc"] == dia(32)

            # El agente: un borrado no se hace ni se da por hecho hasta confirmarlo
            S["nlu"] = {"respuesta": "Listo, ya la borré.", "acciones": [{"resultado": {"confirmar": {
                "tipo": "task", "id": U(4), "que": "la tarea «Lejana»"}}}]}
            r = await usa("puiky", texto="borra la tarea lejana")
            assert "ya la borré" not in r and not S["borrados"]
            assert "Borrado" in await usa("confirmar", codigo=codigo(r)) and S["borrados"] == [f"/tasks/{U(4)}"]
            S["nlu"] = {"respuesta": "Está **en_ejecucion** ✅", "acciones": []}
            assert await usa("puiky", texto="cómo va") == "Está en ejecución"

            # Si la API falla a mitad, se dice y no se da por hecho
            S["romper"] = ("POST", "/transactions")
            assert "no pudo" in await usa("registrar_movimiento", tipo="gasto", monto=1000, cuenta="efectivo", categoria="alimentacion")
    print("OK: acciones directas y confirmaciones verificadas")


asyncio.run(main())
