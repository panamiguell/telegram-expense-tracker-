"""Lectura y escritura de gastos en Google Sheets (gspread + cuenta de servicio)."""
from __future__ import annotations

import logging
from datetime import datetime

from collections.abc import Iterable

import gspread
from gspread.utils import rowcol_to_a1

from models import Gasto, sanitize_cell
from reporte import registros_desde_filas, tabla_resumen

logger = logging.getLogger(__name__)

HOJA_GASTOS = "Gastos"
HOJA_CORRECCIONES = "Correcciones"
HOJA_RESUMEN = "Resumen"

ENCABEZADOS_GASTOS = ["ID", "Registrado", "Fecha", "Monto", "Descripción",
                      "Categoría", "Confianza", "Mensaje original", "Registrado por",
                      "Mensaje ID"]
ENCABEZADOS_CORRECCIONES = ["Fecha", "Descripción", "Categoría modelo", "Categoría correcta"]

COL_CATEGORIA = ENCABEZADOS_GASTOS.index("Categoría") + 1
COL_DESCRIPCION = ENCABEZADOS_GASTOS.index("Descripción") + 1
COL_MONTO = ENCABEZADOS_GASTOS.index("Monto") + 1
COL_MENSAJE_ID = ENCABEZADOS_GASTOS.index("Mensaje ID") + 1


