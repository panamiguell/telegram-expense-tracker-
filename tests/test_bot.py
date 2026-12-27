"""Pruebas sin red: el modelo, Google Sheets y Telegram se simulan."""
from __future__ import annotations

import asyncio
import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import CATEGORIAS, Settings  # noqa: E402
from llm import Clasificador, construir_system_prompt  # noqa: E402
from models import Gasto, format_cop, format_fecha, parse_monto, sanitize_cell, unificar_si_un_monto  # noqa: E402

TZ = ZoneInfo("America/Bogota")
HOY = date(2026, 12, 1)


# --- models ------------------------------------------------------------------

def test_formatos():
    assert format_cop(25000) == "$25.000"
    assert format_cop(1200000) == "$1.200.000"
    assert format_fecha(HOY) == "1 dic 2026"
    assert sanitize_cell("=SUM(A1)") == "'=SUM(A1)"
    assert sanitize_cell("Almuerzo") == "Almuerzo"


def test_gasto_valido():
    g = Gasto.from_llm({"fecha": "2026-11-30", "monto": 18000, "descripcion": "Taxi",
                        "categoria": "Transporte", "confianza": 0.95}, CATEGORIAS, HOY)
    assert g.fecha == date(2026, 11, 30) and g.monto == 18000 and g.categoria == "Transporte"
    assert len(g.id) == 8


def test_gasto_categoria_invalida_y_fecha_mala():
    g = Gasto.from_llm({"fecha": "ayer", "monto": "4500", "descripcion": "",
                        "categoria": "Inventada", "confianza": 0.9}, CATEGORIAS, HOY)
    assert g.categoria == "Otros" and g.confianza <= 0.5
    assert g.fecha == HOY and g.descripcion == "Sin descripción"


def test_gasto_monto_invalido():
    with pytest.raises(ValueError):
        Gasto.from_llm({"fecha": "2026-12-01", "monto": 0, "descripcion": "x",
                        "categoria": "Otros", "confianza": 1}, CATEGORIAS, HOY)


# --- llm -----------------------------------------------------------------------

def test_prompt_incluye_fecha_categorias_y_correcciones():
    p = construir_system_prompt(HOY, CATEGORIAS, [("Rappi mercado", "Mercado")])
    assert "martes 1 de diciembre de 2026" in p
    assert "2026-11-30" in p  # ejemplo de "ayer"
    assert "- Vehículo:" in p
    assert '"Rappi mercado" → Mercado' in p


def _cliente_falso(gastos):
    bloque = SimpleNamespace(type="tool_use", input={"gastos": gastos})
    client = MagicMock()
    client.messages.create = AsyncMock(return_value=SimpleNamespace(content=[bloque]))
    return client


def test_clasificador_extrae_y_descarta_invalidos():
    client = _cliente_falso([
        {"fecha": "2026-11-30", "monto": 18000, "descripcion": "Taxi", "categoria": "Transporte", "confianza": 0.95},
        {"fecha": "2026-11-30", "monto": -1, "descripcion": "Malo", "categoria": "Otros", "confianza": 0.5},
    ])
    c = Clasificador("k", "claude-haiku-5-5", CATEGORIAS, TZ, client=client)
    gastos = asyncio.run(c.extraer("ayer taxi 18k", ahora=datetime(2026, 12, 1, 23, 0, tzinfo=TZ)))
    assert [g.descripcion for g in gastos] == ["Taxi"]

    kwargs = client.messages.create.call_args.kwargs
    assert kwargs["tool_choice"] == {"type": "tool", "name": "registrar_gastos"}
    enum = kwargs["tools"][0]["input_schema"]["properties"]["gastos"]["items"]["properties"]["categoria"]["enum"]
    assert enum == list(CATEGORIAS)


# --- bot -----------------------------------------------------------------------

def _settings(ids=frozenset({42})):
    return Settings(telegram_token="123:ABC", anthropic_api_key="k", anthropic_model="m",
                    google_sheet_id="s", google_credentials_file="c.json",
                    allowed_user_ids=ids, tz=TZ, umbral_confianza=0.7)


def _hoja_falsa():
    hoja = MagicMock()
    hoja.cargar_correcciones.return_value = []
    hoja.actualizar_categoria.return_value = ("Taxi", "Transporte")
    hoja.ya_registrado.return_value = False
    return hoja


def test_build_app_registra_handlers():
    import bot
    app = bot.build_app(_settings(), _hoja_falsa(), MagicMock())
    assert len(app.handlers[0]) == 8
    assert app.bot_data["correcciones"] == []


