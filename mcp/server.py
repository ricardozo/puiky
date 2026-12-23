"""Puente MCP entre Claude Duet (voz) y el agente de Puiky.

Duet (nube de Anthropic) llama a este servidor por HTTP remoto. Lo frecuente
(tareas, tiempo, proyectos, gastos, pagos) tiene herramienta propia que va directo
a la API; lo demás se le pasa al agente de Puiky (`POST /nlu/interpret`). Todo se
devuelve en texto corto y sin formato, para que Duet lo lea en voz alta.

Borrados y gastos grandes no se ejecutan: quedan pendientes con un código, y solo
`confirmar` los lleva a cabo (lo que en Telegram hacen los botones).

Configuración (entorno):
  PUIKY_API_URL   API de Puiky vista desde este contenedor (def. http://app:8000)
  SERVICE_TOKEN   token de servicio de la instancia (el mismo del .env de Puiky)
  TENANT_USER     UUID del usuario de Puiky en cuyo nombre se actúa
  MCP_TOKEN       secreto que Duet debe presentar (Authorization: Bearer ...)
  CONVERSACION    id de la memoria del agente (def. duet:ricardozo)
"""

from __future__ import annotations

import functools
import hmac
import os
import re
import secrets
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from typing import Literal

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from starlette.responses import JSONResponse

API = os.environ.get("PUIKY_API_URL", "http://app:8000").rstrip("/")
CONVERSACION = os.environ.get("CONVERSACION", "duet:ricardozo")

mcp = FastMCP(
    "Puiky",
    instructions=(
        "Puiky es el segundo cerebro del usuario: sus tareas, notas, proyectos, "
        "finanzas, recordatorios y pagos recurrentes. Para CUALQUIER cosa de eso "
        "usa estas herramientas; no respondas de memoria ni busques en otro lado. "
        "Prefiere la herramienta específica si existe; para lo demás (notas, "
        "recordatorios, presupuestos, mercado, corregir o borrar algo) usa `puiky` "
        "con las palabras del usuario. Si una respuesta trae un código por "
        "confirmar, pregúntale al usuario y espera su sí explícito antes de llamar "
        "a `confirmar`; nunca confirmes por tu cuenta. No repitas una acción que "
        "respondió con error sin revisar antes cómo quedó."
    ),
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8100")),
    stateless_http=True,
    json_response=True,
)

# Emojis y símbolos decorativos, y marcas de formato markdown: para voz sobran.
_DECORACION = re.compile(r"[\U0001F000-\U0001FAFF☀-➿⬀-⯿️]")
_MARKDOWN = re.compile(r"[*`#>]+|(?<!\w)_+|_+(?!\w)")


def para_voz(texto: str) -> str:
    """Texto corto y limpio, apto para que Duet lo lea en voz alta."""
    texto = _DECORACION.sub("", texto)
    texto = _MARKDOWN.sub("", texto)
    texto = texto.replace("en_ejecucion", "en ejecución").replace("_", " ")
    texto = re.sub(r"^\s*[-•]\s+", "", texto, flags=re.MULTILINE)
    texto = re.sub(r"\n{2,}", "\n", texto)
    return texto.strip()


def _cabeceras() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {os.environ['SERVICE_TOKEN']}",
        "X-Tenant-User": os.environ["TENANT_USER"],
    }


class Fallo(Exception):
    """Algo que se le cuenta tal cual al usuario."""


async def _api(metodo: str, ruta: str, cuerpo: dict | None = None):
    try:
        async with httpx.AsyncClient(timeout=120.0) as c:
            r = await c.request(metodo, f"{API}{ruta}", json=cuerpo, headers=_cabeceras())
    except httpx.ConnectError as e:
        raise Fallo("No pude hablar con Puiky ahora mismo; no se hizo nada.") from e
    except httpx.HTTPError as e:
        raise Fallo(
            "No pude hablar con Puiky ahora mismo."
            if metodo == "GET"
            else "Puiky no contestó a tiempo y no sé si quedó hecho. Revísalo antes de repetirlo."
        ) from e
    if r.status_code == 404:
        raise Fallo("Puiky dice que eso ya no existe.")
    if r.is_error:
        detalle = ""
        if r.status_code == 400:
            detalle = str(r.json().get("detail", ""))
        raise Fallo(f"Puiky no pudo hacerlo. {detalle or f'Error {r.status_code}.'}")
    return r.json() if r.content else None


