"""Bot de Telegram que registra gastos en Google Sheets.

Escribe en lenguaje natural ("almuerzo 25 mil", "ayer taxi 18k y tinto 4.500")
y el bot guarda fecha, monto, descripción y categoría.

Ejecutar:  python bot.py
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from datetime import datetime, timedelta

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from config import CATEGORIAS, Settings
from llm import Clasificador
from models import Gasto, format_cop, format_fecha, parse_monto
from reporte import (calcular_resumen, etiqueta_corta, html_reporte, parse_mes, registros_desde_filas,
                     tabla_resumen, texto_resumen)
from sheets import HojaGastos

logger = logging.getLogger("gastos_bot")

MAX_CACHE = 500          # gastos recientes en memoria (para reescribir mensajes)
MAX_CORRECCIONES = 40    # correcciones que se pasan al modelo como ejemplos
MAX_LARGO_MENSAJE = 500  # caracteres; acota el costo por mensaje
EDICION_EXPIRA = timedelta(minutes=10)  # tiempo para escribir el monto corregido
RESUMEN_DEMORA = 15.0   # segundos sin cambios antes de regenerar la pestaña Resumen


# --- Pestaña Resumen en segundo plano ------------------------------------------

def marcar_resumen_pendiente(bot_data: dict) -> None:
    """Pide regenerar la pestaña Resumen. Varios cambios seguidos se agrupan en una sola escritura."""
    bot_data["resumen_cambio"] = time.monotonic()
    tarea = bot_data.get("tarea_resumen")
    if tarea is None or tarea.done():
        bot_data["tarea_resumen"] = asyncio.create_task(_trabajador_resumen(bot_data))


async def _trabajador_resumen(bot_data: dict) -> None:
    while True:
        espera = bot_data["resumen_cambio"] + RESUMEN_DEMORA - time.monotonic()
        if espera > 0:
            await asyncio.sleep(espera)
            continue
        inicio = bot_data["resumen_cambio"]
        s: Settings = bot_data["settings"]
        try:
            await asyncio.to_thread(bot_data["hoja"].refrescar_resumen, list(CATEGORIAS), datetime.now(s.tz))
            logger.info("Pestaña Resumen actualizada")
        except Exception:
            logger.exception("No pude actualizar la pestaña Resumen")
        if bot_data["resumen_cambio"] == inicio:   # no llegaron cambios mientras escribía
            return


# --- Helpers de presentación ---------------------------------------------

def texto_gasto(g: Gasto, umbral: float) -> str:
    alerta = "  ⚠️ revisa la categoría" if g.confianza < umbral else ""
    return (
        f"✅ {format_cop(g.monto)} · {g.descripcion}\n"
        f"📁 {g.categoria}{alerta}\n"
        f"📅 {format_fecha(g.fecha)}"
    )


def teclado_gasto(gid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✏️ Cambiar categoría", callback_data=f"chg:{gid}"),
            InlineKeyboardButton("💲 Cambiar monto", callback_data=f"amt:{gid}"),
        ],
        [InlineKeyboardButton("🗑️ Borrar", callback_data=f"del:{gid}")],
    ])


def teclado_categorias(gid: str, categorias: list[str]) -> InlineKeyboardMarkup:
    botones = [InlineKeyboardButton(c, callback_data=f"cat:{gid}:{i}") for i, c in enumerate(categorias)]
    filas = [botones[i:i + 2] for i in range(0, len(botones), 2)]
    filas.append([InlineKeyboardButton("↩️ Cancelar", callback_data=f"back:{gid}")])
    return InlineKeyboardMarkup(filas)


def autorizado(update: Update, s: Settings) -> bool:
    user = update.effective_user
    return user is not None and user.id in s.allowed_user_ids


# --- Comandos --------------------------------------------------------------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    s: Settings = context.bot_data["settings"]
    uid = update.effective_user.id
    if autorizado(update, s):
        await update.message.reply_text(
            "¡Listo! Escríbeme tus gastos en lenguaje natural, por ejemplo:\n"
            "• almuerzo 25 mil\n• ayer taxi 18k y tinto 4.500\n• mercado D1 87.300\n\n"
            "/categorias para ver las categorías."
        )
    else:
        await update.message.reply_text(
            f"Tu ID de Telegram es: {uid}\n\n"
            "Ponlo en ALLOWED_USER_IDS del archivo .env y reinicia el bot."
        )


async def cmd_categorias(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lineas = [f"• {c}: {d}" for c, d in CATEGORIAS.items()]
    await update.message.reply_text("Categorías:\n\n" + "\n".join(lineas))


async def cmd_ayuda(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Mándame un mensaje con el gasto y el monto. Acepto «25 mil», «25k», «25.000», "
        "«95 lucas», «1.2 palos», y fechas como «ayer», «antier» o «el sábado».\n\n"
        "Con los botones puedes cambiar la categoría, corregir el monto o borrar el registro. "
        "Con /resumen te mando el resumen del mes con gráficas (también /resumen noviembre). "
        "Cuando corriges una categoría, la tengo en cuenta para la próxima vez."
    )


async def cmd_resumen(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/resumen [mes]: resumen del mes en el chat + reporte HTML interactivo adjunto."""
    s: Settings = context.bot_data["settings"]
    if not autorizado(update, s):
        await update.message.reply_text("No autorizado. Usa /start para ver tu ID.")
        return
    ahora = datetime.now(s.tz)
    periodo = parse_mes(" ".join(context.args or []), ahora.date())
    if periodo is None:
        await update.message.reply_text(
            "No entendí el mes. Ejemplos: /resumen · /resumen noviembre · /resumen 2026-11 · /resumen anterior")
        return

    await context.bot.send_chat_action(update.effective_chat.id, ChatAction.UPLOAD_DOCUMENT)
    hoja: HojaGastos = context.bot_data["hoja"]
    try:
        filas = await asyncio.to_thread(hoja.leer_gastos)
    except Exception:
        logger.exception("Error leyendo Google Sheets para el resumen")
        await update.message.reply_text("😕 No pude leer la hoja de gastos. Intenta de nuevo en un momento.")
        return

    registros = registros_desde_filas(filas)
    resumen = calcular_resumen(registros, *periodo, hoy=ahora.date())
    if resumen is None:
        meses = sorted({(r.fecha.year, r.fecha.month) for r in registros})
        con_datos = ", ".join(etiqueta_corta(*m) for m in meses[-6:]) or "ninguno todavía"
        await update.message.reply_text(f"No hay gastos registrados en ese mes. Meses con datos: {con_datos}.")
        return

    await update.message.reply_text(texto_resumen(resumen))
    contenido = html_reporte(resumen, ahora).encode("utf-8")
    await update.message.reply_document(
        document=contenido, filename=f"gastos-{resumen.anio}-{resumen.mes:02d}.html",
        caption="Reporte interactivo: ábrelo en el navegador.")

    # Aprovechamos los datos ya leídos para dejar al día la pestaña Resumen.
    try:
        await asyncio.to_thread(hoja.escribir_resumen, tabla_resumen(registros, CATEGORIAS), ahora)
    except Exception:
        logger.exception("No pude actualizar la pestaña Resumen")


