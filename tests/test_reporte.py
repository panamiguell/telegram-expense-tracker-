"""Pruebas del resumen mensual y del comando /resumen (sin red)."""
from __future__ import annotations

import asyncio
import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reporte import (  # noqa: E402
    calcular_resumen, html_reporte, parse_mes, registros_desde_filas, texto_resumen,
)

HOY = date(2026, 12, 27)


def _serial(d: date) -> int:
    return (d - date(1899, 12, 30)).days


def _filas():
    return [
        {"Fecha": _serial(date(2026, 11, 3)), "Monto": 100000, "Categoría": "Mercado",
         "Descripción": "Mercado D1", "Registrado por": "Miguel"},
        {"Fecha": _serial(date(2026, 11, 20)), "Monto": 50000, "Categoría": "Mascotas",
         "Descripción": "Veterinario Luna", "Registrado por": "Pau"},
        {"Fecha": "2026-12-02", "Monto": 120000, "Categoría": "Mercado",
         "Descripción": "Mercado <script>alert(1)</script>", "Registrado por": "Pau"},
        {"Fecha": _serial(date(2026, 12, 10)), "Monto": "$80.000", "Categoría": "Mascotas",
         "Descripción": "Concentrado", "Registrado por": "Miguel"},
        {"Fecha": "", "Monto": 999, "Categoría": "Otros", "Descripción": "fila rota", "Registrado por": ""},
    ]


@pytest.mark.parametrize("arg,esperado", [
    ("", (2026, 12)), ("anterior", (2026, 11)), ("noviembre", (2026, 11)), ("nov", (2026, 11)),
    ("enero", (2026, 1)), ("2025-11", (2025, 11)), ("11/2025", (2025, 11)), ("3", (2026, 3)),
    ("septiembre 2025", (2025, 9)), ("sept", (2026, 9)), ("13", None), ("xyz", None),
])
def test_parse_mes(arg, esperado):
    assert parse_mes(arg, HOY) == esperado


def test_parse_mes_futuro_es_del_anio_pasado():
    assert parse_mes("diciembre", date(2026, 3, 1)) == (2025, 12)


def test_registros_desde_filas():
    regs = registros_desde_filas(_filas())
    assert len(regs) == 4                       # la fila sin fecha se descarta
    assert regs[0].fecha == date(2026, 11, 3)   # número de serie de Sheets
    assert regs[3].monto == 80000               # monto con formato de texto


def test_calcular_resumen():
    r = calcular_resumen(registros_desde_filas(_filas()), 2026, 12, hoy=HOY)
    assert r.total == 200000 and r.n_gastos == 2 and r.dias == 27
    assert r.por_categoria == [("Mercado", 120000), ("Mascotas", 80000)]
    assert r.total_anterior == 150000
    assert r.variacion == pytest.approx(1 / 3)
    assert r.cat_anterior == {"Mercado": 100000, "Mascotas": 50000}
    assert r.acumulado[0] == 0 and r.acumulado[1] == 120000 and r.acumulado[-1] == 200000
    assert len(r.acumulado_anterior) == 30
    assert [k for k, _ in r.totales_mes] == [(2026, 11), (2026, 12)]


def test_mes_sin_datos():
    assert calcular_resumen(registros_desde_filas(_filas()), 2026, 5, hoy=HOY) is None


def test_texto_resumen():
    r = calcular_resumen(registros_desde_filas(_filas()), 2026, 12, hoy=HOY)
    t = texto_resumen(r)
    assert "diciembre 2026" in t and "$200.000" in t and "+33%" in t
    assert "1. Mercado: $120.000 (60%)" in t
    assert "Mayor aumento" in t and "Mascotas" in t


def test_html_escapa_textos_del_usuario():
    r = calcular_resumen(registros_desde_filas(_filas()), 2026, 12, hoy=HOY)
    h = html_reporte(r, datetime(2026, 12, 27, 1, 0))
    assert "<script>alert(1)</script>" not in h
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in h
    assert h.count("<script") == 3   # Plotly, datos JSON y el script del reporte


def test_mas_de_8_categorias_se_agrupan_en_otras():
    from reporte import _datos_html
    filas = [{"Fecha": "2026-12-01", "Monto": 1000 * (i + 1), "Categoría": f"Cat{i}",
              "Descripción": "x", "Registrado por": "M"} for i in range(11)]
    r = calcular_resumen(registros_desde_filas(filas), 2026, 12, hoy=HOY)
    series = _datos_html(r)["apiladas"]
    assert len(series) == 8 and series[-1]["corto"] == "Otras"


