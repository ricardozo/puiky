"""Atajos deterministas para los comandos más frecuentes (perfil local).

Un modelo pequeño se equivoca a veces hasta en lo obvio. Los comandos más
repetidos —agregar a la lista, ver la lista, parar el cronómetro— tienen una
forma tan fija que se resuelven con un patrón: al instante, sin modelo y sin
errores. Si el mensaje no encaja EXACTO en un patrón, no hay atajo y decide el
modelo (mejor no atajar que atajar mal).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from app.nlu.provider import ToolCall

_LISTA = r"(?:la\s+)?lista(?:\s+de(?:l)?\s+(?:mercado|compras?|s[uú]per|supermercado))?"
_FIN = r"\s*[.!?¡¿]*\s*$"

_AGREGAR = re.compile(
    r"^(?:por\s+favor,?\s+)?(?:agr[eé]ga(?:me|le)?|agregar|a[ñn]ade(?:me)?|a[ñn]adir|"
    r"p[oó]n(?:me)?|poner|anota|apunta|incluye)\s+(?P<items>.+?)\s+(?:a|en)\s+"
    + _LISTA
    + _FIN,
    re.IGNORECASE,
)
_VER = re.compile(
    r"^¿?\s*(?:mu[eé]strame|muestra(?:me)?|ens[eé][ñn]ame|dame|ver|c[oó]mo\s+va|"
    r"qu[eé]\s+(?:hay|tiene|tengo)\s+en|cu[aá]l\s+es)\s+(?:el\s+estado\s+de\s+)?"
    + _LISTA
    + r"(?:\s+(?:ac[aá]|aqu[ií]))?"
    + _FIN,
    re.IGNORECASE,
)
_FALTA = re.compile(r"^¿?\s*qu[eé]\s+me\s+falta(?:\s+por\s+comprar)?" + _FIN, re.IGNORECASE)
_PARAR = re.compile(
    r"^(?:para|pausa|det[eé]n|frena|stop)\s+(?:el\s+|la\s+)?(?:cron[oó]metro|tiempo|pomodoro|reloj|tarea)" + _FIN,
    re.IGNORECASE,
)
_VERBO_ITEM = re.compile(
    r"^(?:agr[eé]ga(?:me|le)?|agregar|a[ñn]ade|a[ñn]adir|p[oó]n|tambi[eé]n)\s+", re.IGNORECASE
)


def _partir(items: str) -> list[str]:
    partes = re.split(r",|;|\s+y\s+|\s+e\s+", items)
    out = []
    for p in partes:
        p = _VERBO_ITEM.sub("", p.strip(" .")).strip(" .")
        if p:
            out.append(p)
    return out


def _vinetas(nombres: list[str]) -> str:
    return "\n".join(f"• {n}" for n in nombres)


def _redactar_lista(acciones) -> str:
    r = acciones[-1].resultado
    if not r.get("ok"):
        return f"No pude ver la lista: {r.get('error', 'error')}"
    if not r.get("hay_compra_en_curso"):
        return "No tienes una lista de compra en curso. Dime qué quieres agregar y la armo."
    items = r.get("items") or []
    if not items:
        return "Tu lista de compra está vacía. ¿Qué le agrego?"
    pend = [i["producto"] for i in items if not i["comprado"]]
    comp = [i["producto"] for i in items if i["comprado"]]
    partes = [f"🛒 Tu lista de compra ({len(items)}):"]
    if pend:
        partes.append(_vinetas(pend))
    if comp:
        partes.append("Ya comprado:\n" + _vinetas(comp))
    return "\n".join(partes)


def _redactar_agregar(acciones) -> str:
    r = acciones[-1].resultado
    if not r.get("ok"):
        return f"No pude agregarlo: {r.get('error', 'error')}"
    partes = []
    if r.get("agregados"):
        partes.append("Agregué a la lista: " + ", ".join(r["agregados"]) + ".")
    if r.get("ya_estaban"):
        partes.append("Ya estaban: " + ", ".join(r["ya_estaban"]) + ".")
    partes.append(f"La lista tiene {r.get('total_en_lista', 0)} productos.")
    return " ".join(partes)


def _redactar_falta(acciones) -> str:
    r = acciones[-1].resultado
    faltan = r.get("faltan") or []
    if r.get("nota"):
        return r["nota"]
    if not faltan:
        return "No te falta nada: ya compraste todo lo de la lista. 🎉"
    return f"Te falta ({len(faltan)}):\n" + _vinetas(faltan)


def _redactar_parar(acciones) -> str:
    r = acciones[-1].resultado
    if not r.get("ok"):
        return r.get("error") or "No había ningún cronómetro corriendo."
    return f"⏹️ Paré el tiempo de «{r['tarea']}»: {r['minutos']} min."


@dataclass
class Atajo:
    llamadas: list[ToolCall]
    redactar: Callable[[list], str]


# «Añadir estropajo, añadir jabón de ropa» (sin decir «a la lista»): solo se
# ataja si la conversación ya venía sobre la lista de mercado.
_SOLO_VERBOS = re.compile(
    r"^(?:agr[eé]ga(?:me|le)?|agregar|a[ñn]ade(?:me)?|a[ñn]adir|p[oó]n(?:me)?|anota|apunta|tambi[eé]n)\s+",
    re.IGNORECASE,
)
_OTRO_MODULO = re.compile(
    r"tarea|nota|hoja|recordatorio|proyecto|cuaderno|gasto|cuenta|\$|\bmil\b|lucas|pesos",
    re.IGNORECASE,
)


def _agregar_en_contexto(t: str) -> Atajo | None:
    if not _SOLO_VERBOS.match(t) or _OTRO_MODULO.search(t):
        return None
    productos = _partir(re.sub(r"\s*[.!]+\s*$", "", t))
    if productos and all(len(p) <= 40 for p in productos):
        return Atajo([ToolCall("agregar_a_lista", {"productos": productos})], _redactar_agregar)
    return None


def resolver(texto: str, contexto_mercado: bool = False) -> Atajo | None:
    t = texto.strip()
    if contexto_mercado:
        a = _agregar_en_contexto(t)
        if a is not None:
            return a
    m = _AGREGAR.match(t)
    if m:
        productos = _partir(m.group("items"))
        if productos:
            return Atajo([ToolCall("agregar_a_lista", {"productos": productos})], _redactar_agregar)
    if _VER.match(t):
        return Atajo([ToolCall("ver_lista_compra", {})], _redactar_lista)
    if _FALTA.match(t):
        return Atajo([ToolCall("que_me_falta", {})], _redactar_falta)
    if _PARAR.match(t):
        return Atajo([ToolCall("parar_tiempo", {})], _redactar_parar)
    return None