async def cmd_cancelar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.user_data.pop("editando_monto", None):
        await update.message.reply_text("Listo, dejé el monto como estaba.")
    else:
        await update.message.reply_text("No había nada que cancelar.")


async def _aplicar_monto(update: Update, context: ContextTypes.DEFAULT_TYPE, texto: str) -> bool:
    """Si el usuario está corrigiendo un monto, lo aplica. Devuelve True si consumió el mensaje."""
    s: Settings = context.bot_data["settings"]
    edicion = context.user_data.get("editando_monto")
    if not edicion:
        return False
    if datetime.now(s.tz) - edicion["desde"] > EDICION_EXPIRA:
        context.user_data.pop("editando_monto", None)
        return False

    nuevo = parse_monto(texto)
    if nuevo is None:
        # No era un monto: cancelamos la edición y el mensaje se procesa como un gasto normal.
        context.user_data.pop("editando_monto", None)
        await update.message.reply_text("(Cancelé la corrección del monto: eso no parece un monto.)")
        return False

    context.user_data.pop("editando_monto", None)
    gid = edicion["gid"]
    hoja: HojaGastos = context.bot_data["hoja"]
    resultado = await asyncio.to_thread(hoja.actualizar_monto, gid, nuevo)
    if resultado is None:
        await update.message.reply_text("No encontré ese gasto en la hoja (¿lo borraste?).")
        return True
    descripcion, anterior_txt = resultado
    marcar_resumen_pendiente(context.bot_data)

    cache: dict[str, Gasto] = context.bot_data["gastos"]
    g = cache.get(gid)
    if g is not None:
        anterior = format_cop(g.monto)
        g = replace(g, monto=nuevo)
        cache[gid] = g
        texto_nuevo = texto_gasto(g, s.umbral_confianza)
    else:
        anterior = anterior_txt
        texto_nuevo = f"✅ {format_cop(nuevo)} · {descripcion}"
    await _seguro(context.bot.edit_message_text(
        texto_nuevo, chat_id=edicion["chat_id"], message_id=edicion["message_id"],
        reply_markup=teclado_gasto(gid)))
    await update.message.reply_text(f"✅ Monto actualizado: {descripcion}\n{anterior} → {format_cop(nuevo)}")
    return True


# --- Mensajes de texto -------------------------------------------------------

