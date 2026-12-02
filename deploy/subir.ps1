<#
Sube el bot a tu servidor de Oracle y lo deja corriendo como servicio.
Úsalo la primera vez y cada vez que cambies el código, el .env o las credenciales.

Ejemplo (desde la carpeta del bot):
  powershell -ExecutionPolicy Bypass -File deploy\subir.ps1 -Ip 123.45.67.89 -Llave "$HOME\.ssh\oracle-gastos.key"
#>
param(
    [Parameter(Mandatory = $true)][string]$Ip,
    [Parameter(Mandatory = $true)][string]$Llave,
    [string]$Usuario = "ubuntu"
)

$ErrorActionPreference = "Stop"
$raiz = Split-Path -Parent $PSScriptRoot
$destino = "$Usuario@$Ip"

function Ejecutar([string]$descripcion, [scriptblock]$comando) {
    Write-Host ">> $descripcion" -ForegroundColor Cyan
    & $comando
    if ($LASTEXITCODE -ne 0) { throw "Falló: $descripcion (código $LASTEXITCODE)" }
}

if (-not (Test-Path $Llave)) { throw "No encuentro la llave SSH en $Llave" }

# OpenSSH en Windows rechaza llaves que otros usuarios pueden leer.
icacls $Llave /inheritance:r | Out-Null
icacls $Llave /grant:r "$($env:USERNAME):(R)" | Out-Null

$archivos = @("bot.py", "config.py", "llm.py", "models.py", "sheets.py",
              "requirements.txt", ".env", "credentials.json") |
    ForEach-Object { Join-Path $raiz $_ }
foreach ($a in $archivos) { if (-not (Test-Path $a)) { throw "No encuentro $a" } }
$deploy = @("install.sh", "gastos-bot.service") | ForEach-Object { Join-Path $PSScriptRoot $_ }

Ejecutar "Creando carpetas en el servidor" {
    ssh -i $Llave -o StrictHostKeyChecking=accept-new $destino "mkdir -p ~/gastos-bot/deploy"
}
Ejecutar "Copiando el bot" { scp -i $Llave @archivos "${destino}:~/gastos-bot/" }
Ejecutar "Copiando scripts de instalación" { scp -i $Llave @deploy "${destino}:~/gastos-bot/deploy/" }
Ejecutar "Instalando y arrancando el servicio" {
    ssh -i $Llave $destino "sed -i 's/\r$//' ~/gastos-bot/deploy/install.sh && bash ~/gastos-bot/deploy/install.sh"
}

Write-Host ""
Write-Host "Listo. Para ver el log en vivo:" -ForegroundColor Green
Write-Host "  ssh -i `"$Llave`" $destino `"journalctl -u gastos-bot -f`""