def _contexto(hoja, clasificador, s):
    ctx = MagicMock()
    ctx.bot_data = {"settings": s, "hoja": hoja, "clasificador": clasificador,
                    "correcciones": [], "gastos": {}}
    ctx.user_data = {}
    ctx.bot.send_chat_action = AsyncMock()
    ctx.bot.edit_message_text = AsyncMock()
    return ctx


def _update(texto, user_id=42):
    msg = MagicMock()
    msg.text = texto
    msg.message_id = 77
    msg.date = datetime(2026, 12, 1, 17, 0, tzinfo=ZoneInfo("UTC"))  # 12:00 en Bogotá
    msg.reply_text = AsyncMock()
    return SimpleNamespace(message=msg, effective_user=SimpleNamespace(id=user_id, first_name="Miguel"),
                           effective_chat=SimpleNamespace(id=1), callback_query=None)


def test_on_text_registra_y_responde():
    import bot
    hoja = _hoja_falsa()
    g = Gasto(fecha=HOY, monto=25000, descripcion="Almuerzo", categoria="Comida fuera", confianza=0.95)
    clasificador = MagicMock()
    clasificador.extraer = AsyncMock(return_value=[g])
    upd = _update("almuerzo 25 mil")
    ctx = _contexto(hoja, clasificador, _settings())

    asyncio.run(bot.on_text(upd, ctx))

    hoja.registrar.assert_called_once()
    assert hoja.registrar.call_args.args[3] == "Miguel"
    ahora = clasificador.extraer.call_args.kwargs["ahora"]
    assert ahora.date() == date(2026, 12, 1) and ahora.hour == 12  # hora de envío, en Bogotá
    texto = upd.message.reply_text.call_args.args[0]
    assert "$25.000" in texto and "Comida fuera" in texto and "⚠️" not in texto
    assert g.id in ctx.bot_data["gastos"]


def test_on_text_no_autorizado():
    import bot
    hoja = _hoja_falsa()
    upd = _update("almuerzo 25 mil", user_id=999)
    asyncio.run(bot.on_text(upd, _contexto(hoja, MagicMock(), _settings())))
    hoja.registrar.assert_not_called()
    assert "No autorizado" in upd.message.reply_text.call_args.args[0]


def test_callback_cambiar_categoria_registra_correccion():
    import bot
    hoja = _hoja_falsa()
    s = _settings()
    g = Gasto(fecha=HOY, monto=18000, descripcion="Taxi", categoria="Transporte", confianza=0.6, id="abcd1234")
    ctx = _contexto(hoja, MagicMock(), s)
    ctx.bot_data["gastos"][g.id] = g

    idx = s.categorias.index("Vehículo")
    q = MagicMock()
    q.data = f"cat:{g.id}:{idx}"
    q.answer = AsyncMock()
    q.edit_message_text = AsyncMock()
    upd = SimpleNamespace(callback_query=q, effective_user=SimpleNamespace(id=42))

    asyncio.run(bot.on_callback(upd, ctx))

    hoja.actualizar_categoria.assert_called_once_with(g.id, "Vehículo")
    hoja.registrar_correccion.assert_called_once()
    assert ctx.bot_data["correcciones"] == [("Taxi", "Vehículo")]
    assert "Vehículo" in q.edit_message_text.call_args.args[0]


def test_encabezados_viejos_se_extienden():
    from sheets import ENCABEZADOS_GASTOS, HojaGastos
    ws = MagicMock()
    ws.row_values.return_value = ENCABEZADOS_GASTOS[:-1]
    ws.col_count = len(ENCABEZADOS_GASTOS) - 1
    libro = MagicMock()
    libro.worksheet.return_value = ws
    hoja = HojaGastos.__new__(HojaGastos)
    hoja._libro = libro
    hoja._pestana("Gastos", ENCABEZADOS_GASTOS)
    ws.add_cols.assert_called_once_with(1)
    ws.update.assert_called_once_with(range_name="A1", values=[ENCABEZADOS_GASTOS])


def test_on_text_rechaza_mensajes_largos():
    import bot
    hoja = _hoja_falsa()
    clasificador = MagicMock()
    clasificador.extraer = AsyncMock()
    upd = _update("x" * 600)
    asyncio.run(bot.on_text(upd, _contexto(hoja, clasificador, _settings())))
    clasificador.extraer.assert_not_called()
    assert "muy largo" in upd.message.reply_text.call_args.args[0]


