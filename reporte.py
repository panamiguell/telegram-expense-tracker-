"""Resumen mensual de gastos: cálculo, texto para Telegram y reporte HTML interactivo."""
from __future__ import annotations

import calendar
import html
import json
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from models import MESES_LARGOS, format_cop

MAX_SERIES = 8            # tope de colores categóricos; el resto se agrupa en "Otras"
MAX_MESES_GRAFICA = 12    # meses que se muestran en la comparación
MAX_MESES_PROMEDIO = 6    # meses anteriores que entran al promedio
TOP_GASTOS = 10

_MESES_TEXTO = {
    **{m: i + 1 for i, m in enumerate(MESES_LARGOS)},
    **{m[:3]: i + 1 for i, m in enumerate(MESES_LARGOS)},
    "sept": 9, "setiembre": 9,
}


# --- Datos ---------------------------------------------------------------------

@dataclass(frozen=True)
class Registro:
    fecha: date
    monto: int
    categoria: str
    descripcion: str
    persona: str


def _a_fecha(valor: Any) -> date | None:
    if isinstance(valor, (int, float)) and valor > 0:          # número de serie de Sheets
        return date(1899, 12, 30) + timedelta(days=int(valor))
    texto = str(valor or "").strip()
    if not texto:
        return None
    try:
        return date.fromisoformat(texto[:10])
    except ValueError:
        pass
    for formato in ("%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(texto[:10], formato).date()
        except ValueError:
            continue
    return None


def _a_monto(valor: Any) -> int | None:
    if isinstance(valor, (int, float)):
        return int(round(valor)) if valor > 0 else None
    digitos = re.sub(r"[^\d]", "", str(valor or ""))
    return int(digitos) if digitos and int(digitos) > 0 else None


def registros_desde_filas(filas: Iterable[dict[str, Any]]) -> list[Registro]:
    """Convierte las filas de la pestaña Gastos (get_all_records) en registros válidos."""
    salida: list[Registro] = []
    for f in filas:
        fecha, monto = _a_fecha(f.get("Fecha")), _a_monto(f.get("Monto"))
        if fecha is None or monto is None:
            continue
        salida.append(Registro(
            fecha=fecha,
            monto=monto,
            categoria=str(f.get("Categoría") or "Otros").strip() or "Otros",
            descripcion=str(f.get("Descripción") or "").strip(),
            persona=str(f.get("Registrado por") or "").strip(),
        ))
    return salida


# --- Mes pedido ------------------------------------------------------------------

def mes_anterior(anio: int, mes: int) -> tuple[int, int]:
    return (anio - 1, 12) if mes == 1 else (anio, mes - 1)


def parse_mes(arg: str, hoy: date) -> tuple[int, int] | None:
    """«» = mes actual; «noviembre», «nov 2025», «11», «2025-11», «11/2025», «anterior»."""
    a = arg.strip().lower()
    if not a or a in {"actual", "este", "hoy"}:
        return hoy.year, hoy.month
    if a in {"anterior", "pasado", "mes pasado"}:
        return mes_anterior(hoy.year, hoy.month)

    anio: int | None = None
    if m := re.fullmatch(r"(\d{4})[-/](\d{1,2})", a):
        anio, mes = int(m.group(1)), int(m.group(2))
    elif m := re.fullmatch(r"(\d{1,2})[-/](\d{4})", a):
        mes, anio = int(m.group(1)), int(m.group(2))
    elif m := re.fullmatch(r"(\d{1,2})", a):
        mes = int(m.group(1))
    elif m := re.fullmatch(r"([a-záéíóú]+)\.?(?:\s+(?:de\s+|del\s+)?(\d{4}))?", a):
        mes = _MESES_TEXTO.get(m.group(1).replace("á", "a").replace("é", "e"), 0)
        anio = int(m.group(2)) if m.group(2) else None
    else:
        return None

    if not 1 <= mes <= 12:
        return None
    if anio is None:
        anio = hoy.year - 1 if mes > hoy.month else hoy.year
    return anio, mes


def nombre_mes(anio: int, mes: int, con_anio: bool = True) -> str:
    return f"{MESES_LARGOS[mes - 1]} {anio}" if con_anio else MESES_LARGOS[mes - 1]


def etiqueta_corta(anio: int, mes: int) -> str:
    return f"{MESES_LARGOS[mes - 1][:3].capitalize()} {str(anio)[2:]}"


# --- Cálculo ---------------------------------------------------------------------

@dataclass
class Resumen:
    anio: int
    mes: int
    total: int
    n_gastos: int
    dias: int                                   # días transcurridos (o del mes, si ya terminó)
    por_categoria: list[tuple[str, int]]        # ordenado de mayor a menor
    por_persona: list[tuple[str, int]]
    top_gastos: list[Registro]
    anterior: tuple[int, int] | None            # mes anterior con datos (calendario)
    total_anterior: int | None
    cat_anterior: dict[str, int]
    promedio_cat: dict[str, float]              # promedio de meses previos con datos
    meses_promedio: int
    totales_mes: list[tuple[tuple[int, int], int]]
    cat_por_mes: dict[tuple[int, int], dict[str, int]]
    acumulado: list[int]
    acumulado_anterior: list[int]
    disponibles: list[tuple[int, int]] = field(default_factory=list)

    @property
    def promedio_diario(self) -> int:
        return round(self.total / self.dias) if self.dias else 0

    @property
    def variacion(self) -> float | None:
        if not self.total_anterior:
            return None
        return (self.total - self.total_anterior) / self.total_anterior


def _acumulado(registros: list[Registro], anio: int, mes: int, hasta_dia: int) -> list[int]:
    por_dia = [0] * (hasta_dia + 1)
    for r in registros:
        if r.fecha.year == anio and r.fecha.month == mes and r.fecha.day <= hasta_dia:
            por_dia[r.fecha.day] += r.monto
    salida, suma = [], 0
    for d in range(1, hasta_dia + 1):
        suma += por_dia[d]
        salida.append(suma)
    return salida


def calcular_resumen(registros: list[Registro], anio: int, mes: int, hoy: date) -> Resumen | None:
    """Devuelve None si no hay gastos en ese mes."""
    del_mes = [r for r in registros if r.fecha.year == anio and r.fecha.month == mes]
    if not del_mes:
        return None

    disponibles = sorted({(r.fecha.year, r.fecha.month) for r in registros})
    dias_mes = calendar.monthrange(anio, mes)[1]
    dias = hoy.day if (anio, mes) == (hoy.year, hoy.month) else dias_mes

    cat: dict[str, int] = defaultdict(int)
    per: dict[str, int] = defaultdict(int)
    for r in del_mes:
        cat[r.categoria] += r.monto
        per[r.persona or "Sin nombre"] += r.monto

    cat_por_mes: dict[tuple[int, int], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in registros:
        cat_por_mes[(r.fecha.year, r.fecha.month)][r.categoria] += r.monto

    previos = [k for k in disponibles if k < (anio, mes)][-MAX_MESES_PROMEDIO:]
    promedio_cat: dict[str, float] = defaultdict(float)
    for k in previos:
        for c, v in cat_por_mes[k].items():
            promedio_cat[c] += v / len(previos)

    ant = mes_anterior(anio, mes)
    tiene_ant = ant in cat_por_mes
    acumulado_ant: list[int] = []
    if tiene_ant:
        acumulado_ant = _acumulado(registros, *ant, calendar.monthrange(*ant)[1])

    mostrados = [k for k in disponibles if k <= (anio, mes)][-MAX_MESES_GRAFICA:]

    return Resumen(
        anio=anio, mes=mes,
        total=sum(cat.values()),
        n_gastos=len(del_mes),
        dias=dias,
        por_categoria=sorted(cat.items(), key=lambda kv: kv[1], reverse=True),
        por_persona=sorted(per.items(), key=lambda kv: kv[1], reverse=True),
        top_gastos=sorted(del_mes, key=lambda r: r.monto, reverse=True)[:TOP_GASTOS],
        anterior=ant if tiene_ant else None,
        total_anterior=sum(cat_por_mes[ant].values()) if tiene_ant else None,
        cat_anterior=dict(cat_por_mes[ant]) if tiene_ant else {},
        promedio_cat=dict(promedio_cat),
        meses_promedio=len(previos),
        totales_mes=[(k, sum(cat_por_mes[k].values())) for k in mostrados],
        cat_por_mes={k: dict(cat_por_mes[k]) for k in mostrados},
        acumulado=_acumulado(registros, anio, mes, dias),
        acumulado_anterior=acumulado_ant,
        disponibles=disponibles,
    )


# --- Tabla para la pestaña «Resumen» de Google Sheets -----------------------------

def tabla_resumen(registros: list[Registro], orden_categorias: Iterable[str]) -> list[list[Any]]:
    """Categorías en filas × meses en columnas, con promedio mensual y fila de totales.

    Las categorías siguen el orden de config.CATEGORIAS; las que no estén ahí van al final.
    """
    por_mes: dict[tuple[int, int], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in registros:
        por_mes[(r.fecha.year, r.fecha.month)][r.categoria] += r.monto
    meses = sorted(por_mes)
    con_datos = {c for m in meses for c in por_mes[m]}
    orden = [c for c in orden_categorias if c in con_datos]
    orden += sorted(con_datos - set(orden))

    encabezado = ["Categoría", *[f"{MESES_LARGOS[m - 1][:3].capitalize()} {a}" for a, m in meses],
                  "Promedio mensual"]
    filas: list[list[Any]] = [encabezado]
    for c in orden:
        valores = [por_mes[m].get(c, 0) for m in meses]
        filas.append([c, *valores, round(sum(valores) / len(meses)) if meses else 0])
    totales = [sum(por_mes[m].values()) for m in meses]
    filas.append(["Total", *totales, round(sum(totales) / len(meses)) if meses else 0])
    return filas


# --- Texto para Telegram -------------------------------------------------------------

def _pct(x: float) -> str:
    return f"{x * 100:+.0f}%"


def texto_resumen(r: Resumen) -> str:
    lineas = [f"📊 Resumen de {nombre_mes(r.anio, r.mes)}", ""]
    total = f"💰 Total: {format_cop(r.total)}"
    if r.variacion is not None and r.anterior:
        flecha = "🔺" if r.variacion > 0 else "🔻"
        total += f"  ({flecha} {_pct(r.variacion)} vs {nombre_mes(*r.anterior, con_anio=False)})"
    lineas.append(total)
    lineas.append(f"🧾 {r.n_gastos} gastos · promedio diario {format_cop(r.promedio_diario)}")
    lineas += ["", "Top categorías:"]
    for i, (c, v) in enumerate(r.por_categoria[:5], 1):
        lineas.append(f"{i}. {c}: {format_cop(v)} ({v / r.total:.0%})")

    if r.cat_anterior:
        cambios = [(c, v - r.cat_anterior.get(c, 0)) for c, v in r.por_categoria]
        subio = max(cambios, key=lambda kv: kv[1])
        if subio[1] > 0:
            lineas += ["", f"📈 Mayor aumento vs mes anterior: {subio[0]} (+{format_cop(subio[1])})"]

    if len(r.por_persona) > 1:
        lineas += ["", "Por persona: " + " · ".join(f"{p} {format_cop(v)}" for p, v in r.por_persona)]

    lineas += ["", "📎 Abre el archivo adjunto en el navegador para ver las gráficas interactivas."]
    return "\n".join(lineas)


# --- HTML interactivo ---------------------------------------------------------------

def _datos_html(r: Resumen) -> dict[str, Any]:
    # Categorías para la gráfica apilada: las 7 de mayor gasto en los meses mostrados + "Otras".
    total_cat: dict[str, int] = defaultdict(int)
    for cats in r.cat_por_mes.values():
        for c, v in cats.items():
            total_cat[c] += v
    orden = [c for c, _ in sorted(total_cat.items(), key=lambda kv: kv[1], reverse=True)]
    if len(orden) > MAX_SERIES:
        principales, agrupar = orden[: MAX_SERIES - 1], set(orden[MAX_SERIES - 1:])
    else:
        principales, agrupar = orden, set()

    meses = sorted(r.cat_por_mes)
    series = []
    for c in principales:
        series.append({"nombre": c, "valores": [r.cat_por_mes[k].get(c, 0) for k in meses]})
    if agrupar:
        series.append({
            "nombre": "Otras (" + ", ".join(sorted(agrupar)) + ")",
            "corto": "Otras",
            "valores": [sum(v for c, v in r.cat_por_mes[k].items() if c in agrupar) for k in meses],
        })

    return {
        "titulo": nombre_mes(r.anio, r.mes).capitalize(),
        "anterior": nombre_mes(*r.anterior).capitalize() if r.anterior else None,
        "categorias": [{"nombre": c, "valor": v} for c, v in r.por_categoria],
        "meses": [etiqueta_corta(*k) for k in meses],
        "mesActual": etiqueta_corta(r.anio, r.mes),
        "apiladas": series,
        "acumulado": r.acumulado,
        "acumuladoAnterior": r.acumulado_anterior,
    }


def _tabla_categorias(r: Resumen) -> str:
    filas = []
    todas = [c for c, _ in r.por_categoria] + sorted(set(r.cat_anterior) - {c for c, _ in r.por_categoria})
    actual = dict(r.por_categoria)
    for c in todas:
        v = actual.get(c, 0)
        a = r.cat_anterior.get(c)
        p = r.promedio_cat.get(c)
        if a is None:
            dif = "—"
        else:
            d = v - a
            icono = "▲" if d > 0 else ("▼" if d < 0 else "＝")
            clase = "sube" if d > 0 else ("baja" if d < 0 else "")
            dif = f'<span class="{clase}">{icono} {format_cop(abs(d))}</span>'
        filas.append(
            f"<tr><td>{html.escape(c)}</td><td class=num>{format_cop(v)}</td>"
            f"<td class='num opc'>{format_cop(a) if a is not None else '—'}</td><td class=num>{dif}</td>"
            f"<td class='num opc'>{format_cop(round(p)) if p else '—'}</td></tr>"
        )
    ant = html.escape(nombre_mes(*r.anterior, con_anio=False).capitalize()) if r.anterior else "Mes anterior"
    prom = f"Promedio {r.meses_promedio} {'mes' if r.meses_promedio == 1 else 'meses'} previos" \
        if r.meses_promedio else "Promedio previo"
    return (
        "<table><thead><tr><th>Categoría</th><th class=num>Este mes</th>"
        f"<th class='num opc'>{ant}</th><th class=num>Diferencia</th><th class='num opc'>{prom}</th></tr></thead>"
        f"<tbody>{''.join(filas)}</tbody>"
        f"<tfoot><tr><td>Total</td><td class=num>{format_cop(r.total)}</td>"
        f"<td class='num opc'>{format_cop(r.total_anterior) if r.total_anterior else '—'}</td><td></td><td class=opc></td></tr></tfoot>"
        "</table>"
    )


def _tabla_top(r: Resumen) -> str:
    filas = "".join(
        f"<tr><td>{g.fecha.day:02d}/{g.fecha.month:02d}</td><td>{html.escape(g.descripcion)}</td>"
        f"<td class=opc>{html.escape(g.categoria)}</td><td class=opc>{html.escape(g.persona)}</td>"
        f"<td class=num>{format_cop(g.monto)}</td></tr>"
        for g in r.top_gastos
    )
    return ("<table><thead><tr><th>Fecha</th><th>Descripción</th><th class=opc>Categoría</th><th class=opc>Quién</th>"
            f"<th class=num>Monto</th></tr></thead><tbody>{filas}</tbody></table>")


def _tiles(r: Resumen) -> str:
    if r.variacion is not None and r.anterior:
        sube = r.variacion > 0
        delta = (f'<div class="delta {"sube" if sube else "baja"}">{"▲" if sube else "▼"} '
                 f'{abs(r.variacion):.0%} vs {html.escape(nombre_mes(*r.anterior, con_anio=False))}</div>')
    else:
        delta = '<div class="delta">Sin mes anterior para comparar</div>'
    top_c, top_v = r.por_categoria[0]
    return f"""
    <div class="tiles">
      <div class="tile hero"><div class="label">Total del mes</div>
        <div class="value">{format_cop(r.total)}</div>{delta}</div>
      <div class="tile"><div class="label">Categoría con más gasto</div>
        <div class="value small">{html.escape(top_c)}</div>
        <div class="delta">{format_cop(top_v)} · {top_v / r.total:.0%} del total</div></div>
      <div class="tile"><div class="label">Gastos registrados</div>
        <div class="value">{r.n_gastos}</div><div class="delta">en {r.dias} días</div></div>
      <div class="tile"><div class="label">Promedio diario</div>
        <div class="value">{format_cop(r.promedio_diario)}</div></div>
    </div>"""


def html_reporte(r: Resumen, generado: datetime) -> str:
    datos = json.dumps(_datos_html(r), ensure_ascii=False).replace("</", "<\\/")
    personas = ""
    if len(r.por_persona) > 1:
        personas = "<h2>Por persona</h2><table><tbody>" + "".join(
            f"<tr><td>{html.escape(p)}</td><td class=num>{format_cop(v)}</td>"
            f"<td class=num>{v / r.total:.0%}</td></tr>" for p, v in r.por_persona) + "</tbody></table>"
    return (_PLANTILLA
            .replace("__TITULO__", html.escape(nombre_mes(r.anio, r.mes).capitalize()))
            .replace("__GENERADO__", generado.strftime("%d/%m/%Y %H:%M"))
            .replace("__TILES__", _tiles(r))
            .replace("__TABLA_CATEGORIAS__", _tabla_categorias(r))
            .replace("__TABLA_TOP__", _tabla_top(r))
            .replace("__PERSONAS__", personas)
            .replace("__DATOS__", datos))


_PLANTILLA = r"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Gastos · __TITULO__</title>
<script src="https://cdn.plot.ly/plotly-basic-2.35.2.min.js" charset="utf-8"></script>
<style>
  .viz-root {
    color-scheme: light;
    --page: #f9f9f9; --surface-1: #ffffff;
    --text-primary: #191919; --text-secondary: #666666;
    --grid: #e7e7e7; --axis: #c2c2c2; --border: rgba(11,11,11,0.10);
    --series-1: #257de0; --series-2: #f47230; --series-3: #00b894; --series-4: #f2a600;
    --series-5: #ee7fac; --series-6: #008a17; --series-7: #6a4ce2; --series-8: #ec4647;
    --sube: #dc3c3d; --baja: #006c10;
  }
  @media (prefers-color-scheme: dark) {
    .viz-root {
      color-scheme: dark;
      --page: #0b0b0b; --surface-1: #191919;
      --text-primary: #efefef; --text-secondary: #9c9c9c;
      --grid: #303030; --axis: #474747; --border: rgba(255,255,255,0.10);
      --series-1: #338ced; --series-2: #e76624; --series-3: #00a888; --series-4: #d28e05;
      --series-5: #e24d8b; --series-6: #0aac23; --series-7: #9887ef; --series-8: #eb6263;
      --sube: #eb6263; --baja: #53c556;
    }
  }
  * { box-sizing: border-box; }
  body { margin: 0; }
  .viz-root { background: var(--page); color: var(--text-primary); min-height: 100vh;
    font-family: system-ui, -apple-system, "Segoe UI", sans-serif; padding: 24px 16px 48px; }
  main { max-width: 980px; margin: 0 auto; }
  header h1 { font-size: 24px; font-weight: 600; margin: 0 0 4px; }
  header p { margin: 0; color: var(--text-secondary); font-size: 14px; }
  h2 { font-size: 16px; font-weight: 600; margin: 32px 0 4px; }
  .sub { color: var(--text-secondary); font-size: 13px; margin: 0 0 12px; }
  .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-top: 20px; }
  .tile { background: var(--surface-1); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }
  .tile .label { color: var(--text-secondary); font-size: 13px; }
  .tile .value { font-size: 28px; font-weight: 600; margin-top: 6px; }
  .tile.hero { grid-column: span 2; }
  .tile.hero .value { font-size: 48px; line-height: 1.1; white-space: nowrap; }
  .tile .value.small { font-size: 22px; }
  .tile .delta { font-size: 13px; color: var(--text-secondary); margin-top: 6px; }
  .sube, .tile .delta.sube { color: var(--sube); } .baja, .tile .delta.baja { color: var(--baja); }
  @media (max-width: 640px) {
    .tile.hero { grid-column: auto; }
    .tile.hero .value { font-size: 40px; }
    .opc { display: none; }
    th, td { padding: 8px; }
  }
  .card { background: var(--surface-1); border: 1px solid var(--border); border-radius: 12px; padding: 12px; }
  .chart { width: 100%; height: 360px; }
  table { width: 100%; border-collapse: collapse; background: var(--surface-1); border: 1px solid var(--border);
    border-radius: 12px; overflow: hidden; font-size: 14px; }
  th, td { padding: 8px 12px; text-align: left; border-bottom: 1px solid var(--grid); }
  th { color: var(--text-secondary); font-weight: 500; font-size: 13px; }
  td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
  tfoot td { font-weight: 600; border-bottom: none; }
  .tabla-scroll { overflow-x: auto; }
  footer { color: var(--text-secondary); font-size: 12px; margin-top: 32px; }
</style>
</head>
<body>
<div class="viz-root"><main>
  <header>
    <h1>Gastos de __TITULO__</h1>
    <p>Generado el __GENERADO__ · pasa el cursor o toca las gráficas para ver los valores; arrastra para hacer zoom y haz doble clic para volver.</p>
  </header>
  __TILES__

  <h2>¿En qué se fue la plata este mes?</h2>
  <p class="sub">Gasto por categoría, de mayor a menor.</p>
  <div class="card"><div id="g-categorias" class="chart"></div></div>

  <h2>Comparación con los meses anteriores</h2>
  <p class="sub">Gasto mensual por categoría. Haz clic en una categoría de la leyenda para ocultarla o mostrarla.</p>
  <div class="card"><div id="g-meses" class="chart"></div></div>

  <h2>¿Voy mejor o peor que el mes pasado?</h2>
  <p class="sub" id="sub-acumulado">Gasto acumulado día a día.</p>
  <div class="card"><div id="g-acumulado" class="chart"></div></div>

  <h2>Detalle por categoría</h2>
  <div class="tabla-scroll">__TABLA_CATEGORIAS__</div>

  <h2>Los 10 gastos más grandes del mes</h2>
  <div class="tabla-scroll">__TABLA_TOP__</div>

  __PERSONAS__

  <footer>Reporte generado por el bot de gastos. Requiere conexión a internet para cargar las gráficas.</footer>
</main></div>

<script id="datos" type="application/json">__DATOS__</script>
<script>
(function () {
  const D = JSON.parse(document.getElementById("datos").textContent);
  const root = document.querySelector(".viz-root");
  const cop = v => "$" + Math.round(v).toLocaleString("es-CO");
  const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

  function tema() {
    const cs = getComputedStyle(root), v = n => cs.getPropertyValue(n).trim();
    return {
      surface: v("--surface-1"), text: v("--text-primary"), text2: v("--text-secondary"),
      grid: v("--grid"), axis: v("--axis"),
      series: [1,2,3,4,5,6,7,8].map(i => v("--series-" + i)),
    };
  }

  function base(t, extra) {
    return Object.assign({
      paper_bgcolor: t.surface, plot_bgcolor: t.surface,
      font: { family: 'system-ui, -apple-system, "Segoe UI", sans-serif', color: t.text2, size: 12 },
      separators: ",.",
      margin: { l: 8, r: 16, t: 8, b: 8 },
      hoverlabel: { bgcolor: t.surface, bordercolor: t.grid, font: { color: t.text, size: 13 } },
      dragmode: "zoom",
    }, extra);
  }
  const ejeValor = t => ({ gridcolor: t.grid, gridwidth: 1, zeroline: true, zerolinecolor: t.axis,
                           tickprefix: "$", tickformat: "~s", automargin: true, fixedrange: false });
  const ejeCat = t => ({ showgrid: false, linecolor: t.axis, automargin: true, tickfont: { color: t.text2 } });
  const config = { responsive: true, displaylogo: false, locale: "es",
                   modeBarButtonsToRemove: ["lasso2d", "select2d", "autoScale2d"] };

  function dibujar() {
    const t = tema();

    // 1) Categorías del mes: una sola serie → un solo color (slot 1), barras horizontales ordenadas.
    const cats = D.categorias.slice().reverse();
    const total = D.categorias.reduce((a, c) => a + c.valor, 0);
    Plotly.react("g-categorias", [{
      type: "bar", orientation: "h",
      y: cats.map(c => c.nombre), x: cats.map(c => c.valor),
      marker: { color: t.series[0], cornerradius: 4 },
      text: cats.map(c => cop(c.valor)), textposition: "outside", cliponaxis: false,
      textfont: { color: t.text, size: 12 },
      customdata: cats.map(c => [esc(c.nombre), cop(c.valor), (100 * c.valor / total).toFixed(0) + "%"]),
      hovertemplate: "<b>%{customdata[1]}</b> · %{customdata[2]}<br>%{customdata[0]}<extra></extra>",
      width: 0.6,
    }], base(t, {
      height: Math.max(260, 34 * cats.length + 40),
      xaxis: Object.assign(ejeValor(t), { rangemode: "tozero" }),
      yaxis: ejeCat(t), bargap: 0.35, showlegend: false,
      margin: { l: 8, r: 80, t: 8, b: 8 },
    }), config);
    document.getElementById("g-categorias").style.height = Math.max(260, 34 * cats.length + 40) + "px";

    // 2) Meses × categoría: barras apiladas, colores fijos por categoría (máx. 8 series).
    const meses = D.meses;
    const anchoPlot = Math.max(200, document.getElementById("g-meses").clientWidth - 80);
    const gap = Math.max(0.3, 1 - 40 / (anchoPlot / Math.max(1, meses.length)));
    Plotly.react("g-meses", D.apiladas.map((s, i) => ({
      type: "bar", name: s.corto || s.nombre, x: meses, y: s.valores,
      marker: { color: t.series[i], line: { color: t.surface, width: 2 } },
      customdata: s.valores.map(v => [esc(s.nombre), cop(v)]),
      hovertemplate: "<b>%{customdata[1]}</b><br>%{customdata[0]} · %{x}<extra></extra>",
    })), base(t, {
      barmode: "stack", bargap: gap,
      xaxis: Object.assign(ejeCat(t), { type: "category" }),
      yaxis: ejeValor(t),
      legend: { orientation: "h", y: -0.18, traceorder: "normal", font: { color: t.text2 } },
      hovermode: "x unified",
      margin: { l: 8, r: 16, t: 8, b: 8 },
    }), config);

    // 3) Acumulado diario: mes actual (acento) vs mes anterior (gris de apoyo).
    const dias = D.acumulado.map((_, i) => i + 1);
    const trazas = [];
    if (D.acumuladoAnterior.length) {
      const diasAnt = D.acumuladoAnterior.map((_, i) => i + 1);
      trazas.push({
        type: "scatter", mode: "lines", name: D.anterior, x: diasAnt, y: D.acumuladoAnterior,
        line: { color: t.text2, width: 2, shape: "hv" },
        customdata: D.acumuladoAnterior.map(cop),
        hovertemplate: "<b>%{customdata}</b> · " + esc(D.anterior) + "<extra></extra>",
      });
    }
    trazas.push({
      type: "scatter", mode: "lines", name: D.titulo, x: dias, y: D.acumulado,
      line: { color: t.series[0], width: 2, shape: "hv" },
      customdata: D.acumulado.map(cop),
      hovertemplate: "<b>%{customdata}</b> · " + esc(D.titulo) + "<extra></extra>",
    });
    trazas.push({   // punto final del mes actual
      type: "scatter", mode: "markers", showlegend: false, hoverinfo: "skip",
      x: [dias[dias.length - 1]], y: [D.acumulado[D.acumulado.length - 1]],
      marker: { size: 9, color: t.series[0], line: { color: t.surface, width: 2 } },
    });
    Plotly.react("g-acumulado", trazas, base(t, {
      xaxis: Object.assign(ejeCat(t), { title: { text: "Día del mes", font: { size: 12, color: t.text2 } },
                                        range: [0.5, 31.5], dtick: 5 }),
      yaxis: Object.assign(ejeValor(t), { rangemode: "tozero" }),
      legend: { orientation: "h", y: -0.22, font: { color: t.text2 } },
      hovermode: "x unified",
    }), config);
    if (D.acumuladoAnterior.length) {
      const hoyAct = D.acumulado[D.acumulado.length - 1];
      const mismoDiaAnt = D.acumuladoAnterior[Math.min(dias.length, D.acumuladoAnterior.length) - 1];
      const dif = hoyAct - mismoDiaAnt;
      document.getElementById("sub-acumulado").textContent =
        `Gasto acumulado día a día. Al día ${dias.length} llevas ${cop(hoyAct)}: ` +
        `${cop(Math.abs(dif))} ${dif > 0 ? "más" : "menos"} que ${D.anterior} a la misma altura.`;
    }
  }

  dibujar();
  let espera; window.addEventListener("resize", () => { clearTimeout(espera); espera = setTimeout(dibujar, 200); });
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", dibujar);
})();
</script>
</body>
</html>
"""
