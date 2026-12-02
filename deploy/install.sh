#!/usr/bin/env bash
# Instala o actualiza el bot como servicio systemd en un servidor Ubuntu.
# Se ejecuta en el servidor (subir.ps1 lo llama automáticamente).
set -euo pipefail

APP_DIR="$HOME/gastos-bot"
SERVICE=gastos-bot
cd "$APP_DIR"

for f in .env credentials.json bot.py requirements.txt; do
  [ -f "$f" ] || { echo "ERROR: falta $f en $APP_DIR"; exit 1; }
done
chmod 600 .env credentials.json
sed -i 's/\r$//' .env   # por si viene con saltos de línea de Windows

# Entorno virtual (instala python3-venv si hace falta)
if [ ! -x .venv/bin/python ]; then
  if ! python3 -m venv .venv 2>/dev/null; then
    rm -rf .venv
    echo ">> Instalando python3-venv..."
    sudo apt-get update -y -qq
    sudo apt-get install -y -qq python3-venv
    python3 -m venv .venv
  fi
fi

echo ">> Instalando dependencias..."
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

echo ">> Configurando el servicio..."
sed -e "s#__USER__#$USER#g" -e "s#__APP_DIR__#$APP_DIR#g" deploy/gastos-bot.service \
  | sudo tee /etc/systemd/system/$SERVICE.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable -q $SERVICE
sudo systemctl restart $SERVICE

sleep 5
if systemctl is-active --quiet $SERVICE; then
  echo ">> OK: el bot está corriendo."
else
  echo ">> ERROR: el bot no arrancó. Últimas líneas del log:"
fi
sudo journalctl -u $SERVICE -n 15 --no-pager