def _g(desc, monto, cat="Otros", conf=0.9):
    return Gasto(fecha=HOY, monto=monto, descripcion=desc, categoria=cat, confianza=conf)


def test_unifica_cuando_hay_un_solo_monto():
    gastos = [_g("Ropa Pau", 135000, "Ropa y cuidado personal"), _g("Gimnasio Migue", 135000, "Suscripciones")]
    out = unificar_si_un_monto("135000 ropa pau y migue gimnasio", gastos)
    assert len(out) == 1
    assert out[0].monto == 135000 and out[0].categoria == "Ropa y cuidado personal"
    assert out[0].descripcion == "Ropa Pau + Gimnasio Migue" and out[0].confianza <= 0.6


def test_no_unifica_con_varios_montos():
    gastos = [_g("Taxi", 18000), _g("Tinto", 4500)]
    assert len(unificar_si_un_monto("ayer taxi 18k y tinto 4.500", gastos)) == 2
    assert len(unificar_si_un_monto("almuerzo 25 mil", [_g("Almuerzo", 25000)])) == 1


def test_on_text_ignora_mensaje_ya_registrado():
    import bot
    hoja = _hoja_falsa()
    hoja.ya_registrado.return_value = True
    clasificador = MagicMock()
    clasificador.extraer = AsyncMock()
    upd = _update("135000 ropa")
    asyncio.run(bot.on_text(upd, _contexto(hoja, clasificador, _settings())))
    hoja.ya_registrado.assert_called_once_with("1:77")
    clasificador.extraer.assert_not_called()
    hoja.registrar.assert_not_called()


def test_on_text_guarda_mensaje_id():
    import bot
    hoja = _hoja_falsa()
    clasificador = MagicMock()
    clasificador.extraer = AsyncMock(return_value=[_g("Almuerzo", 25000)])
    asyncio.run(bot.on_text(_update("almuerzo 25 mil"), _contexto(hoja, clasificador, _settings())))
    assert hoja.registrar.call_args.args[4] == "1:77"


def _query(data, error_al_responder=False):
    from telegram.error import BadRequest
    q = MagicMock()
    q.data = data
    q.message.text = "✅ $135.000 · Ropa\n📁 Otros\n📅 3 dic 2026"
    q.answer = AsyncMock(side_effect=BadRequest("Query is too old") if error_al_responder else None)
    q.edit_message_text = AsyncMock()
    q.edit_message_reply_markup = AsyncMock()
    return q


def test_borrar_con_clic_vencido_no_falla():
    import bot
    hoja = _hoja_falsa()
    hoja.borrar.return_value = True
    q = _query("del:abcd1234", error_al_responder=True)
    upd = SimpleNamespace(callback_query=q, effective_user=SimpleNamespace(id=42))
    asyncio.run(bot.on_callback(upd, _contexto(hoja, MagicMock(), _settings())))  # no debe lanzar
    hoja.borrar.assert_called_once_with("abcd1234")
    assert "Borrado" in q.edit_message_text.call_args.args[0]


def test_responde_el_clic_antes_de_ir_a_sheets():
    import bot
    orden = []
    hoja = _hoja_falsa()
    hoja.borrar.side_effect = lambda gid: orden.append("sheets") or True
    q = _query("del:abcd1234")
    q.answer = AsyncMock(side_effect=lambda *a, **k: orden.append("answer"))
    upd = SimpleNamespace(callback_query=q, effective_user=SimpleNamespace(id=42))
    asyncio.run(bot.on_callback(upd, _contexto(hoja, MagicMock(), _settings())))
    assert orden == ["answer", "sheets"]



@pytest.mark.parametrize("texto,esperado", [
    ("13500", 13500), ("13.500", 13500), ("$13.500", 13500), ("$ 13.500", 13500),
    ("13 mil", 13000), ("13,5 mil", 13500), ("13.5k", 13500), ("95 lucas", 95000),
    ("1.2 palos", 1200000), ("1.200.000", 1200000), ("13", 13000), ("13,500", 13500),
    ("almuerzo 25 mil", None), ("hola", None), ("0", None),
])
def test_parse_monto(texto, esperado):
    assert parse_monto(texto) == esperado


