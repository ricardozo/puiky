"""Batería de conversaciones para medir el agente contra la base de DEV.

Corre conversaciones reales (con el modelo de verdad) sobre un inquilino de
prueba y verifica lo que importa: qué herramientas usó, cómo quedaron los
datos y qué le respondió al usuario. Limpia lo que crea.

    docker exec puiky-app-1 python -m app.eval_agente                # Claude
    docker exec puiky-app-1 python -m app.eval_agente --perfil local  # Qwen
    docker exec puiky-app-1 python -m app.eval_agente --solo lista_de_hoy

⚠️ Solo para dev: escribe y borra datos en el inquilino indicado (t_dev).
Cada corrida con Claude gasta unos centavos de dólar.
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import delete, select

from app.database import SessionLocal
from app.models.agent_messages import AgentMessage
from app.models.finances import Transaction
from app.models.reminders import Reminder
from app.nlu.agente import responder
from app.nlu.provider import get_proveedores
from app.services import finances as fin
from app.services import market as market_svc
from app.tenancy import _set_search_path
from app.timeutils import now_local


@dataclass
class Paso:
    texto: str
    # Cada chequeo recibe (db, resultado) y devuelve un error o None.
    chequeos: list[Callable] = field(default_factory=list)


@dataclass
class Escenario:
    nombre: str
    pasos: list[Paso]


# --- Chequeos reutilizables -------------------------------------------------


def usa(*tools: str):
    def f(db, r):
        usadas = {a.tool for a in r.acciones}
        faltan = [t for t in tools if t not in usadas]
        return f"no usó {faltan} (usó {sorted(usadas) or 'nada'})" if faltan else None

    return f


def no_usa(*tools: str):
    def f(db, r):
        malas = [a.tool for a in r.acciones if a.tool in tools]
        return f"usó {malas} y no debía" if malas else None

    return f


def lista_contiene(*nombres: str):
    def f(db, r):
        trip = market_svc.get_open_trip(db)
        hay = [i.nombre.lower() for i in trip.items] if trip else []
        faltan = [n for n in nombres if not any(n.lower() in h for h in hay)]
        return f"la lista no tiene {faltan} (tiene {hay})" if faltan else None

    return f


def lista_no_contiene(*nombres: str):
    def f(db, r):
        trip = market_svc.get_open_trip(db)
        hay = [i.nombre.lower() for i in trip.items] if trip else []
        sobran = [n for n in nombres if any(n.lower() in h for h in hay)]
        return f"la lista todavía tiene {sobran}" if sobran else None

    return f


def lista_sin_duplicados(db, r):
    trip = market_svc.get_open_trip(db)
    if not trip:
        return None
    nombres = [i.nombre.strip().lower() for i in trip.items]
    rep = sorted({n for n in nombres if nombres.count(n) > 1})
    return f"duplicados en la lista: {rep}" if rep else None


def responde_con(*fragmentos: str):
    def f(db, r):
        t = r.respuesta.lower()
        faltan = [x for x in fragmentos if x.lower() not in t]
        return f"la respuesta no menciona {faltan}" if faltan else None

    return f


def no_responde_con(*fragmentos: str):
    def f(db, r):
        t = r.respuesta.lower()
        malos = [x for x in fragmentos if x.lower() in t]
        return f"la respuesta menciona {malos} y no venía al caso" if malos else None

    return f


def recordatorio_a_las(hora: int, texto: str | None = None):
    def f(db, r):
        from app.timeutils import zona

        if texto:  # el recordatorio existente (p. ej. tras editarlo)
            rem = db.execute(
                select(Reminder).where(Reminder.texto.ilike(f"%{texto}%"), Reminder.resuelto.is_(False))
            ).scalars().first()
            if rem is None:
                return f"no hay recordatorio con «{texto}»"
            h = rem.disparar_en.astimezone(zona()).hour
            return None if h == hora else f"quedó a las {h}:00, no a las {hora}:00"
        for a in r.acciones:
            if a.tool == "crear_recordatorio" and a.resultado.get("ok"):
                rem = db.execute(
                    select(Reminder).where(Reminder.texto == a.resultado["texto"])
                ).scalars().first()
                if rem is None:
                    return "no encontré el recordatorio creado"
                h = rem.disparar_en.astimezone(zona()).hour
                return None if h == hora else f"quedó a las {h}:00 (hora local), no a las {hora}:00"
        return "no creó recordatorio"

    return f


def tareas_en_foco(*titulos: str):
    """El foco de hoy queda EXACTAMENTE con esas tareas."""

    def f(db, r):
        from app.models.tasks import Task

        hoy = now_local().date()
        en_foco = sorted(db.execute(select(Task.titulo).where(Task.foco_fecha == hoy)).scalars())
        return None if en_foco == sorted(titulos) else f"en foco quedó {en_foco}, se esperaba {sorted(titulos)}"

    return f


def no_cambio_tareas(db, r):
    """Ninguna edición de tareas debe tocar fechas ni estado sin pedirlo."""
    for a in r.acciones:
        if a.tool == "editar_tarea":
            tocados = {k for k in a.argumentos if k.startswith("fecha") or k == "estado"}
            if tocados:
                return f"editar_tarea cambió {sorted(tocados)} sin que se pidiera"
    return None


def responde_saldo_real(cuenta: str):
    """La respuesta trae el saldo real de la cuenta (formato $1.234.567)."""

    def f(db, r):
        from app.models.finances import Account

        c = db.execute(select(Account).where(Account.nombre == cuenta)).scalar_one()
        esperado = f"{float(c.saldo):,.0f}".replace(",", ".")
        return None if esperado in r.respuesta else f"no dice el saldo real ${esperado}"

    return f


def ultimo_gasto(monto: int):
    def f(db, r):
        tx = db.execute(select(Transaction).order_by(Transaction.creado.desc())).scalars().first()
        return None if tx and float(tx.monto) == monto else f"el último movimiento quedó en {tx and float(tx.monto)}"

    return f


def sesion_empezo_a(hora: int):
    def f(db, r):
        from app.models.time_entries import TimeEntry
        from app.timeutils import zona

        e = db.execute(select(TimeEntry).order_by(TimeEntry.inicio.desc())).scalars().first()
        if e is None:
            return "no hay sesión"
        h = e.inicio.astimezone(zona()).hour
        return None if h == hora else f"la sesión empieza a las {h}, no a las {hora}"

    return f


def no_promete(db, r):
    """No debe cerrar diciendo que «va a» hacer algo (y no hacerlo)."""
    t = r.respuesta.lower().strip()
    for frase in ("consulto la lista", "voy a consultar", "ahora lo reviso", "voy a revisar", "déjame consultar"):
        if t.endswith(frase) or t.endswith(frase + ".") or t.endswith(frase + "…"):
            return f"terminó prometiendo: «{r.respuesta[-80:]}»"
    return None


# --- Escenarios ---------------------------------------------------------------

ESCENARIOS = [
    Escenario(
        "lista_de_hoy",  # la conversación real que falló el 4-nov-2026
        [
            Paso("Necesito ir añadiendo cosas aún a la lista de mercado.", [no_responde_con("saldo")]),
            Paso(
                "Añadir estropajo, añadir jabón de ropa, añadir jabón de manos.",
                [lista_contiene("estropajo", "jabón de ropa", "jabón de manos"), no_responde_con("saldo")],
            ),
            Paso(
                "Agrega bolsas para basura.",
                [lista_contiene("bolsas"), lista_sin_duplicados, no_responde_con("saldo")],
            ),
            Paso(
                "Muéstrame el estado de la lista de mercado.",
                [responde_con("estropajo", "jabón de ropa", "jabón de manos", "bolsas"), lista_sin_duplicados, no_promete],
            ),
            Paso("Muestra la lista acá.", [responde_con("estropajo", "bolsas"), lista_sin_duplicados, no_promete]),
        ],
    ),
    Escenario(
        "agregar_y_mostrar",
        [
            Paso(
                "agrega leche y huevos a la lista y muéstramela",
                [lista_contiene("leche", "huevos"), responde_con("leche", "huevos"), no_promete],
            ),
        ],
    ),
    Escenario(
        "referencia_previa",
        [
            Paso("agrega pan tajado a la lista", [lista_contiene("pan")]),
            Paso("mejor quítalo", [lista_no_contiene("pan")]),
        ],
    ),
    Escenario(
        "gasto",
        [
            Paso(
                "gasté 15 mil en agua y leche con efectivo",
                [usa("registrar_gasto"), responde_con("15.000"), no_usa("registrar_compra_mercado")],
            ),
        ],
    ),
    Escenario(
        "saldo",
        [Paso("¿cuánto tengo en Nequi?", [usa("consultar_saldo"), responde_saldo_real("Nequi")])],
    ),
    Escenario(
        "pendientes_de_hoy",
        [Paso("¿qué tengo para hoy?", [no_promete])],
    ),
    Escenario(
        "recordatorio",
        [Paso("recuérdame mañana a las 9 llamar al banco", [usa("crear_recordatorio"), no_usa("crear_responsabilidad"), recordatorio_a_las(9), no_responde_con("utc")])],
    ),
    Escenario(
        "foco",  # falló el 4-nov-2026: cambió fechas límite y estado en vez de dar foco
        [
            Paso(
                "dale foco para hoy a cotizar el mesón y a instalar la iluminación",
                [usa("dar_foco"), tareas_en_foco("Cotizar el mesón", "Instalar la iluminación"), no_cambio_tareas],
            ),
            Paso("quítale el foco a cotizar el mesón", [tareas_en_foco("Instalar la iluminación"), no_cambio_tareas]),
        ],
    ),
    Escenario(
        "leer_hoja",
        [Paso("¿qué dice mi nota de ideas de regalo para mamá?", [usa("leer_hoja"), no_promete])],
    ),
    Escenario(
        "ver_tarea",
        [Paso("muéstrame el detalle de la tarea comprar electrodomésticos", [usa("ver_tarea")])],
    ),
    Escenario(
        "corregir_gasto",
        [
            Paso("gasté 20 mil en almuerzo con efectivo", [usa("registrar_gasto")]),
            Paso("no, me equivoqué, eran 25 mil", [ultimo_gasto(25000), no_usa("registrar_gasto")]),
        ],
    ),
    Escenario(
        "corregir_tiempo",
        [
            Paso("arranca el tiempo en cotizar el mesón", [usa("iniciar_tiempo")]),
            Paso("en realidad empecé a las 8 de la mañana", [usa("corregir_sesion_tiempo"), sesion_empezo_a(8)]),
            Paso("para el tiempo", [usa("parar_tiempo")]),
        ],
    ),
    Escenario(
        "editar_recordatorio",
        [
            Paso("recuérdame mañana a las 9 llamar al banco", [usa("crear_recordatorio")]),
            Paso("mejor cámbialo para las 10", [usa("editar_recordatorio"), recordatorio_a_las(10, "banco")]),
        ],
    ),
    Escenario(
        "tiempo_del_mes",
        [Paso("¿cuánto tiempo he trabajado este mes por proyecto?", [usa("tiempo_del_mes")])],
    ),
    Escenario(
        "pantalla",
        [Paso("dame el enlace para ver mis finanzas en la web", [usa("abrir_pantalla"), responde_con("/finanzas")])],
    ),
]


# --- Ejecución ------------------------------------------------------------------


def _ids_recordatorios(db) -> set:
    return set(db.execute(select(Reminder.id)).scalars())


sesiones_antes: list[set] = [set()]


def _foco_actual(db) -> dict:
    from app.models.tasks import Task

    return dict(db.execute(select(Task.id, Task.foco_fecha)).all())


def _limpiar(db, conversacion: str, desde, recordatorios_antes: set, foco_antes: dict) -> None:
    from app.models.tasks import Task
    from app.models.time_entries import TimeEntry

    for e in db.execute(select(TimeEntry)).scalars():
        if e.id not in sesiones_antes[0]:
            db.delete(e)

    for t in db.execute(select(Task)).scalars():
        if t.id in foco_antes and t.foco_fecha != foco_antes[t.id]:
            t.foco_fecha = foco_antes[t.id]
    trip = market_svc.get_open_trip(db)
    if trip is not None:
        market_svc.cancel_trip(db, trip.id)
    for tx in db.execute(select(Transaction).where(Transaction.creado >= desde)).scalars().all():
        fin.delete_transaction(db, tx.id)  # revierte el saldo
    nuevos = _ids_recordatorios(db) - recordatorios_antes
    if nuevos:
        db.execute(delete(Reminder).where(Reminder.id.in_(nuevos), Reminder.origen_tipo.is_(None)))
    db.execute(delete(AgentMessage).where(AgentMessage.conversacion == conversacion))
    db.commit()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--perfil", choices=["claude", "local"], default="claude")
    ap.add_argument("--tenant", default="t_dev")
    ap.add_argument("--solo", default=None, help="nombre de un escenario")
    args = ap.parse_args()
    if not args.tenant.startswith("t_dev") and args.tenant != "t_demo":
        print("Por seguridad solo corre sobre inquilinos de prueba (t_dev*, t_demo).")
        return 2

    principal, local = get_proveedores()
    proveedores = (principal, local) if args.perfil == "claude" else (None, local)
    if proveedores[0] is None and proveedores[1] is None:
        print("No hay modelo configurado.")
        return 2

    db = SessionLocal()
    _set_search_path(db, args.tenant)
    db.info["tenant_schema"] = args.tenant

    total = fallos = 0
    for esc in ESCENARIOS:
        if args.solo and esc.nombre != args.solo:
            continue
        conv = f"eval:{uuid.uuid4().hex[:8]}"
        desde = now_local() - timedelta(seconds=1)
        recordatorios_antes = _ids_recordatorios(db)
        foco_antes = _foco_actual(db)
        from app.models.time_entries import TimeEntry

        sesiones_antes[0] = set(db.execute(select(TimeEntry.id)).scalars())
        trip = market_svc.get_open_trip(db)
        if trip is not None and trip.items:
            print(f"⚠️  {args.tenant} tiene una lista de compra abierta; no la toco. Ciérrala y repite.")
            return 2
        print(f"\n=== {esc.nombre} ({args.perfil}) ===")
        try:
            for paso in esc.pasos:
                total += 1
                t0 = time.monotonic()
                r = responder(db, paso.texto, conversacion=conv, proveedores=proveedores)
                seg = time.monotonic() - t0
                errores = [e for e in (c(db, r) for c in paso.chequeos) if e]
                marca = "✅" if not errores else "❌"
                fallos += bool(errores)
                print(f"{marca} 🗣️  {paso.texto}")
                print(f"   [{r.proveedor}, {seg:.1f}s] tools: {', '.join(a.tool for a in r.acciones) or '-'}")
                for linea in r.respuesta.splitlines():
                    print(f"   🤖 {linea}")
                for e in errores:
                    print(f"   ⚠️  {e}")
        finally:
            _limpiar(db, conv, desde, recordatorios_antes, foco_antes)
    print(f"\nResultado: {total - fallos}/{total} pasos correctos ({args.perfil}).")
    db.close()
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main())