def test_cmd_resumen_envia_texto_y_html():
    import bot
    from test_bot import _contexto, _hoja_falsa, _settings
    hoja = _hoja_falsa()
    hoja.leer_gastos.return_value = _filas()
    ctx = _contexto(hoja, MagicMock(), _settings())
    ctx.args = ["anterior"]
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    msg.reply_document = AsyncMock()
    upd = SimpleNamespace(message=msg, effective_user=SimpleNamespace(id=42),
                          effective_chat=SimpleNamespace(id=1))
    asyncio.run(bot.cmd_resumen(upd, ctx))
    assert "noviembre" in msg.reply_text.call_args.args[0]
    kwargs = msg.reply_document.call_args.kwargs
    assert kwargs["filename"].startswith("gastos-") and kwargs["filename"].endswith("-11.html")
    assert b"<!DOCTYPE html>" in kwargs["document"]


def test_cmd_resumen_mes_invalido():
    import bot
    from test_bot import _contexto, _hoja_falsa, _settings
    hoja = _hoja_falsa()
    ctx = _contexto(hoja, MagicMock(), _settings())
    ctx.args = ["patata"]
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    upd = SimpleNamespace(message=msg, effective_user=SimpleNamespace(id=42),
                          effective_chat=SimpleNamespace(id=1))
    asyncio.run(bot.cmd_resumen(upd, ctx))
    assert "No entendí el mes" in msg.reply_text.call_args.args[0]
    hoja.leer_gastos.assert_not_called()


# --- Pestaña Resumen ------------------------------------------------------------

def test_tabla_resumen():
    from config import CATEGORIAS
    from reporte import tabla_resumen
    t = tabla_resumen(registros_desde_filas(_filas()), CATEGORIAS)
    assert t[0] == ["Categoría", "Nov 2026", "Dic 2026", "Promedio mensual"]
    # orden de config.CATEGORIAS: Mercado va antes que Mascotas
    assert t[1] == ["Mercado", 100000, 120000, 110000]
    assert t[2] == ["Mascotas", 50000, 80000, 65000]
    assert t[-1] == ["Total", 150000, 200000, 175000]


def test_tabla_resumen_categoria_fuera_de_config_va_al_final():
    from reporte import tabla_resumen
    filas = _filas() + [{"Fecha": "2026-12-05", "Monto": 7000, "Categoría": "Inventada",
                         "Descripción": "x", "Registrado por": "M"}]
    t = tabla_resumen(registros_desde_filas(filas), ["Mascotas", "Mercado"])
    assert [f[0] for f in t[1:-1]] == ["Mascotas", "Mercado", "Inventada"]


def test_escribir_resumen():
    from sheets import HojaGastos
    ws = MagicMock()
    libro = MagicMock()
    libro.worksheet.return_value = ws
    hoja = HojaGastos.__new__(HojaGastos)
    hoja._libro = libro
    tabla = [["Categoría", "Nov 2026", "Promedio mensual"], ["Mercado", 1, 1], ["Total", 1, 1]]
    hoja.escribir_resumen(tabla, datetime(2026, 12, 27, 9, 0))
    ws.clear.assert_called_once()
    ws.resize.assert_called_once_with(rows=6, cols=3)
    primera = ws.update.call_args_list[0].kwargs
    assert primera == {"range_name": "A1", "values": tabla, "value_input_option": "RAW"}
    formatos = ws.batch_format.call_args.args[0]
    assert formatos[0]["range"] == "A1:C6"            # reinicio de formato
    assert formatos[1]["range"] == "B2:C3"            # moneda en los valores
    ws.freeze.assert_called_once_with(rows=1, cols=1)


def test_resumen_agrupa_varios_cambios_en_una_escritura(monkeypatch):
    import bot
    from test_bot import _hoja_falsa, _settings
    monkeypatch.setattr(bot, "RESUMEN_DEMORA", 0.05)
    hoja = _hoja_falsa()
    bot_data = {"settings": _settings(), "hoja": hoja}

    async def escenario():
        for _ in range(3):
            bot.marcar_resumen_pendiente(bot_data)
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)

    asyncio.run(escenario())
    assert hoja.refrescar_resumen.call_count == 1


def test_registrar_gasto_programa_el_resumen():
    import bot
    from test_bot import _contexto, _g, _hoja_falsa, _settings, _update
    hoja = _hoja_falsa()
    clasificador = MagicMock()
    clasificador.extraer = AsyncMock(return_value=[_g("Almuerzo", 25000)])
    ctx = _contexto(hoja, clasificador, _settings())

    async def escenario():
        await bot.on_text(_update("almuerzo 25 mil"), ctx)
        tarea = ctx.bot_data.get("tarea_resumen")
        assert tarea is not None
        tarea.cancel()

    asyncio.run(escenario())