def test_flujo_cambiar_monto():
    import bot
    hoja = _hoja_falsa()
    hoja.actualizar_monto.return_value = ("Ropa", "135000")
    clasificador = MagicMock()
    clasificador.extraer = AsyncMock()
    s = _settings()
    ctx = _contexto(hoja, clasificador, s)
    g = Gasto(fecha=HOY, monto=135000, descripcion="Ropa", categoria="Ropa y cuidado personal",
              confianza=0.9, id="abcd1234")
    ctx.bot_data["gastos"][g.id] = g

    # 1) Clic en «Cambiar monto»
    q = MagicMock()
    q.data = f"amt:{g.id}"
    q.answer = AsyncMock()
    q.message.text = "✅ $135.000 · Ropa\n📁 Ropa y cuidado personal\n📅 1 dic 2026"
    q.message.chat_id, q.message.message_id = 1, 500
    q.message.reply_text = AsyncMock()
    asyncio.run(bot.on_callback(SimpleNamespace(callback_query=q, effective_user=SimpleNamespace(id=42)), ctx))
    assert ctx.user_data["editando_monto"]["gid"] == g.id
    assert "monto correcto" in q.message.reply_text.call_args.args[0]

    # 2) El usuario escribe el monto: se actualiza la hoja, NO se llama al modelo
    upd = _update("13.500")
    asyncio.run(bot.on_text(upd, ctx))
    hoja.actualizar_monto.assert_called_once_with(g.id, 13500)
    clasificador.extraer.assert_not_called()
    hoja.registrar.assert_not_called()
    assert ctx.bot_data["gastos"][g.id].monto == 13500
    assert "editando_monto" not in ctx.user_data
    editado = ctx.bot.edit_message_text.call_args
    assert "$13.500" in editado.args[0] and editado.kwargs["message_id"] == 500
    assert "$135.000 → $13.500" in upd.message.reply_text.call_args.args[0]


def test_si_no_es_monto_se_procesa_como_gasto():
    import bot
    hoja = _hoja_falsa()
    clasificador = MagicMock()
    clasificador.extraer = AsyncMock(return_value=[_g("Almuerzo", 25000)])
    s = _settings()
    ctx = _contexto(hoja, clasificador, s)
    ctx.user_data["editando_monto"] = {"gid": "x", "chat_id": 1, "message_id": 5, "desde": datetime.now(TZ)}
    asyncio.run(bot.on_text(_update("almuerzo 25 mil"), ctx))
    hoja.actualizar_monto.assert_not_called()
    clasificador.extraer.assert_called_once()
    hoja.registrar.assert_called_once()
    assert "editando_monto" not in ctx.user_data


def test_edicion_vencida_se_ignora():
    import bot
    from datetime import timedelta
    hoja = _hoja_falsa()
    clasificador = MagicMock()
    clasificador.extraer = AsyncMock(return_value=[])
    ctx = _contexto(hoja, clasificador, _settings())
    ctx.user_data["editando_monto"] = {"gid": "x", "chat_id": 1, "message_id": 5,
                                       "desde": datetime.now(TZ) - timedelta(minutes=30)}
    asyncio.run(bot.on_text(_update("13500"), ctx))
    hoja.actualizar_monto.assert_not_called()
    clasificador.extraer.assert_called_once()



def test_mensaje_editado_no_rompe_ni_registra():
    """Regresión: editar un mensaje llegaba a on_text con update.message = None."""
    import bot
    from telegram import Chat, Message, Update as TgUpdate, User
    from telegram.ext import MessageHandler
    app = bot.build_app(_settings(), _hoja_falsa(), MagicMock())
    editado = TgUpdate(1, edited_message=Message(
        5, datetime(2026, 12, 20, tzinfo=TZ), Chat(1, "private"),
        from_user=User(42, "Miguel", False), text="almuerzo 25 mil"))
    nuevo = TgUpdate(2, message=Message(
        6, datetime(2026, 12, 20, tzinfo=TZ), Chat(1, "private"),
        from_user=User(42, "Miguel", False), text="almuerzo 25 mil"))
    manejadores = [h for h in app.handlers[0] if isinstance(h, MessageHandler)]
    para_editado = [h.callback.__name__ for h in manejadores if h.check_update(editado)]
    para_nuevo = [h.callback.__name__ for h in manejadores if h.check_update(nuevo)]
    assert para_editado == ["on_editado"]
    assert para_nuevo == ["on_text"]


def test_on_editado_responde_sin_registrar():
    import bot
    hoja = _hoja_falsa()
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    upd = SimpleNamespace(message=None, edited_message=msg, effective_user=SimpleNamespace(id=42))
    asyncio.run(bot.on_editado(upd, _contexto(hoja, MagicMock(), _settings())))
    hoja.registrar.assert_not_called()
    assert "editaste" in msg.reply_text.call_args.args[0]