def herramienta(*, lee: bool = False, delicada: bool = False):
    """Registra la función como herramienta MCP y convierte los fallos en texto."""

    def envolver(f):
        @functools.wraps(f)
        async def segura(*args, **kwargs) -> str:
            try:
                return para_voz(await f(*args, **kwargs))
            except Fallo as e:
                return str(e)

        return mcp.tool(
            annotations=ToolAnnotations(readOnlyHint=lee, destructiveHint=delicada)
        )(segura)

    return envolver


# --- Ayudas ---

_COLOMBIA = timezone(timedelta(hours=-5))
_MESES = ("enero febrero marzo abril mayo junio julio agosto septiembre octubre "
          "noviembre diciembre").split()
SIN_FECHA = "sin fecha"


def _hoy() -> date:
    return datetime.now(_COLOMBIA).date()


def _fecha(iso: str | None) -> str:
    """Fecha para oír y, entre paréntesis, la exacta que piden las herramientas."""
    if not iso:
        return SIN_FECHA
    d = date.fromisoformat(iso)
    return f"{d.day} de {_MESES[d.month - 1]} ({iso})"


def _pesos(v) -> str:
    return f"{float(v):,.0f}".replace(",", ".") + " pesos"


def _plano(t: str) -> str:
    t = unicodedata.normalize("NFD", t.casefold())
    return " ".join("".join(c for c in t if not unicodedata.combining(c)).split())


def _elegir(opciones: list[dict], dicho: str, campo: str, que: str) -> dict:
    """La opción que el usuario nombró. El nombre exacto gana; si hay varias
    posibles, no adivina: pide precisar."""
    d = _plano(dicho)
    halladas = [o for o in opciones if _plano(o[campo]) == d]
    halladas = halladas or [o for o in opciones if d and d in _plano(o[campo])]
    if len(halladas) == 1:
        return halladas[0]
    lista = halladas or opciones
    nombres = "; ".join(o[campo] for o in lista[:12]) or "ninguna"
    if halladas:
        raise Fallo(f"Hay varias opciones de {que} con «{dicho}»: {nombres}. ¿Cuál es?")
    raise Fallo(f"No encontré {que} «{dicho}». Hay: {nombres}.")


def _misma_fecha(actual: str | None, vista: str, que: str) -> None:
    """Evita completar o pagar dos veces algo recurrente: tras hacerlo una vez, la
    fecha avanza y ya no coincide con la que se le mostró al usuario."""
    if (actual or SIN_FECHA) != vista.strip():
        raise Fallo(f"No hice nada: {que} ahora vence {_fecha(actual)}, no {vista}. "
                    "Quizá ya estaba hecho. Confírmalo con el usuario.")


# --- Confirmaciones ---

UMBRAL_GASTO = 5_000_000  # el mismo de backend/app/nlu/tools.py
_VIGENCIA_S = 15 * 60
_RUTAS_BORRAR = {
    "note": "/notes", "task": "/tasks", "project": "/projects",
    "notebook": "/notebooks", "portfolio": "/portfolios", "reminder": "/reminders",
    "responsibility": "/responsibilities", "budget": "/budgets",
    "transaction": "/transactions",
}
_pendientes: dict[str, dict] = {}


def _pedir_confirmacion(pregunta: str, metodo: str, ruta: str, cuerpo: dict | None = None) -> str:
    ahora = time.monotonic()
    for k in [k for k, p in _pendientes.items() if p["vence"] < ahora]:
        del _pendientes[k]
    codigo = secrets.token_hex(3)
    _pendientes[codigo] = {"pregunta": pregunta, "metodo": metodo, "ruta": ruta,
                           "cuerpo": cuerpo, "vence": ahora + _VIGENCIA_S}
    return f"AÚN NO ESTÁ HECHO. Pregúntale al usuario: {pregunta} Código por confirmar: {codigo}."


def _gasto(cuerpo: dict) -> dict:
    return {"tipo": "gasto", "monto": cuerpo["monto"], "account_id": cuerpo["account_id"],
            "category_id": cuerpo["category_id"], "nota": cuerpo.get("nota")}


async def _anotar(usuario: str, asistente: str) -> None:
    """Le cuenta al agente de Puiky lo confirmado aquí (no rompe si falla)."""
    try:
        await _api("POST", "/nlu/anotar", {"conversacion": CONVERSACION,
                                           "usuario": usuario[:500], "asistente": asistente})
    except Fallo:
        pass


