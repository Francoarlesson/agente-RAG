import asyncio
import json
import os
import threading
import time
from datetime import datetime, time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from fastapi.responses import PlainTextResponse
from langchain_core.messages import HumanMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel

from ferramentas import recarregar_db
from motor import LLM_MODEL, limpar_historico, responder

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
PASTA_DADOS = BASE_DIR / "dados"
PASTA_DADOS.mkdir(exist_ok=True)
ARQUIVO_ESTADO = PASTA_DADOS / "estado_atendimento.json"

# --- Configurações Meta Cloud API (mantidas como fallback) ---
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
WHATSAPP_PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
WEBHOOK_VERIFY_TOKEN = os.getenv("WEBHOOK_VERIFY_TOKEN", "meu_token_secreto")
WHATSAPP_API_VERSION = os.getenv("WHATSAPP_API_VERSION", "v25.0")

# --- Configurações Evolution API (Docker local) ---
EVOLUTION_URL = os.getenv("EVOLUTION_URL", "http://localhost:8080").rstrip("/")
EVOLUTION_API_KEY = os.getenv("EVOLUTION_API_KEY", "agente-rag-chave-2026")
EVOLUTION_INSTANCE = os.getenv("EVOLUTION_INSTANCE", "agente-rag")

# --- Regras de Proteção e Atendimento ---
PAUSA_HUMANA_HORAS = float(os.getenv("PAUSA_HUMANA_HORAS", "48"))
DEBOUNCE_SEGUNDOS = float(os.getenv("DEBOUNCE_SEGUNDOS", "10"))
DIGITANDO_MIN_SEGUNDOS = float(os.getenv("DIGITANDO_MIN_SEGUNDOS", "1.5"))
DIGITANDO_MAX_MS = int(os.getenv("DIGITANDO_MAX_MS", "6000"))
MAX_IDADE_MENSAGEM_SEGUNDOS = int(os.getenv("MAX_IDADE_MENSAGEM_SEGUNDOS", "90"))
NUMERO_ADMIN_ENV = os.getenv("NUMERO_ADMIN", "").strip()

# --- Controle de Horário de Funcionamento ---
HORARIO_ATIVO = os.getenv("HORARIO_ATIVO", "false").strip().lower() == "true"
FUSO_HORARIO = os.getenv("FUSO_HORARIO", "America/Sao_Paulo").strip()
MODO_FORA_HORARIO = os.getenv("MODO_FORA_HORARIO", "atender_com_aviso").strip().lower()
HORARIO_SEMANA = os.getenv("HORARIO_SEMANA", "08:00-18:00")
HORARIO_SABADO = os.getenv("HORARIO_SABADO", "08:00-12:00")
HORARIO_DOMINGO = os.getenv("HORARIO_DOMINGO", "")
DESCRICAO_HORARIO = os.getenv(
    "DESCRICAO_HORARIO",
    "segunda a sexta das 08h às 18h e sábado das 08h às 12h",
)
COOLDOWN_AVISO_FECHADO_HORAS = float(os.getenv("COOLDOWN_AVISO_FECHADO_HORAS", "6"))
MENSAGEM_FORA_HORARIO = os.getenv(
    "MENSAGEM_FORA_HORARIO",
    (
        f"Olá! No momento nossa loja está fechada. Nosso horário de atendimento é "
        f"de {DESCRICAO_HORARIO}. Pode deixar sua mensagem aqui que retornaremos assim que abrirmos!"
    ),
)


def normalizar_numero_br(telefone: str) -> str:
    """Padroniza números brasileiros para 55 + DDD + 9 + 8 dígitos."""
    digitos = "".join(filter(str.isdigit, telefone))
    if len(digitos) in (10, 11) and not digitos.startswith("55"):
        digitos = f"55{digitos}"
    if digitos.startswith("55") and len(digitos) == 12:
        return f"{digitos[:4]}9{digitos[4:]}"
    return digitos


# Lista branca opcional para testes (se preenchida no .env, só responde a estes números)
_raw_testes = os.getenv("NUMEROS_TESTE", "").strip()
NUMEROS_TESTE: set[str] = {
    normalizar_numero_br(n) for n in _raw_testes.split(",") if n.strip()
}

# --- Estruturas em memória (protegidas contra concorrência) ---
_lock_estado = threading.Lock()
_ids_processados: dict[str, float] = {}
_ids_enviados_pelo_bot: dict[str, float] = {}
_ultimos_textos_bot: dict[str, list[tuple[str, float]]] = {}
_historico_checado_sessoes: set[str] = set()
_ultimo_aviso_fechado: dict[str, float] = {}

# Buffers