"""Configuração lida do ambiente (.env). Nenhum segredo fica no código."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

SISTEMAS_URL = os.getenv("NIMBUS_SISTEMAS_URL", "http://localhost:8100")
DIRETORIO_URL = os.getenv("NIMBUS_DIRETORIO_URL", "http://localhost:8765/mcp")
MODELO = os.getenv("GOOGLE_LLM_MODEL", "gemini-3.5-flash-lite")
PORTA_API = int(os.getenv("ESTEIRA_PORTA", "8000"))
HOST_API = os.getenv("ESTEIRA_HOST", "127.0.0.1")

VAR = RAIZ / "var"
VAR.mkdir(exist_ok=True)
DB_PEDIDOS = VAR / "esteira.db"  # pedidos, pendências, acessos e trilha
DB_SESSOES_URL = f"sqlite+aiosqlite:///{VAR / 'adk-sessoes.db'}"  # sessões/eventos do ADK
CAMINHO_POLITICA = RAIZ / "dados" / "politica.json"

APP_NAME = "esteira"
USER_ID = "rh"
DOMINIO_EMAIL = "nimbus.dev"

# Política de repetição ao falar com os sistemas.
MAX_TENTATIVAS = 15
ESPERA_INICIAL_S = 0.4
ESPERA_MAXIMA_S = 4.0
