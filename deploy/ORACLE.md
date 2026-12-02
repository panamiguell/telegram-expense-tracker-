# Desplegar el bot en Oracle Cloud (Always Free)

Una máquina virtual gratis donde el bot corre 24/7 y se reinicia solo si falla o si el servidor se reinicia. No hay que abrir puertos: el bot usa *polling* y solo hace conexiones de salida.

Tiempo estimado: 30–45 min la primera vez. Las actualizaciones después toman 1 minuto.

---

## 1. Crear la cuenta

1. Entra a <https://www.oracle.com/cloud/free/> y dale **Start for free**.
2. **País:** Colombia.
3. **Home region:** elígela con cuidado, porque **no se puede cambiar** y las máquinas Always Free solo se crean en esa región. Cualquiera sirve para este bot. Si aparece **Colombia Central (Bogotá)**, elígela.
4. Te piden una **tarjeta de crédito o débito real** (no virtual ni prepago) para verificar identidad. Pueden hacer una retención temporal pequeña, que se devuelve.
5. La activación puede tardar desde minutos hasta unas horas. Te llega un correo cuando esté lista.

## 2. Crear la máquina virtual

1. En la consola, abre el menú ☰ y ve a **Compute → Instances → Create instance**.
2. **Name:** `gastos-bot`.
3. **Image and shape → Edit:**
   - **Image:** **Canonical Ubuntu 24.04** (la normal, *no* la que dice `aarch64`).
   - **Shape:** dale **Change shape**, luego **Virtual machine → Specialty and previous generation**, y elige **VM.Standard.E2.1.Micro**. Debe tener la etiqueta **Always Free-eligible**. Con 1 GB de RAM sobra para este bot.
4. **Networking:** deja *Create new virtual cloud network* y *Create new public subnet*, y verifica que **Assign a public IPv4 address** esté activado.
5. **Add SSH keys:** elige **Generate a key pair for me** y dale **Save private key**.
   - Guarda el archivo como `C:\Users\Mipgu\.ssh\oracle-gastos.key`. Si la carpeta `.ssh` no existe, créala.
   - **No lo pierdas:** sin esa llave no puedes entrar al servidor.
6. Dale **Create**. Espera a que el estado cambie a **RUNNING** (1–3 min) y copia la **Public IP address**.

> Si sale *"Out of capacity"*, prueba otro *Availability domain* en la sección Placement, o vuelve a intentar más tarde.

## 3. Subir el bot (un comando)

1. **Detén el bot en tu PC** con Ctrl+C. Si el bot corre en dos lugares a la vez con el mismo token, Telegram da error de conflicto.
2. En PowerShell, desde la carpeta del bot:

```powershell
cd "$HOME\Documents\Gastos Bot"
powershell -ExecutionPolicy Bypass -File deploy\subir.ps1 -Ip TU_IP_PUBLICA -Llave "$HOME\.ssh\oracle-gastos.key"
```

La primera vez te pregunta si confías en el servidor: escribe `yes`. El script copia el código, el `.env` y `credentials.json`, instala todo y deja el bot corriendo como servicio. Al final debe decir **«OK: el bot está corriendo.»**

3. Escríbele al bot desde Telegram para probar.

## 4. Comandos útiles

Reemplaza `IP` por la IP pública del servidor:

| Para… | Comando |
|---|---|
| Ver el log en vivo | `ssh -i "$HOME\.ssh\oracle-gastos.key" ubuntu@IP "journalctl -u gastos-bot -f"` |
| Reiniciar el bot | `ssh -i "$HOME\.ssh\oracle-gastos.key" ubuntu@IP "sudo systemctl restart gastos-bot"` |
| Detenerlo | `ssh -i "$HOME\.ssh\oracle-gastos.key" ubuntu@IP "sudo systemctl stop gastos-bot"` |
| Entrar al servidor | `ssh -i "$HOME\.ssh\oracle-gastos.key" ubuntu@IP` |

**Para actualizar** después de cambiar el código, el `.env` (por ejemplo, para agregar un usuario) o las credenciales, vuelve a correr el mismo comando del paso 3.

## 5. ⚠️ Evitar que Oracle apague la máquina por "inactiva"

Oracle detiene las máquinas Always Free que considera inactivas, es decir, con poco uso de CPU y red durante 7 días. Este bot usa casi nada, así que es probable que entre en esa categoría. Antes de apagarla, Oracle avisa por correo con una semana de anticipación.

Tienes dos opciones:

- **Recomendada: pasar la cuenta a *Pay As You Go*.** Ve a **Billing & Cost Management → Upgrade and Manage Payment**. Los recursos Always Free siguen siendo gratis y las máquinas de cuentas de pago no se reclaman. Para estar tranquilo, crea un presupuesto con alerta en **Billing → Budgets**: por ejemplo, US$1 con alerta al 50 %. Así te enteras si algo empieza a cobrar.
- **Quedarte en Free Tier:** si llega el correo de aviso o la máquina se detiene, entra a la consola y dale **Start** a la instancia. El servicio arranca solo con la máquina.
