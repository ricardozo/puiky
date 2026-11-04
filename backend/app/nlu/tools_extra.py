"""Herramientas que completan la cobertura de la app (nov-2026).

Antes, el agente solo podía crear y listar en varios módulos: no podía leer
una hoja, ver el detalle de una tarea, corregir un movimiento que no fuera el
último, ajustar una sesión de tiempo, editar un recordatorio… y cuando le
pedían algo así, improvisaba con otra herramienta (p. ej. cambiaba la fecha
límite para «dar foco»). Aquí están esas piezas.

Para cosas sin nombre propio (un movimiento, una sesión de tiempo) las
herramientas de listar devuelven una `ref` corta (los primeros 8 caracteres
del id); las de editar/borrar la reciben. El agente la ve en el resultado y en
la memoria del turno anterior.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from typing import Any

from sqlalchemy import String, cast, select
from sqlalchemy.orm import Session

from app.models.finances import Budget, Transaction
from app.models.time_entries import TimeEntry
from app.nlu.tools import (
    _STR,
    Tool,
    _etiqueta_hoja,
    _fecha_o_nada,
    _money,
    _nombre_categoria,
    _nombre_cuenta,
    _p,
    _resolver_categoria,
    _resolver_cuaderno,
    _resolver_cuenta,
    _resolver_hoja,
    _resolver_portafolio,
    _resolver_producto,
    _resolver_proyecto,
    _resolver_recordatorio,
    _resolver_tarea,
    _resumen_tarea,
)
from app.services import finances as fin
from app.services import market as market_svc
from app.services import notebooks as nb_svc
from app.services import notes as notes_svc
from app.services import portfolios as pf_svc
from app.services import reminders as rem_svc
from app.services import tasks as task_svc
from app.services import time_entries as time_svc
from app.timeutils import now_local, zona

_MAX_CONTENIDO = 4000


def ref_de(id_: uuid.UUID) -> str:
    return str(id_)[:8]


def _por_ref(db: Session, modelo, ref: str, etiqueta: str):
    ref = (ref or "").strip().lower()
    if len(ref) < 4:
        raise ValueError(f"Falta la referencia de {etiqueta} (sale al listarlos).")
    filas = list(
        db.execute(select(modelo).where(cast(modelo.id, String).like(f"{ref}%"))).scalars()
    )
    if not filas:
        raise ValueError(f"No encontré {etiqueta} con referencia «{ref}».")
    if len(filas) > 1:
        raise ValueError(f"La referencia «{ref}» es ambigua.")
    return filas[0]


def _hora_local(valor: str, dia: date) -> datetime:
    """«14:30» (en el día dado) o una fecha-hora ISO → datetime con zona."""
    v = str(valor).strip()
    if len(v) <= 5 and ":" in v:
        h, m = v.split(":")
        return datetime.combine(dia, time(int(h), int(m)), tzinfo=zona())
    dt = datetime.fromisoformat(v)
    return dt if dt.tzinfo else dt.replace(tzinfo=zona())


# --- Notas ----------------------------------------------------------------------


def _leer_hoja(db: Session, a: dict) -> dict:
    hoja = _resolver_hoja(db, a["hoja"])
    if hoja is None:
        # Sin coincidencia por título: la más parecida por significado.
        res = notes_svc.search_notes(db, a["hoja"], 1)
        if not res:
            raise ValueError(f"No encontré la hoja «{a['hoja']}».")
        hoja = res[0][0]
    notes_svc._adjuntar_enlaces(db, [hoja])
    contenido = hoja.contenido or ""
    recortado = len(contenido) > _MAX_CONTENIDO
    cuaderno = nb_svc.get_notebook(db, hoja.notebook_id) if hoja.notebook_id else None
    return {
        "ok": True,
        "hoja": _etiqueta_hoja(hoja),
        "cuaderno": cuaderno.nombre if cuaderno else None,
        "contenido": contenido[:_MAX_CONTENIDO] + ("…(recortado)" if recortado else ""),
        "vinculada_a": [e["etiqueta"] for e in getattr(hoja, "enlaces", [])],
    }


def _vincular_hoja(db: Session, a: dict) -> dict:
    from app.schemas.notes import NoteLinkCreate

    hoja = _resolver_hoja(db, a["hoja"])
    if hoja is None:
        raise ValueError(f"No encontré la hoja «{a['hoja']}».")
    if a.get("tarea"):
        t = _resolver_tarea(db, a["tarea"])
        notes_svc.add_link(db, hoja.id, NoteLinkCreate(entidad_tipo="task", entidad_id=t.id))
        destino = f"la tarea «{t.titulo}»"
    elif a.get("proyecto"):
        p = _resolver_proyecto(db, a["proyecto"])
        notes_svc.add_link(db, hoja.id, NoteLinkCreate(entidad_tipo="project", entidad_id=p.id))
        destino = f"el proyecto «{p.nombre}» (la hoja pasa a su cuaderno)"
    else:
        raise ValueError("Indica a qué tarea o proyecto vincular la hoja.")
    return {"ok": True, "hoja": _etiqueta_hoja(hoja), "vinculada_a": destino}


def _editar_cuaderno(db: Session, a: dict) -> dict:
    from app.schemas.notebooks import NotebookUpdate

    nb = _resolver_cuaderno(db, a["cuaderno"])
    campos: dict[str, Any] = {}
    if a.get("nuevo_nombre"):
        campos["nombre"] = a["nuevo_nombre"]
    if a.get("descripcion") is not None:
        campos["descripcion"] = a["descripcion"]
    if not campos:
        raise ValueError("No indicaste qué cambiar del cuaderno.")
    nb = nb_svc.update_notebook(db, nb.id, NotebookUpdate(**campos))
    return {"ok": True, "cuaderno": nb.nombre}


def _eliminar_cuaderno(db: Session, a: dict) -> dict:
    nb = _resolver_cuaderno(db, a["cuaderno"])
    n = nb_svc.count_notes(db, nb.id)
    return {
        "ok": True,
        "confirmar": {
            "tipo": "notebook",
            "id": str(nb.id),
            "que": f"el cuaderno «{nb.nombre}» ({n} hojas)",
        },
    }


# --- Tareas y proyectos -----------------------------------------------------------


def _ver_tarea(db: Session, a: dict) -> dict:
    t = task_svc.get_task(db, _resolver_tarea(db, a["tarea"]).id)
    notas = notes_svc.notes_for_entity(db, "task", t.id)
    d = _resumen_tarea(t)
    for f in ("fecha_inicio_plan", "fecha_inicio_real", "fecha_fin_real"):
        v = getattr(t, f, None)
        if v:
            d[f] = v.isoformat()
    if t.descripcion:
        d["descripcion"] = t.descripcion
    if t.notas:
        d["notas_rapidas"] = t.notas
    if t.checklist:
        d["checklist"] = [
            {"item": i.texto, "hecho": i.hecho} for i in sorted(t.checklist, key=lambda i: i.orden)
        ]
    if notas:
        d["hojas_vinculadas"] = [_etiqueta_hoja(n) for n in notas]
    return {"ok": True, **d}


def _listar_tareas_recurrentes(db: Session, a: dict) -> dict:
    return {
        "ok": True,
        "tareas": [_resumen_tarea(t) for t in task_svc.list_recurrentes_pendientes(db)],
    }


def _editar_portafolio(db: Session, a: dict) -> dict:
    from app.schemas.portfolios import PortfolioUpdate

    pf = _resolver_portafolio(db, a["portafolio"])
    campos: dict[str, Any] = {}
    if a.get("nuevo_nombre"):
        campos["nombre"] = a["nuevo_nombre"]
    if a.get("descripcion") is not None:
        campos["descripcion"] = a["descripcion"]
    if not campos:
        raise ValueError("No indicaste qué cambiar del portafolio.")
    pf = pf_svc.update_portfolio(db, pf.id, PortfolioUpdate(**campos))
    return {"ok": True, "portafolio": pf.nombre}


# --- Finanzas -----------------------------------------------------------------------


def movimiento_dict(db: Session, t: Transaction) -> dict:
    d = {
        "ref": ref_de(t.id),
        "tipo": t.tipo,
        "monto": _money(t.monto),
        "cuenta": _nombre_cuenta(db, t.account_id),
        "fecha": t.fecha.isoformat(),
    }
    if t.tipo == "transferencia":
        d["destino"] = _nombre_cuenta(db, t.cuenta_destino_id)
    else:
        d["categoria"] = _nombre_categoria(db, t.category_id)
    if t.nota:
        d["nota"] = t.nota
    return d


def _editar_movimiento(db: Session, a: dict) -> dict:
    from app.schemas.finances import TransactionUpdate

    tx = _por_ref(db, Transaction, a.get("ref"), "un movimiento")
    campos: dict[str, Any] = {}
    if a.get("monto") is not None:
        campos["monto"] = a["monto"]
    if a.get("categoria"):
        campos["category_id"] = _resolver_categoria(db, a["categoria"]).id
    if a.get("cuenta"):
        campos["account_id"] = _resolver_cuenta(db, a["cuenta"]).id
    if a.get("fecha"):
        campos["fecha"] = date.fromisoformat(a["fecha"])
    if a.get("nota") is not None:
        campos["nota"] = a["nota"]
    if not campos:
        raise ValueError("No indicaste qué cambiar del movimiento.")
    tx = fin.update_transaction(db, tx.id, TransactionUpdate(**campos))
    cuenta = fin.get_account(db, tx.account_id)
    return {
        "ok": True,
        **movimiento_dict(db, tx),
        "saldo_cuenta": _money(cuenta.saldo) if cuenta else None,
    }


def _eliminar_movimiento(db: Session, a: dict) -> dict:
    tx = _por_ref(db, Transaction, a.get("ref"), "un movimiento")
    m = movimiento_dict(db, tx)
    return {
        "ok": True,
        "confirmar": {
            "tipo": "transaction",
            "id": str(tx.id),
            "que": f"el {m['tipo']} de ${m['monto']} en {m['cuenta']} del {m['fecha']}",
        },
    }


def _editar_cuenta(db: Session, a: dict) -> dict:
    from app.schemas.finances import AccountUpdate

    c = _resolver_cuenta(db, a["cuenta"])
    campos: dict[str, Any] = {}
    if a.get("nuevo_nombre"):
        campos["nombre"] = a["nuevo_nombre"]
    if a.get("tipo"):
        campos["tipo"] = a["tipo"]
    if not campos:
        raise ValueError("No indicaste qué cambiar de la cuenta.")
    c = fin.update_account(db, c.id, AccountUpdate(**campos))
    return {"ok": True, "cuenta": c.nombre, "tipo": c.tipo, "saldo": _money(c.saldo)}


def _budget_de(db: Session, categoria: str | None) -> Budget:
    cat_id = _resolver_categoria(db, categoria).id if categoria else None
    b = db.execute(select(Budget).where(Budget.category_id == cat_id)).scalars().first()
    if b is None:
        raise ValueError(
            f"No hay presupuesto {'para ' + categoria if categoria else 'global'}."
        )
    return b


def _editar_presupuesto(db: Session, a: dict) -> dict:
    from app.schemas.finances import BudgetUpdate

    b = _budget_de(db, a.get("categoria"))
    b = fin.update_budget(db, b.id, BudgetUpdate(tope=a["tope"]))
    return {"ok": True, "categoria": a.get("categoria") or "global", "tope": _money(b.tope)}


def _eliminar_presupuesto(db: Session, a: dict) -> dict:
    b = _budget_de(db, a.get("categoria"))
    return {
        "ok": True,
        "confirmar": {
            "tipo": "budget",
            "id": str(b.id),
            "que": f"el presupuesto {a.get('categoria') or 'global'} (tope ${_money(b.tope)})",
        },
    }


# --- Tiempo -------------------------------------------------------------------------


def _sesion_dict(e: TimeEntry) -> dict:
    tz = zona()
    fin = e.fin
    minutos = round(((fin or now_local()) - e.inicio).total_seconds() / 60)
    return {
        "ref": ref_de(e.id),
        "tarea": getattr(e, "tarea", None),
        "inicio": e.inicio.astimezone(tz).strftime("%H:%M"),
        "fin": fin.astimezone(tz).strftime("%H:%M") if fin else "corriendo",
        "minutos": minutos,
    }


def _listar_sesiones_tiempo(db: Session, a: dict) -> dict:
    dia = _fecha_o_nada(a.get("dia")) or now_local().date()
    return {
        "ok": True,
        "dia": dia.isoformat(),
        "sesiones": [_sesion_dict(e) for e in time_svc.list_entries(db, dia)],
    }


def _corregir_sesion_tiempo(db: Session, a: dict) -> dict:
    from app.schemas.time_entries import TimeEntryUpdate

    if a.get("ref"):
        e = _por_ref(db, TimeEntry, a["ref"], "una sesión de tiempo")
    else:  # sin ref: la sesión más reciente
        e = db.execute(select(TimeEntry).order_by(TimeEntry.inicio.desc()).limit(1)).scalar_one_or_none()
        if e is None:
            raise ValueError("No hay sesiones de tiempo.")
    dia = e.inicio.astimezone(zona()).date()
    campos: dict[str, Any] = {}
    if a.get("inicio"):
        campos["inicio"] = _hora_local(a["inicio"], dia)
    if a.get("fin"):
        campos["fin"] = _hora_local(a["fin"], dia)
    if a.get("nota") is not None:
        campos["nota"] = a["nota"]
    if not campos:
        raise ValueError("No indicaste qué corregir de la sesión.")
    e = time_svc.update_entry(db, e.id, TimeEntryUpdate(**campos))
    return {"ok": True, **_sesion_dict(e)}


def _tiempo_del_mes(db: Session, a: dict) -> dict:
    hoy = now_local().date()
    anio = int(a.get("anio") or hoy.year)
    mes = int(a.get("mes") or hoy.month)
    r = time_svc.month_summary(db, anio, mes)
    return {
        "ok": True,
        "anio": anio,
        "mes": mes,
        "total_min": r["total_min"],
        "dias_activos": r["dias_activos"],
        "por_proyecto": r["por_proyecto"],
        "por_tarea": r["por_tarea"][:15],
    }


# --- Recordatorios y mercado ---------------------------------------------------------


def _editar_recordatorio(db: Session, a: dict) -> dict:
    from app.schemas.reminders import ReminderUpdate

    r = _resolver_recordatorio(db, a["recordatorio"])
    campos: dict[str, Any] = {}
    if a.get("nuevo_texto"):
        campos["texto"] = a["nuevo_texto"]
    if a.get("disparar_en"):
        dt = datetime.fromisoformat(a["disparar_en"])
        campos["disparar_en"] = dt if dt.tzinfo else dt.replace(tzinfo=zona())
    if a.get("recurrencia") is not None:
        rec = str(a["recurrencia"]).strip().lower()
        campos["recurrencia"] = None if rec in ("", "ninguna", "no", "unica", "única") else a["recurrencia"]
    if not campos:
        raise ValueError("No indicaste qué cambiar del recordatorio.")
    r = rem_svc.update_reminder(db, r.id, ReminderUpdate(**campos))
    local = r.disparar_en.astimezone(zona())
    return {
        "ok": True,
        "texto": r.texto,
        "cuando": local.strftime("%Y-%m-%d %H:%M") + " (hora de Colombia)",
        "recurrencia": r.recurrencia,
    }


def _editar_producto_mercado(db: Session, a: dict) -> dict:
    from app.schemas.market import ProductUpdate

    p = _resolver_producto(db, a["producto"])
    campos: dict[str, Any] = {}
    if a.get("nuevo_nombre"):
        campos["nombre"] = a["nuevo_nombre"]
    if a.get("cadencia_dias"):
        campos["cadencia_dias"] = int(a["cadencia_dias"])
    if a.get("unidad"):
        campos["unidad"] = a["unidad"]
    if a.get("categoria"):
        campos["category_id"] = _resolver_categoria(db, a["categoria"]).id
    if a.get("activo") is not None:
        campos["activo"] = bool(a["activo"])
    if not campos:
        raise ValueError("No indicaste qué cambiar del producto.")
    p = market_svc.update_product(db, p.id, ProductUpdate(**campos))
    return {"ok": True, "producto": p.nombre, "cadencia_dias": p.cadencia_dias, "activo": p.activo}


EXTRA: list[Tool] = [
    Tool(
        "leer_hoja",
        "Lee el contenido completo de una hoja (por su título, o por el tema si "
        "no hay título exacto). Úsala para «qué dice la hoja X», «léeme la nota».",
        _p({"hoja": _STR}, ["hoja"]),
        _leer_hoja,
    ),
    Tool(
        "vincular_hoja",
        "Vincula una hoja existente a una tarea o a un proyecto (si es proyecto, "
        "la hoja pasa a su cuaderno).",
        _p({"hoja": _STR, "tarea": _STR, "proyecto": _STR}, ["hoja"]),
        _vincular_hoja,
    ),
    Tool(
        "editar_cuaderno",
        "Renombra un cuaderno o cambia su descripción.",
        _p({"cuaderno": _STR, "nuevo_nombre": _STR, "descripcion": _STR}, ["cuaderno"]),
        _editar_cuaderno,
    ),
    Tool(
        "eliminar_cuaderno",
        "Elimina un cuaderno. Pide confirmación antes de borrar.",
        _p({"cuaderno": _STR}, ["cuaderno"]),
        _eliminar_cuaderno,
    ),
    Tool(
        "ver_tarea",
        "Muestra el detalle de una tarea: estado, fechas, prioridad, foco, "
        "descripción, notas rápidas, checklist con lo hecho y hojas vinculadas.",
        _p({"tarea": _STR}, ["tarea"]),
        _ver_tarea,
    ),
    Tool(
        "listar_tareas_recurrentes",
        "Lista las tareas recurrentes (las que se repiten) pendientes.",
        _p({}, []),
        _listar_tareas_recurrentes,
    ),
    Tool(
        "editar_portafolio",
        "Renombra un portafolio o cambia su descripción.",
        _p({"portafolio": _STR, "nuevo_nombre": _STR, "descripcion": _STR}, ["portafolio"]),
        _editar_portafolio,
    ),
    Tool(
        "editar_movimiento",
        "Corrige un movimiento (gasto/ingreso) ya registrado: monto, categoría, "
        "cuenta, fecha (YYYY-MM-DD) o nota. `ref` sale de listar_movimientos. "
        "El saldo se ajusta solo.",
        _p(
            {
                "ref": _STR,
                "monto": {"type": "number"},
                "categoria": _STR,
                "cuenta": _STR,
                "fecha": _STR,
                "nota": _STR,
            },
            ["ref"],
        ),
        _editar_movimiento,
    ),
    Tool(
        "eliminar_movimiento",
        "Elimina un movimiento cualquiera (por su `ref` de listar_movimientos). "
        "Pide confirmación; al borrar se revierte el saldo.",
        _p({"ref": _STR}, ["ref"]),
        _eliminar_movimiento,
    ),
    Tool(
        "editar_cuenta",
        "Renombra una cuenta o cambia su tipo (efectivo, banco, ahorro…).",
        _p({"cuenta": _STR, "nuevo_nombre": _STR, "tipo": _STR}, ["cuenta"]),
        _editar_cuenta,
    ),
    Tool(
        "editar_presupuesto",
        "Cambia el tope mensual de un presupuesto (de una categoría, o el global "
        "si no se indica categoría).",
        _p({"categoria": _STR, "tope": {"type": "number"}}, ["tope"]),
        _editar_presupuesto,
    ),
    Tool(
        "eliminar_presupuesto",
        "Elimina un presupuesto (de una categoría, o el global). Pide confirmación.",
        _p({"categoria": _STR}, []),
        _eliminar_presupuesto,
    ),
    Tool(
        "listar_sesiones_tiempo",
        "Lista las sesiones de tiempo de un día (hoy por defecto; `dia` YYYY-MM-DD) "
        "con su `ref`, tarea, inicio, fin y minutos.",
        _p({"dia": _STR}, []),
        _listar_sesiones_tiempo,
    ),
    Tool(
        "corregir_sesion_tiempo",
        "Corrige la hora de inicio o fin de una sesión de tiempo (p. ej. «olvidé "
        "parar, terminé a las 5»). Horas como «17:00». Sin `ref`, corrige la "
        "sesión más reciente.",
        _p({"ref": _STR, "inicio": _STR, "fin": _STR, "nota": _STR}, []),
        _corregir_sesion_tiempo,
    ),
    Tool(
        "tiempo_del_mes",
        "Consolidado de tiempo de un mes: total, por proyecto y por tarea (mes "
        "actual por defecto).",
        _p({"anio": {"type": "integer"}, "mes": {"type": "integer"}}, []),
        _tiempo_del_mes,
    ),
    Tool(
        "editar_recordatorio",
        "Cambia el texto, la fecha/hora (ISO 8601 con -05:00) o la recurrencia de "
        "un recordatorio pendiente («ninguna» la quita).",
        _p(
            {"recordatorio": _STR, "nuevo_texto": _STR, "disparar_en": _STR, "recurrencia": _STR},
            ["recordatorio"],
        ),
        _editar_recordatorio,
    ),
    Tool(
        "editar_producto_mercado",
        "Edita un producto del catálogo de mercado: nombre, cada cuántos días se "
        "compra (cadencia_dias), unidad, categoría, o activo=false para dejar de "
        "vigilarlo.",
        _p(
            {
                "producto": _STR,
                "nuevo_nombre": _STR,
                "cadencia_dias": {"type": "integer"},
                "unidad": _STR,
                "categoria": _STR,
                "activo": {"type": "boolean"},
            },
            ["producto"],
        ),
        _editar_producto_mercado,
    ),
]
