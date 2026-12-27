# Bot de gastos: Telegram → Claude → Google Sheets

Le escribes al bot en lenguaje natural y él guarda fecha, monto, descripción y categoría en un Google Sheet.

```
Tú:   ayer taxi 18k y tinto 4.500
Bot:  ✅ $18.000 · Taxi          📁 Transporte     📅 30 nov 2026   [✏️ Cambiar categoría] [🗑️ Borrar]
      ✅ $4.500 · Tinto          📁 Comida fuera   📅 30 nov 2026   [✏️ Cambiar categoría] [🗑️ Borrar]
```

- Entiende «25 mil», «25k», «25.000», «95 lucas», «1.2 palos», «almuerzo 25» (asume miles), y fechas como «ayer», «antier» o «el sábado».
- Un mensaje puede traer varios gastos.
- Si el modelo no está seguro de la categoría, la marca con ⚠️.
- Cuando corriges una categoría con el botón, la corrección queda en la pestaña **Correcciones** y el modelo la usa como ejemplo en los siguientes mensajes. Así aprende tus criterios sin fine-tuning.
- Solo responde a los IDs de Telegram que autorices.
- **`/resumen`** envía el resumen del mes en el chat y un reporte HTML interactivo (gráficas con zoom, comparación con meses anteriores, detalle por categoría). Acepta un mes: `/resumen noviembre`, `/resumen 2026-11`, `/resumen anterior`.
- **💲 Cambiar monto** y **✏️ Cambiar categoría** corrigen un gasto ya registrado; `/cancelar` sale de la corrección.
- La pestaña **Resumen** del Sheet muestra el gasto por categoría (filas) y mes (columnas), con promedio mensual y totales. El bot la regenera sola desde **Gastos** unos segundos después de cada cambio, al arrancar y con cada `/resumen`. No la edites a mano.

## Archivos

| Archivo | Qué hace |
|---|---|
| `bot.py` | Bot de Telegram (mensajes, botones, comandos) |
| `llm.py` | Prompt y llamada a Claude con salida estructurada |
| `sheets.py` | Escritura y lectura en Google Sheets |
| `models.py` | Validación del gasto y formatos |
| `reporte.py` | Resumen mensual: cálculo, texto y reporte HTML |
| `config.py` | **Categorías** (edítalas aquí) y variables de entorno |
| `tests/` | Pruebas sin red (`python -m pytest -q tests`) |

---

## Configuración paso a paso (~30 min)

### 1. Crear el bot en Telegram (5 min)

1. En Telegram, busca **@BotFather** (el de la palomita azul de verificado) y ábrelo.
2. Envía `/newbot`.
3. Escribe el **nombre visible** del bot, por ejemplo `Mis Gastos`.
4. Escribe el **username**, que debe terminar en `bot` y ser único, por ejemplo `miguel_gastos_bot`.
5. BotFather te responde con un **token** parecido a `123456789:AAH...`. Cópialo: va en `TELEGRAM_BOT_TOKEN`.
   - No lo compartas. Si se filtra, en BotFather usa `/revoke` para generar uno nuevo.
6. (Opcional) `/setuserpic` para ponerle foto. Los comandos del menú (`/start`, `/categorias`, `/ayuda`) los configura el bot solo al arrancar.

Tu **ID de Telegram** lo obtienes en el paso 6.

### 2. Crear el Google Sheet (2 min)

1. Crea una hoja nueva en Google Sheets, por ejemplo `Gastos personales`.
2. Copia el ID de la URL: `https://docs.google.com/spreadsheets/d/`**`ESTE_ES_EL_ID`**`/edit`. Va en `GOOGLE_SHEET_ID`.
3. No tienes que crear columnas: el bot crea las pestañas **Gastos** y **Correcciones** con sus encabezados.

### 3. Credenciales de Google Cloud: cuenta de servicio (10 min)

