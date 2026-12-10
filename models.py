"""Modelo de datos del gasto y utilidades de formato."""
from __future__ import annotations

import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

MESES_CORTOS = ["ene", "feb", "mar", "abr", "may", "jun",
                "jul", "ago", "sep", "oct", "nov", "dic"]
MESES_LARGOS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
                "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
DIAS_SEMANA = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]

CATEGORIA_POR_DEFECTO = "Otros"


def _nuevo_id() -> str:
    return uuid.uuid4().hex[:8]


@dataclass(frozen=True)
class Gasto:
    """Un gasto ya validado, listo para guardar en la hoja."""

    fecha: date
    monto: int
    descripcion: str
    categoria: str
    confianza: float
    id: str = field(default_factory=_nuevo_id)

    @classmethod
    def from_llm(cls, raw: dict[str, Any], categorias: Iterable[str], hoy: date) -> "Gasto":
        """Valida y normaliza un gasto devuelto por el modelo.

        Raises:
            ValueError: si el monto no es un número positivo.
        """
        categorias = list(categorias)

        monto = int(round(float(raw["monto"])))
        if monto <= 0:
            raise ValueError(f"Monto inválido: {raw.get('monto')!r}")

        try:
            fecha = date.fromisoformat(str(raw.get("fecha", "")))
        except ValueError:
            fecha = hoy

        confianza = float(raw.get("confianza", 0.5))
        confianza = min(max(confianza, 0.0), 1.0)

        categoria = str(raw.get("categoria", "")).strip()
        if categoria not in categorias:
            categoria = CATEGORIA_POR_DEFECTO if CATEGORIA_POR_DEFECTO in categorias else categorias[-1]
            confianza = min(confianza, 0.5)

        descripcion = str(raw.get("descripcion", "")).strip()[:80] or "Sin descripción"

        return cls(fecha=fecha, monto=monto, descripcion=descripcion,
                   categoria=categoria, confianza=confianza)


def format_cop(monto: int) -> str:
    """25000 -> '$25.000'."""
    return "$" + f"{monto:,}".replace(",", ".")


def format_fecha(d: date) -> str:
    """date(2026, 12, 1) -> '1 dic 2026'."""
    return f"{d.day} {MESES_CORTOS[d.month - 1]} {d.year}"


def fecha_larga(d: date) -> str:
    """date(2026, 12, 1) -> 'martes 1 de diciembre de 2026'."""
    return f"{DIAS_SEMANA[d.weekday()]} {d.day} de {MESES_LARGOS[d.month - 1]} de {d.year}"


def sanitize_cell(texto: str) -> str:
    """Evita que un texto que empieza por =, +, - o @ se interprete como fórmula."""
    if texto and texto[0] in "=+-@":
        return "'" + texto
    return texto


_NUMERO = re.compile(r"\d[\d.,]*")


def unificar_si_un_monto(mensaje: str, gastos: list[Gasto]) -> list[Gasto]:
    """Red de seguridad: si el mensaje trae un solo número, no puede haber varios gastos.

    El modelo a veces separa «ropa pau y migue gimnasio 135000» en dos gastos de 135.000.
    Con un único monto escrito, los fusionamos en uno y bajamos la confianza para que
    el bot marque ⚠️ y el usuario revise la categoría.
    """
    if len(gastos) <= 1 or len(_NUMERO.findall(mensaje)) != 1:
        return gastos
    primero = gastos[0]
    partes: list[str] = []
    for g in gastos:
        if g.descripcion not in partes:
            partes.append(g.descripcion)
    return [replace(primero, descripcion=" + ".join(partes)[:80],
                    confianza=min(primero.confianza, 0.6))]


_MONTO = re.compile(
    r"^\$?\s*(\d+(?:[.,]\d+)*)\s*"
    r"(k|mil|lucas?|palos?|mill[oó]n|millones|m)?\s*$"
)
_MULTIPLICADOR = {"k": 1_000, "mil": 1_000, "luca": 1_000, "lucas": 1_000,
                  "palo": 1_000_000, "palos": 1_000_000, "millon": 1_000_000,
                  "millón": 1_000_000, "millones": 1_000_000, "m": 1_000_000}


def parse_monto(texto: str) -> int | None:
    """Convierte un monto escrito a mano en pesos enteros, sin usar el modelo.

    «13500», «13.500», «$13.500», «13,5 mil», «13.5k», «95 lucas», «1.2 palos», «13» (= 13.000).
    Devuelve None si el texto no es solo un monto.
    """
    m = _MONTO.match(texto.strip().lower())
    if not m:
        return None
    numero, unidad = m.group(1), m.group(2)
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", numero):      # 13.500 / 1.200.000 -> miles con punto
        valor = float(numero.replace(".", ""))
    elif re.fullmatch(r"\d{1,3}(,\d{3})+", numero) and not unidad:  # 13,500 -> miles con coma
        valor = float(numero.replace(",", ""))
    else:                                                 # 13,5 / 1.2 -> decimal
        try:
            valor = float(numero.replace(",", "."))
        except ValueError:
            return None
    if unidad:
        valor *= _MULTIPLICADOR[unidad]
    elif valor < 1000:                                    # «13» casi siempre significa 13 mil
        valor *= 1_000
    monto = int(round(valor))
    return monto if monto > 0 else None
