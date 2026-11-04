"""Mapa de funciones de Puiky: qué sabe hacer la app, organizado por módulo.

Es la fuente única de la que salen:
- las herramientas que ve cada agente (Claude ve todas; Qwen solo las de los
  módulos que tocan el mensaje, para no ahogarse entre 70 opciones);
- las reglas de negocio que se le explican al modelo, por módulo;
- los enlaces a las pantallas de la web (`abrir_pantalla`).

Cada herramienta de `tools.py` debe estar en exactamente un módulo
(`test_agente.py` lo verifica): si se agrega una función a la app y no se
mapea aquí, el test falla.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.config import get_settings


@dataclass(frozen=True)
class Modulo:
    clave: str
    nombre: str
    descripcion: str
    pantalla: str  # ruta de la web (sin dominio)
    herramientas: tuple[str, ...]
    # Reglas de negocio que el modelo debe conocer al trabajar en este módulo.
    reglas: str = ""
    # Palabras que delatan el módulo en un mensaje (enrutador de Qwen).
    palabras: str = ""
    # Herramientas de solo lectura (consultas): no cambian datos.
    consultas: frozenset[str] = field(default_factory=frozenset)


MODULOS: tuple[Modulo, ...] = (
    Modulo(
        "mercado",
        "Mercado",
        "Productos que se compran con frecuencia (el sistema aprende cada cuánto "
        "toca reponer cada uno) y la lista de compra en curso para ir al súper.",
        "/mercado",
        (
            "iniciar_compra",
            "agregar_a_lista",
            "ver_lista_compra",
            "quitar_de_lista",
            "agregar_sugeridos_compra",
            "marcar_comprado",
            "que_me_falta",
            "cerrar_compra",
            "cancelar_compra",
            "que_toca_comprar",
            "listar_productos_mercado",
            "crear_producto_mercado",
            "editar_producto_mercado",
            "registrar_compra_mercado",
        ),
        reglas=(
            "«Lista de mercado», «lista de compra» y «lista del súper» son la misma "
            "cosa: la compra en curso. «Agrega/añade X» → agregar_a_lista (todos los "
            "productos en una sola llamada); crear_producto_mercado es otra cosa (el "
            "catálogo). Agregar a la lista no mueve dinero; el gasto "
            "se registra al cerrar la compra con una cuenta. «Compré X [a tanto]» "
            "durante una compra en curso → marcar_comprado. registrar_compra_mercado "
            "es solo para anotar en el historial un producto del catálogo fuera de "
            "una compra; nunca para gastos."
        ),
        palabras=(
            r"lista|mercado|s[uú]per|supermercado|compra|reponer|comprado|"
            r"me falta|qu[eé] (me )?toca comprar|producto"
        ),
        consultas=frozenset(
            {"ver_lista_compra", "que_me_falta", "que_toca_comprar", "listar_productos_mercado"}
        ),
    ),
    Modulo(
        "finanzas",
        "Finanzas",
        "Cuentas con saldo, gastos, ingresos, transferencias, categorías y "
        "presupuestos mensuales.",
        "/finanzas",
        (
            "registrar_gasto",
            "registrar_ingreso",
            "transferir",
            "consultar_saldo",
            "listar_cuentas",
            "gastos_del_mes",
            "listar_movimientos",
            "crear_cuenta",
            "crear_categoria",
            "eliminar_ultimo_movimiento",
            "editar_movimiento",
            "eliminar_movimiento",
            "editar_cuenta",
            "editar_presupuesto",
            "eliminar_presupuesto",
            "definir_presupuesto",
            "avance_presupuesto",
            "listar_presupuestos",
        ),
        reglas=(
            "Montos en pesos colombianos: «mil», «k» o «lucas» = ×1.000; «millón» "
            "= ×1.000.000. «130 mil» son 130000, nunca 130 millones. Si dice que "
            "gastó, pagó o compró algo con un monto, es registrar_gasto con una "
            "categoría de la lista (mapea «súper», «agua y leche» → la más "
            "parecida; si ninguna aplica, «Otros»). Usa las cuentas sin preguntar "
            "si el nombre coincide. Para corregir o borrar un movimiento que no es el "
            "último, primero listar_movimientos (con filtros) para obtener su ref. "
            "«Era de/desde otra cuenta», «era otra categoría» u otro monto → "
            "editar_movimiento (nunca borrar y volver a crear)."
        ),
        palabras=(
            r"gast[eéoa]|pagu[eé]|compr[eé]|saldo|cuenta|ingreso|me pagaron|"
            r"recib[ií]|transfer|presupuesto|plata|dinero|movimiento|\$|\d+\s*(mil|k|lucas)|corrige el (gasto|ingreso)"
        ),
        consultas=frozenset(
            {
                "consultar_saldo",
                "listar_cuentas",
                "gastos_del_mes",
                "listar_movimientos",
                "avance_presupuesto",
                "listar_presupuestos",
            }
        ),
    ),
    Modulo(
        "tareas",
        "Tareas y tiempo",
        "Tareas (con estado, fecha límite, prioridad, checklist y notas), el foco "
        "del día (tareas marcadas con 🎯 para hoy), las vencidas y el cronómetro "
        "de tiempo/pomodoro por tarea.",
        "/tareas",
        (
            "crear_tarea",
            "editar_tarea",
            "dar_foco",
            "tareas_en_foco",
            "completar_tarea",
            "actualizar_avance_tarea",
            "eliminar_tarea",
            "listar_tareas",
            "listar_tareas_pendientes",
            "listar_tareas_recurrentes",
            "ver_tarea",
            "tareas_de_hoy",
            "agregar_item_checklist",
            "marcar_item_checklist",
            "quitar_item_checklist",
            "agregar_nota_a_tarea",
            "iniciar_tiempo",
            "parar_tiempo",
            "tiempo_actual",
            "tiempo_de_hoy",
            "listar_sesiones_tiempo",
            "corregir_sesion_tiempo",
            "tiempo_del_mes",
        ),
        reglas=(
            "Cronometrar no es completar: «empieza/arranca/voy a trabajar en X» → "
            "iniciar_tiempo; «paré/pausa» → parar_tiempo. Solo completar_tarea si "
            "dice que la tarea quedó lista. Si no dice minutos de pomodoro, no los "
            "inventes. «Dale foco / foco para hoy / ponla en foco» → dar_foco (no "
            "toques fechas ni estado). Al editar, cambia solo lo que pidió. "
            "tareas_de_hoy = vencidas o que vencen hoy; tareas_en_foco = las "
            "marcadas para hoy. Al listar tareas recurrentes márcalas con 🔁 y su "
            "periodicidad."
        ),
        palabras=(
            r"tarea|pendiente|hoy|checklist|complet|termin[eé]|cron[oó]metro|"
            r"pomodoro|tiempo|empieza|arranca|par[eé]|pausa|trabajar en|foco|prioridad|sesi[oó]n|olvid[eé] parar|horas"
        ),
        consultas=frozenset(
            {
                "listar_tareas",
                "listar_tareas_pendientes",
                "tareas_de_hoy",
                "tareas_en_foco",
                "ver_tarea",
                "listar_tareas_recurrentes",
                "tiempo_actual",
                "tiempo_de_hoy",
                "listar_sesiones_tiempo",
                "tiempo_del_mes",
            }
        ),
    ),
    Modulo(
        "proyectos",
        "Proyectos",
        "Portafolios que agrupan proyectos; cada proyecto tiene tareas, estado y "
        "su propio cuaderno de notas.",
        "/proyectos",
        (
            "crear_proyecto",
            "listar_proyectos",
            "ver_proyecto",
            "editar_proyecto",
            "mover_proyecto",
            "archivar_proyecto",
            "crear_portafolio",
            "listar_portafolios",
            "editar_portafolio",
            "eliminar_portafolio",
        ),
        palabras=r"proyecto|portafolio|archiv",
        consultas=frozenset({"listar_proyectos", "ver_proyecto", "listar_portafolios"}),
    ),
    Modulo(
        "notas",
        "Notas",
        "Hojas (notas con título opcional y un cuerpo que crece) agrupadas en "
        "cuadernos, con búsqueda por significado.",
        "/notas",
        (
            "crear_hoja",
            "anadir_a_hoja",
            "editar_hoja",
            "mover_hoja",
            "eliminar_hoja",
            "buscar_hojas",
            "listar_hojas",
            "leer_hoja",
            "vincular_hoja",
            "crear_cuaderno",
            "listar_cuadernos",
            "editar_cuaderno",
            "eliminar_cuaderno",
        ),
        reglas=(
            "Para agregar algo a una hoja que ya existe usa anadir_a_hoja "
            "(identifícala por su título); para una idea nueva, crear_hoja. Para "
            "saber qué dice una hoja, leer_hoja (buscar_hojas solo da títulos)."
        ),
        palabras=r"nota|hoja|cuaderno|anota|apunta|idea|busca|qu[eé] pens[eé]|l[eé]e(me)?|qu[eé] dice",
        consultas=frozenset({"buscar_hojas", "listar_hojas", "listar_cuadernos", "leer_hoja"}),
    ),
    Modulo(
        "responsabilidades",
        "Responsabilidades",
        "Pagos y compromisos recurrentes (arriendo, administración, servicios) "
        "con monto, cuenta y fecha del próximo vencimiento.",
        "/responsabilidades",
        (
            "crear_responsabilidad",
            "listar_responsabilidades",
            "pagar_responsabilidad",
            "cumplir_responsabilidad",
            "editar_responsabilidad",
            "eliminar_responsabilidad",
        ),
        reglas=(
            "Si dice que pagó una responsabilidad existente («pagué la "
            "administración») usa pagar_responsabilidad (crea el gasto y avanza la "
            "fecha), no registrar_gasto. Solo crea una responsabilidad si la pide "
            "explícitamente o es un pago recurrente con monto."
        ),
        palabras=r"responsabilidad|arriendo|administraci[oó]n|servicio|cuota|pago recurrente|vence",
        consultas=frozenset({"listar_responsabilidades"}),
    ),
    Modulo(
        "recordatorios",
        "Recordatorios",
        "Avisos por mensaje en una fecha/hora, con recurrencia opcional.",
        "/recordatorios",
        (
            "crear_recordatorio",
            "listar_recordatorios",
            "recordatorios_vencidos",
            "que_tengo_pendiente",
            "posponer_recordatorio",
            "editar_recordatorio",
            "resolver_recordatorio",
            "eliminar_recordatorio",
        ),
        reglas=(
            "«Recuérdame X» es siempre crear_recordatorio (con recurrencia si dice "
            "«cada mes/semana/día»), nunca una responsabilidad. Si no da hora, "
            "usa una cercana (hoy o mañana)."
        ),
        palabras=r"recu[eé]rd|recordatorio|av[ií]same|pospon|pendiente",
        consultas=frozenset({"listar_recordatorios", "recordatorios_vencidos", "que_tengo_pendiente"}),
    ),
    Modulo(
        "general",
        "General",
        "Enlaces a las pantallas de la web.",
        "/",
        ("abrir_pantalla",),
        palabras=r"pantalla|en la (app|web)|abre|abrir|enlace|link",
        consultas=frozenset({"abrir_pantalla"}),
    ),
)

_POR_CLAVE = {m.clave: m for m in MODULOS}
_MODULO_DE: dict[str, str] = {h: m.clave for m in MODULOS for h in m.herramientas}

# Pantallas válidas para abrir_pantalla (nombre → ruta).
PANTALLAS: dict[str, str] = {
    "notas": "/notas",
    "proyectos": "/proyectos",
    "tareas": "/tareas",
    "tiempo": "/tiempo",
    "finanzas": "/finanzas",
    "mercado": "/mercado",
    "lista": "/mercado",
    "responsabilidades": "/responsabilidades",
    "recordatorios": "/recordatorios",
}


def modulo(clave: str) -> Modulo | None:
    return _POR_CLAVE.get(clave)


def modulo_de(herramienta: str) -> str | None:
    return _MODULO_DE.get(herramienta)


def es_consulta(herramienta: str) -> bool:
    m = _POR_CLAVE.get(_MODULO_DE.get(herramienta, ""))
    return bool(m and herramienta in m.consultas)


def enlace_pantalla(nombre: str) -> str | None:
    clave = (nombre or "").strip().lower().strip("/")
    ruta = PANTALLAS.get(clave)
    if ruta is None:
        # tolera «la lista de mercado», «finanzas personales», etc.
        ruta = next((r for k, r in PANTALLAS.items() if k in clave), None)
    if ruta is None:
        return None
    s = get_settings()
    # Sin WEB_BASE_URL explícita, el dominio de la instancia es el de CORS
    # (cada instancia de la familia tiene el suyo).
    base = s.web_base_url or next(iter(s.cors_origin_list), "") or "http://localhost"
    return base.rstrip("/") + ruta


def detectar_modulos(texto: str) -> list[str]:
    """Módulos a los que alude el texto, por palabras clave (sin LLM)."""
    t = texto.lower()
    return [m.clave for m in MODULOS if m.palabras and re.search(m.palabras, t)]


def mapa_para_prompt() -> str:
    """Descripción compacta de la app para el prompt del agente."""
    return "\n".join(
        f"- {m.nombre} (pantalla {m.pantalla}): {m.descripcion}"
        for m in MODULOS
        if m.clave != "general"
    )


def reglas_para_prompt(claves: list[str] | None = None) -> str:
    """Reglas de negocio de los módulos indicados (todos si None)."""
    mods = MODULOS if claves is None else [m for m in MODULOS if m.clave in claves]
    return "\n".join(f"- {m.nombre}: {m.reglas}" for m in mods if m.reglas)