1. Entra a <https://console.cloud.google.com> y crea un proyecto (por ejemplo `bot-gastos`).
2. Ve a **APIs y servicios → Biblioteca**, busca **Google Sheets API** y dale **Habilitar**.
3. Ve a **APIs y servicios → Credenciales → Crear credenciales → Cuenta de servicio**. Ponle un nombre (`bot-gastos`) y créala. No necesita roles.
4. Entra a la cuenta de servicio, abre la pestaña **Claves** y usa **Agregar clave → Crear clave nueva → JSON**. Se descarga un archivo: renómbralo a `credentials.json` y ponlo en la carpeta del bot.
5. Copia el **correo de la cuenta de servicio** (algo como `bot-gastos@tu-proyecto.iam.gserviceaccount.com`).
6. En tu Google Sheet, dale **Compartir**, pega ese correo y dale permiso de **Editor**. ← Este paso es el que más se olvida.

### 4. API key de Claude (3 min)

1. Entra a <https://console.anthropic.com>, agrega un método de pago o créditos y crea una API key. Va en `ANTHROPIC_API_KEY`.
2. El modelo por defecto es `claude-haiku-5-5`, que es rápido y barato. Con el volumen de una persona, el costo es mínimo.

### 5. Instalar y configurar

```bash
cd gastos-bot
python -m venv .venv
# Windows:  .venv\Scripts\activate      macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env        # en macOS/Linux: cp .env.example .env
```

Abre `.env` y llena `TELEGRAM_BOT_TOKEN`, `ANTHROPIC_API_KEY` y `GOOGLE_SHEET_ID`. Deja `ALLOWED_USER_IDS` vacío por ahora.

### 6. Primer arranque y autorizarte

```bash
python bot.py
```

1. En Telegram, abre tu bot (busca su username) y envía `/start`.
2. Te responde «Tu ID de Telegram es: 123456789».
3. Pon ese número en `ALLOWED_USER_IDS` del `.env`, detén el bot (Ctrl+C) y vuelve a correrlo.
4. Escribe «almuerzo 25 mil» y revisa que aparezca en la hoja.

---

## Dejarlo corriendo 24/7

**Guía paso a paso para Oracle Cloud Always Free (gratis):** [`deploy/ORACLE.md`](deploy/ORACLE.md). Incluye un script (`deploy/subir.ps1`) que sube e instala el bot con un solo comando desde Windows.

El bot usa *polling*: él le pregunta a Telegram si hay mensajes nuevos, así que **no necesita URL pública ni abrir puertos**. Basta con que el proceso esté encendido en algún lado:

- **Tu PC:** sirve para probar, pero solo funciona mientras el PC esté prendido.
- **Una VM pequeña** (Azure, GCP, AWS, DigitalOcean): `git clone`, crear el `.env`, y dejarlo con `systemd` o `docker run -d --restart unless-stopped`.
- **Railway, Render o Fly.io:** despliegas el `Dockerfile` incluido y pones las variables del `.env` como *secrets*. Para `credentials.json`, sube el archivo como *secret file* o móntalo como volumen.

Con Docker:

```bash
docker build -t gastos-bot .
docker run -d --restart unless-stopped --env-file .env \
  -v "$(pwd)/credentials.json:/app/credentials.json:ro" --name gastos-bot gastos-bot
```

No subas `.env` ni `credentials.json` a git: ya están en `.gitignore`.

---

## Personalizar

- **Categorías:** edita el diccionario `CATEGORIAS` en `config.py`. La descripción de cada una es lo que el modelo usa para decidir, así que entre más concreta, mejor.
- **Umbral de ⚠️:** `CONFIDENCE_THRESHOLD` en `.env`.
- **Ejemplos del modelo:** la función `_ejemplos()` en `llm.py`. Agrega casos que se repitan en tu día a día.

## Siguiente fase: topes por categoría

1. Crea una pestaña **Presupuesto** con las columnas `Categoría | Tope mensual`.
2. Calcula el gasto del mes por categoría con `SUMIFS` sobre la pestaña Gastos.
3. Agrega al bot un comando `/resumen` y una alerta cuando una categoría pase el 80 % de su tope.
