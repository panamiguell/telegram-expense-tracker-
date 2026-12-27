"""Configuración del bot de gastos: categorías y variables de entorno."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

# El .env junto a este archivo tiene prioridad sobre variables de entorno del sistema
# (evita que una ANTHROPIC_API_KEY vieja de Windows tape la del proyecto).
load_dotenv(Path(__file__).resolve().parent / ".env", override=True)

# Categoría -> descripción que ve el modelo para decidir.
# Edita, agrega o quita categorías aquí; el bot se adapta solo.
CATEGORIAS: dict[str, str] = {
    "Mercado": "supermercado, tienda de barrio, plaza, D1, Ara, Éxito, víveres para la casa",
    "Comida fuera": "restaurantes, almuerzos, cafés, tintos, domicilios de comida (Rappi), snacks",
    "Transporte": "taxi, Uber, DiDi, inDrive, TransMilenio, SITP, bus intermunicipal",
    "Vehículo": "gasolina, peajes, parqueadero, mantenimiento, lavado, SOAT, impuestos del carro",
    "Vivienda": "arriendo, administración, reparaciones, artículos y muebles para el hogar",
    "Servicios": "luz, agua, gas, internet, plan de celular",
    "Deudas": "pagos de deudas: cuota o pago de tarjeta de crédito, cuotas de préstamos y créditos "
              "(libre inversión, crédito del carro o de la moto), abonos y pagos a personas que "
              "prestaron plata",
    "Salud": "salud de PERSONAS: droguería, medicamentos, citas médicas, medicina prepagada, "
             "odontología (lo de animales va en Mascotas)",
    "Mascotas": "veterinario, vacunas, medicamentos y desparasitantes para animales, concentrado, "
                "arena, peluquería y accesorios de mascotas; las mascotas se llaman Choquis y Luna",
    "Suscripciones": "Netflix, Spotify, software, apps, membresías, gimnasio",
    "Entretenimiento": "cine, conciertos, salidas, bares, hobbies, videojuegos",
    "Ropa y cuidado personal": "ropa, zapatos, peluquería, barbería, cosméticos, aseo personal",
    "Educación": "cursos, libros, matrículas, certificaciones",
    "Regalos": "regalos, detalles, donaciones",
    "Viajes": "tiquetes, hoteles, gastos durante un viaje",
    "Otros": "cualquier gasto que no encaje claramente en otra categoría",
}


@dataclass(frozen=True)
class Settings:
    """Parámetros leídos del archivo .env."""

    telegram_token: str
    anthropic_api_key: str
    anthropic_model: str
    google_sheet_id: str
    google_credentials_file: str
    allowed_user_ids: frozenset[int]
    tz: ZoneInfo
    umbral_confianza: float

    @property
    def categorias(self) -> list[str]:
        return list(CATEGORIAS)

    @classmethod
    def from_env(cls) -> "Settings":
        requeridas = ["TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "GOOGLE_SHEET_ID"]
        faltantes = [v for v in requeridas if not os.getenv(v)]
        if faltantes:
            raise SystemExit(
                "Faltan variables en el archivo .env: " + ", ".join(faltantes)
            )

        ids_raw = os.getenv("ALLOWED_USER_IDS", "")
        ids = frozenset(int(x) for x in ids_raw.replace(" ", "").split(",") if x)

        return cls(
            telegram_token=os.environ["TELEGRAM_BOT_TOKEN"],
            anthropic_api_key=os.environ["ANTHROPIC_API_KEY"],
            anthropic_model=os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5"),
            google_sheet_id=os.environ["GOOGLE_SHEET_ID"],
            google_credentials_file=os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json"),
            allowed_user_ids=ids,
            tz=ZoneInfo(os.getenv("TIMEZONE", "America/Bogota")),
            umbral_confianza=float(os.getenv("CONFIDENCE_THRESHOLD", "0.7")),
        )