async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    s: Settings = context.bot_data["settings"]
    if not autorizado(update, s):
        await update.message.reply_text("No autorizado. Usa /start para ver tu ID.")
        return

    texto = update.message.text.strip()
    if await _aplicar_monto(update, context, texto):
        return
    if len(texto) > MAX_LARGO_MENSAJE:
        await update.message.reply_text(
            f"El mensaje es muy largo (máx. {MAX_LARGO_MENSAJE} caracteres). Envía los gastos en mensajes más cortos."
        )
        return

    # Usamos la hora en que TÚ enviaste el mensaje, no la hora en que el bot lo procesa:
    # si el bot estaba apagado, «hoy» y «ayer» se calculan respecto al envío.
    enviado = update.message.date.astimezone(s.tz)
    clasificador: Clasificador = context.bot_data["clasificador"]
    hoja: HojaGastos = context.bot_data["hoja"]

    # Si Telegram reenvía un mensaje ya procesado (p. ej. el bot se cerró de golpe), no lo duplicamos.
    mensaje_id = f"{update.effective_chat.id}:{update.message.message_id}"
    try:
        if await asyncio.to_thread(hoja.ya_registrado, mensaje_id):
            logger.info("Mensaje %s ya estaba registrado; se ignora", mensaje_id)
            return
    except Exception:
        logger.exception("No pude verificar duplicados; continúo")

    await context.bot.send_chat_action(update.effective_chat.id, ChatAction.TYPING)

    try:
        gastos = await clasificador.extraer(texto, context.bot_data["correcciones"], ahora=enviado)
    except Exception:
        logger.exception("Error llamando al modelo")
        await update.message.reply_text("😕 No pude procesar el mensaje (error con el modelo). Intenta de nuevo.")
        return

    if not gastos:
        await update.message.reply_text(
            "No identifiqué ningún gasto. Prueba algo como «almuerzo 25 mil» o «ayer taxi 18k»."
        )
        return

    try:
        usuario = update.effective_user.first_name or str(update.effective_user.id)
        await asyncio.to_thread(hoja.registrar, gastos, texto, enviado, usuario, mensaje_id)
        marcar_resumen_pendiente(context.bot_data)
    except Exception:
        logger.exception("Error escribiendo en Google Sheets")
        resumen = ", ".join(f"{g.descripcion} {format_cop(g.monto)}" for g in gastos)
        await update.message.reply_text(
            f"Entendí: {resumen}\n…pero no pude guardarlo en Google Sheets. Revisa la conexión y reenvía el mensaje."
        )
        return

    cache: dict[str, Gasto] = context.bot_data["gastos"]
    for g in gastos:
        cache[g.id] = g
        while len(cache) > MAX_CACHE:
            cache.pop(next(iter(cache)))
        await update.message.reply_text(texto_gasto(g, s.umbral_confianza), reply_markup=teclado_gasto(g.id))