class HojaGastos:
    """Envoltura sobre el Google Sheet. Crea las pestañas si no existen."""

    def __init__(self, credentials_file: str, sheet_id: str) -> None:
        gc = gspread.service_account(filename=credentials_file)
        self._libro = gc.open_by_key(sheet_id)
        self.gastos = self._pestana(HOJA_GASTOS, ENCABEZADOS_GASTOS)
        self.correcciones = self._pestana(HOJA_CORRECCIONES, ENCABEZADOS_CORRECCIONES)

    def _pestana(self, titulo: str, encabezados: list[str]) -> gspread.Worksheet:
        try:
            ws = self._libro.worksheet(titulo)
        except gspread.WorksheetNotFound:
            ws = self._libro.add_worksheet(title=titulo, rows=1000, cols=len(encabezados))
            logger.info("Pestaña '%s' creada", titulo)
        actuales = ws.row_values(1)
        if not any(actuales):
            ws.update(range_name="A1", values=[encabezados])
            ws.freeze(rows=1)
        elif actuales != encabezados and encabezados[: len(actuales)] == actuales:
            # Hoja de una versión anterior: agrega las columnas nuevas al final.
            if ws.col_count < len(encabezados):
                ws.add_cols(len(encabezados) - ws.col_count)
            ws.update(range_name="A1", values=[encabezados])
            logger.info("Encabezados de '%s' actualizados", titulo)
        return ws

    # --- Gastos -----------------------------------------------------------

    def ya_registrado(self, mensaje_id: str) -> bool:
        """True si ya hay gastos guardados para ese mensaje de Telegram."""
        return self.gastos.find(mensaje_id, in_column=COL_MENSAJE_ID) is not None

    def registrar(self, gastos: list[Gasto], mensaje: str, ahora: datetime,
                  usuario: str = "", mensaje_id: str = "") -> None:
        filas = [
            [
                g.id,
                ahora.strftime("%Y-%m-%d %H:%M:%S"),
                g.fecha.isoformat(),
                g.monto,
                sanitize_cell(g.descripcion),
                g.categoria,
                round(g.confianza, 2),
                sanitize_cell(mensaje),
                sanitize_cell(usuario),
                mensaje_id,
            ]
            for g in gastos
        ]
        self.gastos.append_rows(filas, value_input_option="USER_ENTERED", table_range="A1")

    def _fila_de(self, gasto_id: str) -> int | None:
        celda = self.gastos.find(gasto_id, in_column=1)
        return celda.row if celda else None

    def actualizar_categoria(self, gasto_id: str, nueva: str) -> tuple[str, str] | None:
        """Cambia la categoría. Devuelve (descripción, categoría anterior) o None si no existe."""
        fila = self._fila_de(gasto_id)
        if fila is None:
            return None
        valores = self.gastos.row_values(fila)
        descripcion = valores[COL_DESCRIPCION - 1] if len(valores) >= COL_DESCRIPCION else ""
        anterior = valores[COL_CATEGORIA - 1] if len(valores) >= COL_CATEGORIA else ""
        self.gastos.update_cell(fila, COL_CATEGORIA, nueva)
        return descripcion, anterior

    def actualizar_monto(self, gasto_id: str, nuevo: int) -> tuple[str, str] | None:
        """Cambia el monto. Devuelve (descripción, monto anterior como texto) o None si no existe."""
        fila = self._fila_de(gasto_id)
        if fila is None:
            return None
        valores = self.gastos.row_values(fila)
        descripcion = valores[COL_DESCRIPCION - 1] if len(valores) >= COL_DESCRIPCION else ""
        anterior = valores[COL_MONTO - 1] if len(valores) >= COL_MONTO else ""
        self.gastos.update_cell(fila, COL_MONTO, nuevo)
        return descripcion, anterior

    def borrar(self, gasto_id: str) -> bool:
        fila = self._fila_de(gasto_id)
        if fila is None:
            return False
        self.gastos.delete_rows(fila)
        return True

    def leer_gastos(self) -> list[dict]:
        """Todas las filas de Gastos, con números y fechas sin formato (para el resumen)."""
        return self.gastos.get_all_records(value_render_option="UNFORMATTED_VALUE")

    # --- Resumen por categoría y mes ----------------------------------------------

    def escribir_resumen(self, tabla: list[list], ahora: datetime) -> None:
        """Reescribe la pestaña Resumen con la tabla dada (categorías × meses)."""
        try:
            ws = self._libro.worksheet(HOJA_RESUMEN)
        except gspread.WorksheetNotFound:
            ws = self._libro.add_worksheet(title=HOJA_RESUMEN, rows=30, cols=10)
            logger.info("Pestaña '%s' creada", HOJA_RESUMEN)

        n_filas, n_cols = len(tabla), len(tabla[0])
        pie = [[f"Actualizado automáticamente por el bot: {ahora.strftime('%Y-%m-%d %H:%M')}. "
                "No lo edites a mano: se regenera desde la pestaña Gastos."]]
        ws.clear()
        ws.resize(rows=n_filas + 3, cols=max(n_cols, 2))
        ws.update(range_name="A1", values=tabla, value_input_option="RAW")
        ws.update(range_name=f"A{n_filas + 2}", values=pie, value_input_option="RAW")
        ultima = rowcol_to_a1(n_filas, n_cols)
        ws.batch_format([
            # clear() no borra formatos: primero se reinician para no dejar negrillas viejas
            {"range": f"A1:{rowcol_to_a1(n_filas + 3, max(n_cols, 2))}",
             "format": {"textFormat": {"bold": False, "italic": False}}},
            {"range": f"B2:{ultima}",
             "format": {"numberFormat": {"type": "CURRENCY", "pattern": "$#,##0"}}},
            {"range": f"A1:{rowcol_to_a1(1, n_cols)}", "format": {"textFormat": {"bold": True}}},
            {"range": f"A{n_filas}:{ultima}", "format": {"textFormat": {"bold": True}}},
            {"range": f"A{n_filas + 2}", "format": {"textFormat": {"italic": True}}},
        ])
        ws.freeze(rows=1, cols=1)

    def refrescar_resumen(self, orden_categorias: Iterable[str], ahora: datetime) -> None:
        """Lee Gastos y regenera la pestaña Resumen."""
        registros = registros_desde_filas(self.leer_gastos())
        self.escribir_resumen(tabla_resumen(registros, orden_categorias), ahora)

    # --- Correcciones (memoria para el modelo) ------------------------------

    def registrar_correccion(self, descripcion: str, anterior: str, nueva: str, ahora: datetime) -> None:
        self.correcciones.append_row(
            [ahora.strftime("%Y-%m-%d %H:%M:%S"), sanitize_cell(descripcion), anterior, nueva],
            value_input_option="USER_ENTERED",
            table_range="A1",
        )

    def cargar_correcciones(self, limite: int = 40) -> list[tuple[str, str]]:
        """Últimas correcciones como (descripción, categoría correcta)."""
        filas = self.correcciones.get_all_values()[1:]
        return [(f[1], f[3]) for f in filas[-limite:] if len(f) >= 4 and f[1] and f[3]]
