"""Extracción y clasificación de gastos con Claude (salida estructurada vía tool use)."""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from anthropic import AsyncAnthropic

from models import Gasto, fecha_larga, unificar_si_un_monto

logger = logging.getLogger(__name__)

TOOL_NAME = "registrar_gastos"

REGLAS = """\
Eres un asistente que convierte mensajes cortos en español (Colombia) en registros de gastos.
Siempre respondes llamando la herramienta `registrar_gastos`.

Reglas:
- Montos en pesos colombianos, como número entero.
  · "mil", "k", "lucas" = ×1.000 (ej. "25 mil" = 25000, "18k" = 18000, "95 lucas" = 95000).
  · "palo", "palos", "millón", "millones" = ×1.000.000 ("1.2 palos" = 1200000).
  · El punto es separador de miles: "87.300" = 87300. La coma puede ser decimal: "1,5 millones" = 1500000.
  · Un número menor a 1000 sin unidad casi siempre significa miles ("almuerzo 25" = 25000);
    asúmelo y baja la confianza a 0.8 o menos.
- Fecha en formato AAAA-MM-DD. Si no se menciona, usa hoy. "ayer" = hoy − 1, "antier" = hoy − 2,
  un día de la semana ("el sábado") = el más reciente que ya pasó.
- Un mensaje puede traer varios gastos, pero SOLO si cada uno tiene su propio monto
  ("taxi 18k y tinto 4.500" = 2 gastos). Si hay UN solo monto, es UN solo gasto aunque mencione
  varias cosas o personas: "135000 ropa pau y migue gimnasio" = una compra de ropa de gimnasio.
  Nunca repitas el mismo monto en varios gastos.
- descripcion: 2 a 6 palabras, empezando en mayúscula, sin el monto.
- categoria: exactamente una de la lista. Si dudas, elige la más probable y baja la confianza.
- confianza: 0 a 1, qué tan seguro estás de la categoría.
- Si el mensaje no describe ningún gasto (saludos, preguntas, etc.), devuelve "gastos": [].
"""


def _tool_schema(categorias: list[str]) -> dict[str, Any]:
    return {
        "name": TOOL_NAME,
        "description": "Registra los gastos identificados en el mensaje del usuario.",
        "input_schema": {
            "type": "object",
            "properties": {
                "gastos": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "fecha": {"type": "string", "description": "AAAA-MM-DD"},
                            "monto": {"type": "integer", "description": "Pesos colombianos"},
                            "descripcion": {"type": "string"},
                            "categoria": {"type": "string", "enum": categorias},
                            "confianza": {"type": "number", "minimum": 0, "maximum": 1},
                        },
                        "required": ["fecha", "monto", "descripcion", "categoria", "confianza"],
                    },
                }
            },
            "required": ["gastos"],
        },
    }


def _ejemplos(hoy: date) -> str:
    """Ejemplos few-shot con fechas relativas a hoy."""
    h = hoy.isoformat()
    ayer = (hoy - timedelta(days=1)).isoformat()
    casos = [
        ("almuerzo 25 mil", [
            {"fecha": h, "monto": 25000, "descripcion": "Almuerzo", "categoria": "Comida fuera", "confianza": 0.95}]),
        ("ayer taxi 18k y tinto 4.500", [
            {"fecha": ayer, "monto": 18000, "descripcion": "Taxi", "categoria": "Transporte", "confianza": 0.95},
            {"fecha": ayer, "monto": 4500, "descripcion": "Tinto", "categoria": "Comida fuera", "confianza": 0.9}]),
        ("mercado en el D1 87.300", [
            {"fecha": h, "monto": 87300, "descripcion": "Mercado D1", "categoria": "Mercado", "confianza": 0.97}]),
        ("pagué internet 95 lucas", [
            {"fecha": h, "monto": 95000, "descripcion": "Internet", "categoria": "Servicios", "confianza": 0.95}]),
        ("gasolina 120", [
            {"fecha": h, "monto": 120000, "descripcion": "Gasolina", "categoria": "Vehículo", "confianza": 0.8}]),
        ("veterinario Luna 80 mil", [
            {"fecha": h, "monto": 80000, "descripcion": "Veterinario Luna", "categoria": "Mascotas", "confianza": 0.97}]),
        ("135000 ropa pau y migue gimnasio", [
            {"fecha": h, "monto": 135000, "descripcion": "Ropa de gimnasio Pau y Migue",
             "categoria": "Ropa y cuidado personal", "confianza": 0.9}]),
        ("hola, cómo vas?", []),
    ]
    lineas = []
    for msg, gastos in casos:
        lineas.append(f'Mensaje: "{msg}"\n→ {json.dumps({"gastos": gastos}, ensure_ascii=False)}')
    return "\n\n".join(lineas)


def construir_system_prompt(
    hoy: date,
    categorias: dict[str, str],
    correcciones: list[tuple[str, str]] | None = None,
) -> str:
    """Arma el prompt de sistema con fecha, categorías, ejemplos y correcciones del usuario."""
    cats = "\n".join(f"- {nombre}: {desc}" for nombre, desc in categorias.items())
    partes = [
        REGLAS,
        f"Hoy es {fecha_larga(hoy)} ({hoy.isoformat()}).",
        f"Categorías disponibles:\n{cats}",
    ]
    # Solo usamos ejemplos cuyas categorías existen (por si editas la lista).
    if {"Comida fuera", "Transporte", "Mercado", "Servicios", "Vehículo", "Mascotas"} <= set(categorias):
        partes.append(f"Ejemplos:\n\n{_ejemplos(hoy)}")
    if correcciones:
        lineas = "\n".join(f'- "{d}" → {c}' for d, c in correcciones)
        partes.append(
            "El usuario corrigió estas clasificaciones antes. Para gastos parecidos, "
            f"usa la categoría corregida:\n{lineas}"
        )
    return "\n\n".join(partes)


class Clasificador:
    """Convierte un mensaje libre en una lista de `Gasto` validados."""

    def __init__(
        self,
        api_key: str,
        model: str,
        categorias: dict[str, str],
        tz: ZoneInfo,
        client: Any | None = None,
    ) -> None:
        self._client = client or AsyncAnthropic(api_key=api_key)
        self._model = model
        self._categorias = categorias
        self._tz = tz
        self._tool = _tool_schema(list(categorias))

    async def extraer(
        self,
        mensaje: str,
        correcciones: list[tuple[str, str]] | None = None,
        ahora: datetime | None = None,
    ) -> list[Gasto]:
        ahora = ahora or datetime.now(self._tz)
        hoy = ahora.date()

        resp = await self._client.messages.create(
            model=self._model,
            max_tokens=1024,
            system=construir_system_prompt(hoy, self._categorias, correcciones),
            tools=[self._tool],
            tool_choice={"type": "tool", "name": TOOL_NAME},
            messages=[{"role": "user", "content": mensaje}],
        )

        bloque = next((b for b in resp.content if getattr(b, "type", None) == "tool_use"), None)
        if bloque is None:
            logger.warning("El modelo no devolvió tool_use para: %r", mensaje)
            return []

        gastos: list[Gasto] = []
        for raw in bloque.input.get("gastos", []):
            try:
                gastos.append(Gasto.from_llm(raw, self._categorias, hoy))
            except (ValueError, TypeError, KeyError) as exc:
                logger.warning("Gasto descartado %r: %s", raw, exc)
        return unificar_si_un_monto(mensaje, gastos)