async def on_editado(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Editar un mensaje en Telegram no cambia lo que ya se registró: lo avisamos."""
    s: Settings = context.bot_data["settings"]
    if not autorizado(update, s):
        return
    await _seguro(update.edited_message.reply_text(
        "✏️ Vi que editaste este mensaje, pero las ediciones no cambian lo que ya registré.\n"
        "Para corregir, usa los botones del gasto (💲 Cambiar monto, ✏️ Cambiar categoría o 🗑️ Borrar), "
        "o borra el gasto y envíalo de nuevo."
    ))


# --- Botones -----------------------------------------------------------------

async def _seguro(coro) -> None:
    """Ejecuta una llamada a Telegram ignorando errores inofensivos.

    - «Query is too old»: el clic se hizo hace rato (p. ej. con el bot apagado).
    - «Message is not modified»: el mensaje ya tenía ese contenido.
    """
    try:
        await coro
    except BadRequest as exc:
        logger.info("Telegram ignoró la acción: %s", exc)


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    s: Settings = context.bot_data["settings"]
    q = update.callback_query
    if not autorizado(update, s):
        await _seguro(q.answer("No autorizado", show_alert=True))
        return

    # Telegram exige responder el clic en pocos segundos: lo hacemos ANTES de ir a Google Sheets.
    await _seguro(q.answer())

    hoja: HojaGastos = context.bot_data["hoja"]
    cache: dict[str, Gasto] = context.bot_data["gastos"]
    accion, gid, *resto = q.data.split(":")

    if accion == "chg":
        await _seguro(q.edit_message_reply_markup(teclado_categorias(gid, s.categorias)))

    elif accion == "back":
        await _seguro(q.edit_message_reply_markup(teclado_gasto(gid)))

    elif accion == "amt":
        context.user_data["editando_monto"] = {
            "gid": gid,
            "chat_id": q.message.chat_id,
            "message_id": q.message.message_id,
            "desde": datetime.now(s.tz),
        }
        primera_linea = (q.message.text or "").splitlines()[0].lstrip("✅ ").strip()
        await q.message.reply_text(
            f"💲 Escribe el monto correcto para:\n{primera_linea}\n\n"
            "Ej.: 13.500, 13500 o 13 mil. /cancelar para dejarlo igual."
        )

    elif accion == "cat":
        nueva = s.categorias[int(resto[0])]
        resultado = await asyncio.to_thread(hoja.actualizar_categoria, gid, nueva)
        if resultado is None:
            await _seguro(q.edit_message_text(
                f"{q.message.text}\n\n⚠️ No encontré este gasto en la hoja (¿lo borraste?)."))
            return
        descripcion, anterior = resultado
        marcar_resumen_pendiente(context.bot_data)
        if anterior and anterior != nueva:
            await asyncio.to_thread(hoja.registrar_correccion, descripcion, anterior, nueva, datetime.now(s.tz))
            correcciones: list[tuple[str, str]] = context.bot_data["correcciones"]
            correcciones.append((descripcion, nueva))
            del correcciones[:-MAX_CORRECCIONES]

        g = cache.get(gid)
        if g is not None:
            g = replace(g, categoria=nueva, confianza=1.0)
            cache[gid] = g
            texto = texto_gasto(g, s.umbral_confianza)
        else:
            texto = f"✅ {descripcion}\n📁 {nueva}"
        await _seguro(q.edit_message_text(texto, reply_markup=teclado_gasto(gid)))

    elif accion == "del":
        ok = await asyncio.to_thread(hoja.borrar, gid)
        cache.pop(gid, None)
        if ok:
            marcar_resumen_pendiente(context.bot_data)
        primera_linea = (q.message.text or "").splitlines()[0].lstrip("✅ ").strip()
        if ok:
            await _seguro(q.edit_message_text(f"🗑️ Borrado: {primera_linea}"))
        else:
            await _seguro(q.edit_message_text(f"🗑️ {primera_linea} (ya no estaba en la hoja)"))


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Error no controlado", exc_info=context.error)


async def post_init(app: Application) -> None:
    await app.bot.set_my_commands([
        BotCommand("start", "Iniciar / ver mi ID"),
        BotCommand("categorias", "Ver categorías"),
        BotCommand("ayuda", "Cómo escribir los gastos"),
        BotCommand("resumen", "Resumen del mes con gráficas (ej. /resumen noviembre)"),
        BotCommand("cancelar", "Cancelar la corrección de un monto"),
    ])
    marcar_resumen_pendiente(app.bot_data)   # crea/actualiza la pestaña Resumen al arrancar


# --- Main --------------------------------------------------------------------

def build_app(s: Settings, hoja: HojaGastos, clasificador: Clasificador) -> Application:
    app = Application.builder().token(s.telegram_token).post_init(post_init).build()
    app.bot_data.update(
        settings=s,
        hoja=hoja,
        clasificador=clasificador,
        correcciones=hoja.cargar_correcciones(MAX_CORRECCIONES),
        gastos={},
    )
    # Solo mensajes NUEVOS: las ediciones llegan como otro tipo de evento (update.message = None).
    nuevos = filters.UpdateType.MESSAGE
    app.add_handler(CommandHandler("start", cmd_start, filters=nuevos))
    app.add_handler(CommandHandler("categorias", cmd_categorias, filters=nuevos))
    app.add_handler(CommandHandler("ayuda", cmd_ayuda, filters=nuevos))
    app.add_handler(CommandHandler("cancelar", cmd_cancelar, filters=nuevos))
    app.add_handler(CommandHandler("resumen", cmd_resumen, filters=nuevos))
    app.add_handler(MessageHandler(nuevos & filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(MessageHandler(filters.UpdateType.EDITED_MESSAGE & filters.TEXT, on_editado))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_error_handler(on_error)
    return app


def main() -> None:
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        level=logging.INFO,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)

    s = Settings.from_env()
    if not s.allowed_user_ids:
        logger.warning("ALLOWED_USER_IDS está vacío: el bot solo responderá /start con tu ID.")

    hoja = HojaGastos(s.google_credentials_file, s.google_sheet_id)
    clasificador = Clasificador(s.anthropic_api_key, s.anthropic_model, CATEGORIAS, s.tz)
    app = build_app(s, hoja, clasificador)

    logger.info("Bot iniciado. Ctrl+C para detener (espera unos segundos a que cierre).")
    try:
        app.run_polling(allowed_updates=Update.ALL_TYPES)
    except KeyboardInterrupt:
        # Un segundo Ctrl+C mientras se cierra interrumpe el apagado ordenado: no es un error.
        pass
    logger.info("Bot detenido.")


if __name__ == "__main__":
    main()