@herramienta(delicada=True)
async def confirmar(codigo: str) -> str:
    """Lleva a cabo un borrado o un gasto grande que quedó pendiente. Úsala SOLO
    después de que el usuario haya dicho que sí a esa pregunta concreta."""
    p = _pendientes.pop(codigo.strip().lower(), None)  # de un solo uso
    if p is None or p["vence"] < time.monotonic():
        raise Fallo("Ese código no existe, ya se usó o venció. No hice nada.")
    await _api(p["metodo"], p["ruta"], p["cuerpo"])
    hecho = "Borrado." if p["metodo"] == "DELETE" else "Registrado."
    await _anotar(f"[Confirmado] {p['pregunta']}", hecho)
    return hecho


# --- Tareas y tiempo ---

def _linea(t: dict) -> str:
    proyecto = f", proyecto {t['proyecto']}" if t.get("proyecto") else ""
    return f"{t['titulo']}{proyecto}, vence {_fecha(t['fecha_limite'])}" if t["fecha_limite"] \
        else f"{t['titulo']}{proyecto}, {SIN_FECHA}"


async def _tarea(dicho: str) -> dict:
    return _elegir(await _api("GET", "/tasks/pendientes"), dicho, "titulo", "la tarea")


@herramienta(lee=True)
async def ver_tareas() -> str:
    """Las tareas del día: en foco, vencidas o para hoy, y las de los próximos 7
    días; y a cuál le está corriendo el tiempo."""
    tareas = await _api("GET", "/tasks/pendientes")
    actual = await _api("GET", "/time/actual")
    hoy, hasta = _hoy().isoformat(), (_hoy() + timedelta(days=7)).isoformat()
    con_fecha = sorted((t for t in tareas if t["foco_fecha"] != hoy and t["fecha_limite"]),
                       key=lambda t: t["fecha_limite"])
    grupos = [
        ("En foco hoy", [t for t in tareas if t["foco_fecha"] == hoy]),
        ("Vencidas o para hoy", [t for t in con_fecha if t["fecha_limite"] <= hoy]),
        ("Próximos 7 días", [t for t in con_fecha if hoy < t["fecha_limite"] <= hasta]),
    ]
    partes = []
    if actual:
        minutos = int((datetime.now(timezone.utc) - datetime.fromisoformat(
            actual["inicio"].replace("Z", "+00:00"))).total_seconds() // 60)
        partes.append(f"Corriendo el tiempo de {actual['tarea']}, van {max(0, minutos)} minutos.")
    for nombre, grupo in grupos:
        if grupo:
            partes.append(f"{nombre} ({len(grupo)}):\n" + "\n".join(map(_linea, grupo)))
    return "\n".join(partes) or "Nada en foco ni por vencer."


@herramienta()
async def crear_tarea(
    titulo: str,
    proyecto: str | None = None,
    fecha_limite: date | None = None,
    prioridad: Literal["alta", "media", "baja"] | None = None,
    en_foco_hoy: bool = False,
    descripcion: str | None = None,
) -> str:
    """Crea una tarea. Sin proyecto, queda como tarea personal. Fecha AAAA-MM-DD."""
    p = await _proyecto(proyecto) if proyecto else None
    t = await _api("POST", "/tasks", {
        "titulo": titulo, "descripcion": descripcion, "project_id": p and p["id"],
        "fecha_limite": fecha_limite and fecha_limite.isoformat()})
    extra = {}
    if prioridad:
        extra["prioridad"] = prioridad
    if en_foco_hoy:
        extra["foco_fecha"] = _hoy().isoformat()
    if extra:
        try:
            t = await _api("PUT", f"/tasks/{t['id']}", extra)
        except Fallo:
            return f"Creada: {_linea(t)}. Pero no pude ponerle la prioridad o el foco."
    return f"Creada: {_linea(t)}."


@herramienta()
async def iniciar_tiempo(tarea: str) -> str:
    """Empieza a contar el tiempo de una tarea; si corría el de otra, lo para."""
    t = await _tarea(tarea)
    await _api("POST", "/time/start", {"task_id": t["id"], "aviso_min": 45})
    return f"Corriendo el tiempo de {t['titulo']}."


@herramienta()
async def parar_tiempo() -> str:
    """Para el tiempo de la tarea que esté corriendo."""
    if not await _api("GET", "/time/actual"):
        return "No había ningún tiempo corriendo."
    e = await _api("POST", "/time/stop")
    minutos = round((datetime.fromisoformat(e["fin"].replace("Z", "+00:00"))
                     - datetime.fromisoformat(e["inicio"].replace("Z", "+00:00"))).total_seconds() / 60)
    return f"Paré el tiempo de {e['tarea']}: {minutos} minutos."


@herramienta()
async def completar_tarea(tarea: str, vence: str) -> str:
    """Marca una tarea como hecha (si es recurrente, pasa a su siguiente fecha) y
    para su tiempo si corría. `vence`: la fecha AAAA-MM-DD que mostró `ver_tareas`
    o `ver_proyectos`, o «sin fecha»; consúltala antes, no la supongas."""
    t = await _tarea(tarea)
    _misma_fecha(t["fecha_limite"], vence, t["titulo"])
    actual = await _api("GET", "/time/actual")
    if actual and actual["task_id"] == t["id"]:
        await _api("POST", "/time/stop")
    t = await _api("POST", f"/tasks/{t['id']}/complete")
    if t["estado"] != "terminada":
        return f"Hecha: {t['titulo']}. Vuelve el {_fecha(t['fecha_limite'])}."
    return f"Hecha: {t['titulo']}."


# --- Proyectos ---

async def _proyecto(dicho: str) -> dict:
    abiertos = [p for p in await _api("GET", "/projects") if p["estado"] != "terminado"]
    return _elegir(abiertos, dicho, "nombre", "el proyecto")


@herramienta(lee=True)
async def ver_proyectos(proyecto: str | None = None) -> str:
    """Sin nombre, lista los proyectos abiertos con su avance. Con nombre, cuenta
    cómo va ese proyecto y sus tareas pendientes."""
    if not proyecto:
        ps = [p for p in await _api("GET", "/projects") if p["estado"] != "terminado"]
        return "\n".join(
            f"{p['nombre']}: {p['tareas_terminadas']} de {p['total_tareas']} tareas hechas"
            + (", pausado" if p["estado"] == "pausado" else "") for p in ps) or "No hay proyectos abiertos."
    p = await _api("GET", f"/projects/{(await _proyecto(proyecto))['id']}")
    pend = [t for t in p["tasks"] if t["estado"] != "terminada"]
    partes = [f"{p['nombre']}: {p['tareas_terminadas']} de {p['total_tareas']} tareas hechas."]
    if p["descripcion"]:
        partes.append(p["descripcion"])
    if pend:
        partes.append(f"Pendientes ({len(pend)}):")
        partes += [f"{t['titulo']}, {t['estado']}, vence {_fecha(t['fecha_limite'])}"
                   if t["fecha_limite"] else f"{t['titulo']}, {t['estado']}, {SIN_FECHA}" for t in pend[:25]]
    return "\n".join(partes)


# --- Finanzas ---

@herramienta(lee=True)
async def ver_cuentas() -> str:
    """Saldos de las cuentas y categorías disponibles para registrar movimientos."""
    cuentas = await _api("GET", "/accounts")
    categorias = [c["nombre"] for c in await _api("GET", "/categories") if c["activa"]]
    return ("Cuentas:\n" + "\n".join(f"{c['nombre']}: {_pesos(c['saldo'])}" for c in cuentas)
            + "\nCategorías: " + ", ".join(categorias))


@herramienta()
async def registrar_movimiento(
    tipo: Literal["gasto", "ingreso"], monto: float, cuenta: str, categoria: str,
    nota: str | None = None,
) -> str:
    """Registra un gasto o un ingreso, en pesos. Si el usuario no dijo la cuenta,
    pregúntasela. Para un pago recurrente (arriendo, servicios) usa `registrar_pago`."""
    if monto <= 0:
        raise Fallo("El monto debe ser mayor que cero.")
    c = _elegir(await _api("GET", "/accounts"), cuenta, "nombre", "la cuenta")
    k = _elegir([x for x in await _api("GET", "/categories") if x["activa"]],
                categoria, "nombre", "la categoría")
    cuerpo = {"tipo": tipo, "monto": monto, "account_id": c["id"], "category_id": k["id"], "nota": nota}
    if tipo == "gasto" and monto >= UMBRAL_GASTO:
        return _pedir_confirmacion(
            f"Es un monto alto. ¿Registro {_pesos(monto)} en {k['nombre']} desde {c['nombre']}?",
            "POST", "/transactions", cuerpo)
    await _api("POST", "/transactions", cuerpo)
    saldo = ""
    try:
        saldo = next(f" Saldo: {_pesos(x['saldo'])}." for x in await _api("GET", "/accounts")
                     if x["id"] == c["id"])
    except (Fallo, StopIteration):
        pass  # ya quedó registrado; el saldo es un extra
    return f"Registrado {tipo} de {_pesos(monto)} en {k['nombre']}, cuenta {c['nombre']}.{saldo}"


@herramienta(lee=True)
async def ver_pagos() -> str:
    """Los pagos recurrentes (arriendo, servicios, cuotas) y cuándo vence cada uno."""
    return "\n".join(
        f"{r['nombre']}: {_pesos(r['monto']) if r['monto'] is not None else 'sin monto fijo'}, "
        f"vence {_fecha(r['proximo_venc'])}, " + (f"cuenta {r['cuenta']}" if r["cuenta"] else "sin cuenta")
        for r in await _api("GET", "/responsibilities")) or "No hay pagos recurrentes."


@herramienta()
async def registrar_pago(
    pago: str, vence: str, monto: float | None = None, cuenta: str | None = None
) -> str:
    """Registra que se pagó un pago recurrente: crea el gasto y pasa al siguiente
    vencimiento. `vence`: la fecha AAAA-MM-DD que mostró `ver_pagos`; consúltala
    antes. Monto y cuenta solo si cambian respecto a lo guardado."""
    r = _elegir(await _api("GET", "/responsibilities"), pago, "nombre", "el pago")
    _misma_fecha(r["proximo_venc"], vence, r["nombre"])
    total = monto if monto is not None else r["monto"]
    if not total or float(total) <= 0:
        raise Fallo(f"{r['nombre']} no tiene un monto guardado. Pregúntale al usuario cuánto pagó.")
    c = _elegir(await _api("GET", "/accounts"), cuenta, "nombre", "la cuenta") if cuenta else None
    if not c and not r["account_id"]:
        raise Fallo(f"{r['nombre']} no tiene una cuenta guardada. Pregúntale al usuario desde cuál pagó.")
    cuerpo = {"monto": float(total), "account_id": c["id"] if c else r["account_id"]}
    ruta = f"/responsibilities/{r['id']}/pay"
    if float(total) >= UMBRAL_GASTO:
        return _pedir_confirmacion(
            f"Es un monto alto. ¿Registro el pago de {r['nombre']} por {_pesos(total)} "
            f"desde {c['nombre'] if c else r['cuenta']}?", "POST", ruta, cuerpo)
    res = await _api("POST", ruta, cuerpo)
    return f"Pagado {r['nombre']}, {_pesos(res['monto'] or total)} desde {res['cuenta']}."


# --- Todo lo demás: el agente de Puiky ---

@herramienta()
async def puiky(texto: str) -> str:
    """Habla con el agente de Puiky para lo que no tenga herramienta propia: notas,
    cuadernos, recordatorios, presupuestos, mercado, corregir o borrar algo. Pásale
    lo que dijo el usuario con sus propias palabras. Puede tardar."""
    res = await _api("POST", "/nlu/interpret", {"texto": texto, "conversacion": CONVERSACION})
    resultados = [a["resultado"] for a in res.get("acciones", []) if isinstance(a.get("resultado"), dict)]
    # Como en Telegram: si hay algo por confirmar se muestra solo eso, porque el
    # texto del modelo puede afirmar que ya lo hizo.
    preguntas = [
        _pedir_confirmacion(f"¿Seguro que quieres borrar {c['que']}?", "DELETE",
                            f"{_RUTAS_BORRAR[c['tipo']]}/{c['id']}")
        for c in (r.get("confirmar") for r in resultados) if c and c["tipo"] in _RUTAS_BORRAR
    ] + [
        _pedir_confirmacion(f"Es un monto alto. ¿Registro {g['que']}?", "POST", "/transactions", _gasto(g))
        for g in (r.get("confirmar_gasto") for r in resultados) if g
    ]
    return "\n".join(preguntas) or res.get("respuesta") or "Listo."


@herramienta()
async def puiky_reiniciar() -> str:
    """Olvida el hilo de la conversación con el agente de Puiky y empieza en limpio."""
    await _api("POST", "/nlu/reiniciar", {"conversacion": CONVERSACION})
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
