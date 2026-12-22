import asyncio
import hmac
import json
import os
import threading
import time
from datetime import datetime, time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import PlainTextResponse
from langchain_core.messages import HumanMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel

from ferramentas import recarregar_db
from motor import (
    LLM_MODEL,
    limpar_historico,
    obter_prompt,
    prompt_personalizado_ativo,
    responder,
    restaurar_prompt_padrao,
    salvar_prompt,
)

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
ADMIN_SENHA = os.getenv("ADMIN_SENHA", "").strip()

# --- Transbordo para Equipe / Vendedor ---
DESTINO_EQUIPE = os.getenv("DESTINO_EQUIPE", "").strip()
PAUSAR_APOS_TRANSBORDO = (
    os.getenv("PAUSAR_APOS_TRANSBORDO", "true").strip().lower() == "true"
)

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

# Buffers de agrupamento (debounce)
_buffers_texto: dict[str, list[str]] = {}
_buffers_midia: dict[str, dict[str, int]] = {}
_buffers_jid: dict[str, str] = {}
_timers_debounce: dict[str, asyncio.Task] = {}

# Modelo dedicado apenas para transcrever áudios (sem ferramentas acopladas)
_modelo_transcricao = ChatGoogleGenerativeAI(
    model=LLM_MODEL,
    thinking_level="minimal",
)

app = FastAPI(
    title="API Agente Universal RAG",
    description="Backend do agente para WhatsApp com controle de atendimento humano, horário, transbordo, prompt editável, proteção admin e debounce.",
    version="2.4.0",
)


class MensagemEntrada(BaseModel):
    telefone: str
    mensagem: str


class PromptEntrada(BaseModel):
    prompt: str
    limpar_memorias: bool = True


def verificar_senha_admin(x_admin_key: str = Header(default="")):
    """Exige o cabeçalho X-Admin-Key nas rotas /admin quando ADMIN_SENHA estiver definida."""
    if not ADMIN_SENHA:
        return
    if not hmac.compare_digest(x_admin_key, ADMIN_SENHA):
        raise HTTPException(status_code=401, detail="Senha administrativa inválida.")


# =========================================================
# CONTROLE DE HORÁRIO DE FUNCIONAMENTO
# =========================================================
def _agora_local() -> datetime:
    try:
        return datetime.now(ZoneInfo(FUSO_HORARIO))
    except Exception as erro:
        print(
            f"[AVISO] Fuso horário '{FUSO_HORARIO}' indisponível ({erro}); "
            f"usando hora local do servidor."
        )
        return datetime.now()


def _esta_no_intervalo(intervalos: str, agora_hora: dt_time) -> bool:
    if not intervalos.strip():
        return False
    for bloco in intervalos.split(","):
        bloco = bloco.strip()
        if "-" not in bloco:
            continue
        try:
            inicio_str, fim_str = bloco.split("-", 1)
            h_ini, m_ini = map(int, inicio_str.strip().split(":"))
            h_fim, m_fim = map(int, fim_str.strip().split(":"))
            if dt_time(h_ini, m_ini) <= agora_hora < dt_time(h_fim, m_fim):
                return True
        except ValueError:
            continue
    return False


def loja_esta_aberta() -> bool:
    if not HORARIO_ATIVO:
        return True
    agora = _agora_local()
    dia_semana = agora.weekday()  # 0=Seg ... 4=Sex, 5=Sáb, 6=Dom
    hora_atual = agora.time()

    if dia_semana <= 4:
        return _esta_no_intervalo(HORARIO_SEMANA, hora_atual)
    if dia_semana == 5:
        return _esta_no_intervalo(HORARIO_SABADO, hora_atual)
    return _esta_no_intervalo(HORARIO_DOMINGO, hora_atual)


def _deve_enviar_aviso_fechado(sessao: str) -> bool:
    agora = time.time()
    cooldown_seg = COOLDOWN_AVISO_FECHADO_HORAS * 3600
    ultimo = _ultimo_aviso_fechado.get(sessao, 0.0)
    if (agora - ultimo) < cooldown_seg:
        return False
    _ultimo_aviso_fechado[sessao] = agora
    return True


def _prefixo_fora_horario(sessao: str) -> str:
    if loja_esta_aberta() or MODO_FORA_HORARIO != "atender_com_aviso":
        return ""
    if _deve_enviar_aviso_fechado(sessao):
        return (
            f"[Aviso do sistema: a loja está FECHADA agora (horário de atendimento: "
            f"{DESCRICAO_HORARIO}). Avise o cliente de forma breve e natural que estamos "
            f"fora do expediente e que a equipe humana retornará no próximo horário comercial, "
            f"mas continue ajudando agora mesmo com dúvidas ou coletando os dados para "
            f"adiantar o atendimento.]"
        )
    return (
        "[Aviso do sistema: a loja continua FECHADA, mas você já avisou este cliente "
        "recentemente. NÃO repita o aviso de loja fechada; apenas continue o atendimento "
        "normalmente sem prometer retorno humano imediato.]"
    )


# =========================================================
# PERSISTÊNCIA DO ESTADO DE PAUSAS EM DISCO (JSON)
# =========================================================
def _carregar_estado() -> dict:
    padrao = {"pausados_temporarios": {}, "pausados_permanentes": []}
    if not ARQUIVO_ESTADO.exists():
        return padrao
    try:
        dados = json.loads(ARQUIVO_ESTADO.read_text(encoding="utf-8"))
        return {
            "pausados_temporarios": dict(dados.get("pausados_temporarios", {})),
            "pausados_permanentes": list(dados.get("pausados_permanentes", [])),
        }
    except Exception as erro:
        print(f"[AVISO] Falha ao ler {ARQUIVO_ESTADO.name}: {erro}")
        return padrao


def _salvar_estado(estado: dict):
    tmp = ARQUIVO_ESTADO.with_suffix(".tmp")
    tmp.write_text(json.dumps(estado, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, ARQUIVO_ESTADO)


def pausar_temporariamente(sessao: str, horas: float | None = None):
    """Pausa o bot para o cliente com janela renovável (padrão: 48h)."""
    horas = PAUSA_HUMANA_HORAS if horas is None else horas
    expira_em = time.time() + (horas * 3600)
    with _lock_estado:
        estado = _carregar_estado()
        estado["pausados_temporarios"][sessao] = expira_em
        _salvar_estado(estado)


def pausar_permanentemente(sessao: str):
    """Adiciona o número na pausa fixa (clientes em obra, fornecedores, contatos pessoais)."""
    with _lock_estado:
        estado = _carregar_estado()
        if sessao not in estado["pausados_permanentes"]:
            estado["pausados_permanentes"].append(sessao)
        estado["pausados_temporarios"].pop(sessao, None)
        _salvar_estado(estado)


def reativar_bot(sessao: str):
    """Remove qualquer pausa (temporária ou permanente) e volta a permitir o bot."""
    with _lock_estado:
        estado = _carregar_estado()
        estado["pausados_temporarios"].pop(sessao, None)
        if sessao in estado["pausados_permanentes"]:
            estado["pausados_permanentes"].remove(sessao)
        _salvar_estado(estado)
    _historico_checado_sessoes.add(sessao)


def obter_motivo_pausa(sessao: str) -> str | None:
    """Retorna o motivo se o bot estiver pausado para este número, ou None se liberado."""
    agora = time.time()
    with _lock_estado:
        estado = _carregar_estado()
        if sessao in estado["pausados_permanentes"]:
            return "pausa_permanente"

        expira_em = estado["pausados_temporarios"].get(sessao)
        if expira_em:
            if agora < expira_em:
                restante_h = (expira_em - agora) / 3600
                return f"pausa_humana ({restante_h:.1f}h restantes)"
            # Expirou: limpa automaticamente do arquivo
            estado["pausados_temporarios"].pop(sessao, None)
            _salvar_estado(estado)
    return None


def listar_pausados() -> dict:
    """Lista apenas pausas ativas (limpando temporárias já vencidas)."""
    agora = time.time()
    with _lock_estado:
        estado = _carregar_estado()
        ativos_temp = {
            num: round((exp - agora) / 3600, 1)
            for num, exp in estado["pausados_temporarios"].items()
            if exp > agora
        }
        return {
            "pausados_permanentes": sorted(estado["pausados_permanentes"]),
            "pausados_temporarios_horas_restantes": ativos_temp,
            "modo_teste_ativo": bool(NUMEROS_TESTE),
            "numeros_teste": sorted(NUMEROS_TESTE),
            "loja_aberta": loja_esta_aberta(),
        }


# =========================================================
# AUXILIARES DE SEGURANÇA E DETECÇÃO DE HUMANO
# =========================================================
def _extrair_texto_llm(conteudo) -> str:
    if isinstance(conteudo, str):
        return conteudo
    if isinstance(conteudo, list):
        partes = []
        for bloco in conteudo:
            if isinstance(bloco, str):
                partes.append(bloco)
            elif isinstance(bloco, dict) and bloco.get("type") == "text":
                partes.append(bloco.get("text", ""))
        return "".join(partes)
    return ""


def _extrair_timestamp(data: dict) -> int | None:
    ts = data.get("messageTimestamp")
    if isinstance(ts, dict):
        ts = ts.get("low")
    try:
        return int(ts) if ts is not None else None
    except (ValueError, TypeError):
        return None


def _ja_processada(msg_id: str) -> bool:
    """Evita processar webhooks duplicados reenviados pela Evolution API."""
    if not msg_id:
        return False
    agora = time.time()
    # Limpa IDs com mais de 10 minutos para não crescer infinito
    expirados = [k for k, v in _ids_processados.items() if agora - v > 600]
    for k in expirados:
        _ids_processados.pop(k, None)

    if msg_id in _ids_processados:
        return True
    _ids_processados[msg_id] = agora
    return False


def _registrar_envio_bot_previo(sessao: str, texto: str):
    """Registra o texto antes do POST para evitar corrida caso o webhook chegue antes da resposta HTTP."""
    agora = time.time()
    lista = _ultimos_textos_bot.get(sessao, [])
    lista = [(t, ts) for t, ts in lista if agora - ts < 30]
    lista.append((texto.strip(), agora))
    _ultimos_textos_bot[sessao] = lista


def _foi_mensagem_do_bot(sessao: str, msg_id: str, texto: str) -> bool:
    agora = time.time()
    # Limpa caches antigos
    for k in [k for k, v in _ids_enviados_pelo_bot.items() if agora - v > 600]:
        _ids_enviados_pelo_bot.pop(k, None)

    if msg_id and msg_id in _ids_enviados_pelo_bot:
        return True

    texto_limpo = texto.strip()
    if texto_limpo and sessao in _ultimos_textos_bot:
        for t, ts in _ultimos_textos_bot[sessao]:
            if agora - ts < 30 and t == texto_limpo:
                if msg_id:
                    _ids_enviados_pelo_bot[msg_id] = agora
                return True
    return False


def _cancelar_debounce(sessao: str):
    """Cancela resposta pendente caso um humano assuma a conversa durante a janela de espera."""
    tarefa = _timers_debounce.pop(sessao, None)
    if tarefa and not tarefa.done():
        tarefa.cancel()
    _buffers_texto.pop(sessao, None)
    _buffers_midia.pop(sessao, None)
    _buffers_jid.pop(sessao, None)


def cliente_teve_atendimento_humano_recente(remote_jid: str, sessao: str) -> bool:
    """
    Na primeira mensagem de um número desde que o servidor ligou, consulta a Evolution API
    para detectar se já existia conversa humana recente (últimas PAUSA_HUMANA_HORAS).
    """
    if sessao in _historico_checado_sessoes:
        return False
    _historico_checado_sessoes.add(sessao)

    url = f"{EVOLUTION_URL}/chat/findMessages/{EVOLUTION_INSTANCE}"
    headers = {"apikey": EVOLUTION_API_KEY, "Content-Type": "application/json"}
    payload = {"where": {"key": {"remoteJid": remote_jid}}, "limit": 10}

    try:
        resp = httpx.post(url, headers=headers, json=payload, timeout=10)
        if resp.status_code >= 400:
            return False
        dados = resp.json()

        # Suporta formatos diferentes retornados entre builds da Evolution v2
        if isinstance(dados, list):
            registros = dados
        else:
            msgs = dados.get("messages", dados)
            registros = msgs.get("records", []) if isinstance(msgs, dict) else []

        limite_segundos = PAUSA_HUMANA_HORAS * 3600
        agora = time.time()

        for item in registros:
            key = item.get("key", {})
            if not key.get("fromMe"):
                continue
            msg_id = key.get("id", "")
            if msg_id in _ids_enviados_pelo_bot:
                continue
            ts = _extrair_timestamp(item)
            if ts and (agora - ts) <= limite_segundos:
                pausar_temporariamente(sessao)
                print(
                    f"[HISTÓRICO DETECTADO] Atendimento humano recente para {sessao}. "
                    f"Bot pausado automaticamente por {PAUSA_HUMANA_HORAS:.0f}h."
                )
                return True
    except Exception as erro:
        print(f"[AVISO] Não foi possível consultar histórico prévio de {sessao}: {erro}")

    return False


# =========================================================
# META CLOUD API (mantida sem alterações)
# =========================================================
def enviar_mensagem_whatsapp(telefone_destino: str, texto: str):
    """Envia a resposta de volta ao cliente pela WhatsApp Cloud API (Meta)."""
    telefone_destino = normalizar_numero_br(telefone_destino)

    if not WHATSAPP_TOKEN or not WHATSAPP_PHONE_NUMBER_ID:
        print(f"[SIMULAÇÃO WHATSAPP -> {telefone_destino}]: {texto}")
        return

    url = f"https://graph.facebook.com/{WHATSAPP_API_VERSION}/{WHATSAPP_PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "messaging_product": "whatsapp",
        "to": telefone_destino,
        "type": "text",
        "text": {"body": texto},
    }
    try:
        resp = httpx.post(url, headers=headers, json=payload, timeout=15)
        resp.raise_for_status()
        print(f"[WHATSAPP ENVIADO -> {telefone_destino}] OK")
    except httpx.HTTPStatusError as erro:
        print(
            f"[ERRO META -> {telefone_destino}]: "
            f"{erro.response.status_code} - {erro.response.text}"
        )
    except Exception as erro:
        print(f"[ERRO INTERNO -> {telefone_destino}]: {erro}")


def processar_e_responder_whatsapp(telefone: str, texto_cliente: str):
    """Roda em segundo plano: consulta o agente e devolve pela Meta."""
    try:
        sessao = normalizar_numero_br(telefone)
        resultado = responder(session_id=sessao, pergunta=texto_cliente)
        enviar_mensagem_whatsapp(sessao, resultado["resposta"])
    except Exception as erro:
        print(f"[ERRO NO MOTOR RAG -> {telefone}]: {erro}")


# =========================================================
# EVOLUTION API — ENVIO, TRANSBORDO, MÍDIA, TRANSCRIÇÃO E DEBOUNCE
# =========================================================
def desembrulhar_mensagem(msg: dict) -> dict:
    """Remove envelopes de mensagens temporárias ou visualização única."""
    if not isinstance(msg, dict):
        return {}
    for envelope in ("ephemeralMessage", "viewOnceMessage", "viewOnceMessageV2"):
        if envelope in msg and isinstance(msg[envelope], dict):
            msg = msg[envelope].get("message", {}) or {}
    return msg


def extrair_texto_evolution(msg: dict) -> str:
    """Extrai texto de mensagens comuns ou respostas."""
    return (
        msg.get("conversation")
        or msg.get("extendedTextMessage", {}).get("text")
        or ""
    ).strip()


def enviar_mensagem_evolution(destino: str, sessao: str, texto: str):
    """Envia mensagem pela Evolution API e marca como envio do próprio bot."""
    url = f"{EVOLUTION_URL}/message/sendText/{EVOLUTION_INSTANCE}"
    headers = {
        "apikey": EVOLUTION_API_KEY,
        "Content-Type": "application/json",
    }
    payload = {
        "number": destino,
        "text": texto,
    }
    _registrar_envio_bot_previo(sessao, texto)
    try:
        resp = httpx.post(url, headers=headers, json=payload, timeout=30)
        resp.raise_for_status()
        retorno = resp.json()
        msg_id = retorno.get("key", {}).get("id")
        if msg_id:
            _ids_enviados_pelo_bot[msg_id] = time.time()
        print(f"[EVOLUTION ENVIADO -> {sessao}] OK")
    except httpx.HTTPStatusError as erro:
        print(
            f"[ERRO EVOLUTION -> {sessao}]: "
            f"{erro.response.status_code} - {erro.response.text}"
        )
    except Exception as erro:
        print(f"[ERRO INTERNO EVOLUTION -> {sessao}]: {erro}")


def notificar_equipe_evolution(sessao_cliente: str, transbordo: dict):
    """Envia resumo estruturado do lead para o vendedor ou grupo da equipe no WhatsApp."""
    destino = DESTINO_EQUIPE or NUMERO_ADMIN_ENV
    if not destino:
        print("[AVISO TRANSBORDO] Configure DESTINO_EQUIPE ou NUMERO_ADMIN no .env.")
        return

    destino_envio = destino if "@" in destino else normalizar_numero_br(destino)
    sessao_destino = destino_envio.split("@")[0].split(":")[0]
    horario = _agora_local().strftime("%d/%m %H:%M")
    aviso_expediente = (
        "" if loja_esta_aberta() else "\n🌙 _Recebido fora do horário comercial_"
    )
    link_wa = (
        f"https://wa.me/{sessao_cliente}"
        if sessao_cliente.isdigit()
        else sessao_cliente
    )

    mensagem = (
        f"🔔 *NOVO ATENDIMENTO PARA EQUIPE* ({horario}){aviso_expediente}\n\n"
        f"• *Cliente:* {transbordo.get('nome_cliente', 'Não informado')}\n"
        f"• *WhatsApp:* {link_wa}\n"
        f"• *Motivo:* {transbordo.get('motivo', 'Atendimento humano')}\n\n"
        f"*Resumo:*\n{transbordo.get('resumo', '')}"
    )
    print(f"[TRANSBORDO -> {sessao_destino}] Notificando equipe sobre {sessao_cliente}...")
    enviar_mensagem_evolution(destino_envio, sessao_destino, mensagem)


def enviar_presenca_evolution(
    destino: str, presenca: str = "composing", delay_ms: int = DIGITANDO_MAX_MS
):
    """Ativa ou encerra o status 'digitando...' no WhatsApp pela Evolution API."""
    url = f"{EVOLUTION_URL}/chat/sendPresence/{EVOLUTION_INSTANCE}"
    headers = {
        "apikey": EVOLUTION_API_KEY,
        "Content-Type": "application/json",
    }
    payload = {
        "number": destino,
        "presence": presenca,
        "delay": delay_ms,
    }
    try:
        resp = httpx.post(
            url,
            headers=headers,
            json=payload,
            timeout=max(10, (delay_ms / 1000) + 5),
        )
        if resp.status_code >= 400:
            print(
                f"[AVISO PRESENÇA -> {destino}]: "
                f"{resp.status_code} - {resp.text[:160]}"
            )
    except Exception as erro:
        print(f"[AVISO PRESENÇA -> {destino}]: {erro}")


def baixar_audio_base64_evolution(
    key: dict, mimetype_padrao: str = "audio/ogg"
) -> tuple[str, str]:
    """Solicita à Evolution API o áudio em base64 para envio ao Gemini."""
    url = f"{EVOLUTION_URL}/chat/getBase64FromMediaMessage/{EVOLUTION_INSTANCE}"
    headers = {
        "apikey": EVOLUTION_API_KEY,
        "Content-Type": "application/json",
    }
    payload = {"message": {"key": key}, "convertToMp4": False}
    resp = httpx.post(url, headers=headers, json=payload, timeout=30)
    resp.raise_for_status()
    dados = resp.json()

    audio_b64 = dados.get("base64", "")
    if "," in audio_b64:
        audio_b64 = audio_b64.split(",", 1)[1]

    mime_bruto = dados.get("mimetype") or mimetype_padrao or "audio/ogg"
    mime_limpo = mime_bruto.split(";")[0].strip()
    return audio_b64, mime_limpo


def transcrever_audio_gemini(audio_base64: str, mime_type: str) -> str:
    """Usa o Gemini para transcrever o áudio do cliente em português."""
    mensagem = HumanMessage(
        content=[
            {
                "type": "text",
                "text": (
                    "Transcreva fielmente o que a pessoa falou neste áudio em português do Brasil. "
                    "Retorne apenas o texto falado, sem comentários extras. "
                    "Se não houver fala audível, retorne vazio."
                ),
            },
            {
                "type": "media",
                "mime_type": mime_type,
                "data": audio_base64,
            },
        ]
    )
    resposta = _modelo_transcricao.invoke([mensagem])
    return _extrair_texto_llm(resposta.content).strip()


def _agendar_debounce(sessao: str, destino_jid: str):
    """Reinicia o cronômetro de espera para juntar mensagens picadas do mesmo cliente."""
    _buffers_jid[sessao] = destino_jid
    tarefa_anterior = _timers_debounce.get(sessao)
    if tarefa_anterior and not tarefa_anterior.done():
        tarefa_anterior.cancel()
    _timers_debounce[sessao] = asyncio.create_task(_executar_apos_debounce(sessao))


async def _executar_apos_debounce(sessao: str):
    """Aguarda a janela de silêncio, junta tudo o que chegou e responde uma única vez."""
    try:
        await asyncio.sleep(DEBOUNCE_SEGUNDOS)
    except asyncio.CancelledError:
        return

    # Verifica novamente se um humano assumiu durante a espera
    if obter_motivo_pausa(sessao):
        _cancelar_debounce(sessao)
        return

    textos = _buffers_texto.pop(sessao, [])
    midias = _buffers_midia.pop(sessao, {})
    destino_jid = _buffers_jid.pop(sessao, "")
    _timers_debounce.pop(sessao, None)

    if not destino_jid or (not textos and not midias):
        return

    # Modo aviso_fixo (caso configurado no .env): não aciona o Gemini fora do expediente
    if not loja_esta_aberta() and MODO_FORA_HORARIO == "aviso_fixo":
        if _deve_enviar_aviso_fechado(sessao):
            print(f"[FORA DO HORÁRIO -> {sessao}] Enviando aviso fixo de loja fechada.")
            await asyncio.to_thread(
                enviar_mensagem_evolution, destino_jid, sessao, MENSAGEM_FORA_HORARIO
            )
        else:
            print(f"[FORA DO HORÁRIO - COOLDOWN -> {sessao}] Aviso já enviado recentemente.")
        return

    # Monta uma única entrada consolidada para o motor RAG
    partes = []
    prefixo_horario = _prefixo_fora_horario(sessao)
    if prefixo_horario:
        partes.append(prefixo_horario)

    if midias:
        desc_midias = []
        if midias.get("foto", 0):
            qtd = midias["foto"]
            desc_midias.append("1 foto" if qtd == 1 else f"{qtd} fotos")
        if midias.get("video", 0):
            qtd = midias["video"]
            desc_midias.append("1 vídeo" if qtd == 1 else f"{qtd} vídeos")
        resumo_midia = " e ".join(desc_midias)
        partes.append(
            f"[Aviso do sistema: o cliente enviou {resumo_midia} pelo WhatsApp, que já "
            f"ficaram salvos no atendimento para a equipe analisar. Você não visualiza "
            f"imagens/vídeos; confirme o recebimento de forma breve e dê sequência.]"
        )

    if textos:
        partes.append("\n".join(textos))

    entrada_unificada = "\n".join(partes)
    print(f"[DEBOUNCE DISPARADO -> {sessao}]: {entrada_unificada}")

    inicio_geracao = time.monotonic()

    # Dispara o "digitando..." em paralelo enquanto o motor RAG gera a resposta
    asyncio.create_task(
        asyncio.to_thread(
            enviar_presenca_evolution, destino_jid, "composing", DIGITANDO_MAX_MS
        )
    )

    try:
        resultado = await asyncio.to_thread(responder, sessao, entrada_unificada)

        # Garante tempo mínimo de "digitando..." mesmo em respostas muito rápidas (ex.: "Oi")
        tempo_gasto = time.monotonic() - inicio_geracao
        if tempo_gasto < DIGITANDO_MIN_SEGUNDOS:
            await asyncio.sleep(DIGITANDO_MIN_SEGUNDOS - tempo_gasto)

        # Última checagem antes de enviar: garante que nenhum humano entrou enquanto a IA pensava
        if obter_motivo_pausa(sessao):
            asyncio.create_task(
                asyncio.to_thread(enviar_presenca_evolution, destino_jid, "paused", 100)
            )
            print(f"[ENVIO ABORTADO] Humano assumiu {sessao} durante geração da resposta.")
            return

        await asyncio.to_thread(
            enviar_mensagem_evolution, destino_jid, sessao, resultado["resposta"]
        )

        transbordo = resultado.get("transbordo")
        if transbordo:
            await asyncio.to_thread(notificar_equipe_evolution, sessao, transbordo)
            if PAUSAR_APOS_TRANSBORDO:
                pausar_temporariamente(sessao)
                print(
                    f"[TRANSBORDO CONCLUÍDO -> {sessao}] Equipe notificada e bot "
                    f"pausado por {PAUSA_HUMANA_HORAS:.0f}h."
                )
    except Exception as erro:
        asyncio.create_task(
            asyncio.to_thread(enviar_presenca_evolution, destino_jid, "paused", 100)
        )
        print(f"[ERRO NO MOTOR RAG (EVOLUTION) -> {sessao}]: {erro}")


async def _transcrever_e_enfileirar_audio(
    destino_jid: str, sessao: str, key: dict, audio_info: dict
):
    """Transcreve o áudio em thread separada e joga o texto no mesmo agrupamento (debounce)."""
    try:
        mime_padrao = audio_info.get("mimetype", "audio/ogg")
        audio_b64, mime_limpo = await asyncio.to_thread(
            baixar_audio_base64_evolution, key, mime_padrao
        )
        if not audio_b64:
            await asyncio.to_thread(
                enviar_mensagem_evolution,
                destino_jid,
                sessao,
                "Não consegui baixar seu áudio agora. Pode digitar ou enviar novamente, por favor?",
            )
            return

        transcricao = await asyncio.to_thread(
            transcrever_audio_gemini, audio_b64, mime_limpo
        )
        if not transcricao:
            await asyncio.to_thread(
                enviar_mensagem_evolution,
                destino_jid,
                sessao,
                "Não consegui entender o áudio com clareza. Pode enviar novamente ou escrever sua mensagem?",
            )
            return

        print(f"[EVOLUTION ÁUDIO TRANSCRITO <- {sessao}]: {transcricao}")
        if obter_motivo_pausa(sessao):
            return

        _buffers_texto.setdefault(sessao, []).append(transcricao)
        _agendar_debounce(sessao, destino_jid)
    except Exception as erro:
        print(f"[ERRO AO PROCESSAR ÁUDIO -> {sessao}]: {erro}")
        await asyncio.to_thread(
            enviar_mensagem_evolution,
            destino_jid,
            sessao,
            "Tive um probleminha para ouvir seu áudio agora. Pode digitar sua mensagem, por favor?",
        )


# =========================================================
# COMANDOS DE CONTROLE PELO CHAT "VOCÊ MESMO" NO WHATSAPP
# =========================================================
def _processar_comando_admin(destino_jid: str, sessao_admin: str, texto: str):
    partes = texto.strip().split()
    cmd = partes[0].lower()
    alvo = normalizar_numero_br(partes[1]) if len(partes) > 1 else ""

    if cmd == "#status":
        dados = listar_pausados()
        temp = dados["pausados_temporarios_horas_restantes"]
        perm = dados["pausados_permanentes"]
        status_loja = (
            "ABERTA" if dados["loja_aberta"] else f"FECHADA ({MODO_FORA_HORARIO})"
        )
        status_transbordo = "CONFIGURADO" if (DESTINO_EQUIPE or NUMERO_ADMIN_ENV) else "NÃO CONFIGURADO"
        linhas = [
            "*Status do Agente*",
            f"• Loja agora: {status_loja}",
            f"• Transbordo equipe: {status_transbordo}",
            f"• Modo teste: {'ATIVO (' + ', '.join(dados['numeros_teste']) + ')' if dados['modo_teste_ativo'] else 'DESATIVADO (produção)'}",
            f"• Pausas 48h ativas ({len(temp)}): "
            + (", ".join(f"{n} ({h}h)" for n, h in temp.items()) or "nenhuma"),
            f"• Pausas permanentes ({len(perm)}): " + (", ".join(perm) or "nenhuma"),
            "",
            "Comandos: `#pausar NUM`, `#fixar NUM`, `#bot NUM`, `#status`",
        ]
        enviar_mensagem_evolution(destino_jid, sessao_admin, "\n".join(linhas))
        return

    if not alvo:
        enviar_mensagem_evolution(
            destino_jid,
            sessao_admin,
            "Informe o número com DDD. Ex.: `#fixar 31999990000` ou `#bot 31999990000`.",
        )
        return

    if cmd == "#pausar":
        pausar_temporariamente(alvo)
        _cancelar_debounce(alvo)
        enviar_mensagem_evolution(
            destino_jid,
            sessao_admin,
            f"Bot pausado por {PAUSA_HUMANA_HORAS:.0f}h para *{alvo}*.",
        )
    elif cmd == "#fixar":
        pausar_permanentemente(alvo)
        _cancelar_debounce(alvo)
        enviar_mensagem_evolution(
            destino_jid,
            sessao_admin,
            f"Bot pausado *permanentemente* para *{alvo}*.",
        )
    elif cmd == "#bot":
        reativar_bot(alvo)
        enviar_mensagem_evolution(
            destino_jid,
            sessao_admin,
            f"Bot *reativado* para *{alvo}*.",
        )
    else:
        enviar_mensagem_evolution(
            destino_jid,
            sessao_admin,
            "Comando não reconhecido. Use: `#pausar NUM`, `#fixar NUM`, `#bot NUM` ou `#status`.",
        )


# =========================================================
# ROTAS GERAIS E DE ADMINISTRAÇÃO
# =========================================================
@app.get("/health")
def status():
    return {
        "status": "online",
        "modo_teste": bool(NUMEROS_TESTE),
        "horario_ativo": HORARIO_ATIVO,
        "loja_aberta": loja_esta_aberta(),
        "modo_fora_horario": MODO_FORA_HORARIO,
        "transbordo_configurado": bool(DESTINO_EQUIPE or NUMERO_ADMIN_ENV),
        "prompt_personalizado": prompt_personalizado_ativo(),
        "admin_protegido": bool(ADMIN_SENHA),
    }


@app.post("/chat")
def simular_chat(dados: MensagemEntrada, notificar_equipe: bool = False):
    """
    Rota direta para testar o agente simulando diferentes números de WhatsApp.
    Use ?notificar_equipe=true se quiser disparar a notificação real de transbordo na Evolution API.
    """
    sessao = normalizar_numero_br(dados.telefone)
    aberta = loja_esta_aberta()

    if not aberta and MODO_FORA_HORARIO == "aviso_fixo":
        resp_texto = (
            MENSAGEM_FORA_HORARIO
            if _deve_enviar_aviso_fechado(sessao)
            else "[COOLDOWN] Aviso de loja fechada já enviado recentemente."
        )
        return {
            "telefone": dados.telefone,
            "loja_aberta": aberta,
            "resposta": resp_texto,
            "transbordo": None,
            "bastidores": [],
        }

    prefixo = _prefixo_fora_horario(sessao)
    entrada = f"{prefixo}\n{dados.mensagem}" if prefixo else dados.mensagem
    resultado = responder(session_id=sessao, pergunta=entrada)
    transbordo = resultado.get("transbordo")

    if transbordo and notificar_equipe:
        notificar_equipe_evolution(sessao, transbordo)

    return {
        "telefone": dados.telefone,
        "loja_aberta": aberta,
        "resposta": resultado["resposta"],
        "transbordo": transbordo,
        "bastidores": resultado["passos"],
    }


@app.delete("/chat/{telefone}")
def resetar_conversa(telefone: str):
    """Apaga o histórico de um número específico."""
    sessao = normalizar_numero_br(telefone)
    limpar_historico(sessao)
    _ultimo_aviso_fechado.pop(sessao, None)
    return {"status": f"Histórico de {telefone} limpo."}


@app.get("/admin/pausados", dependencies=[Depends(verificar_senha_admin)])
def ver_pausados():
    """Mostra todos os números pausados (48h e permanentes) e status do modo teste."""
    return listar_pausados()


@app.post("/admin/pausar/{telefone}", dependencies=[Depends(verificar_senha_admin)])
def admin_pausar(telefone: str, permanente: bool = False):
    """Pausa o bot para um número (use ?permanente=true para clientes em obra/fornecedores)."""
    sessao = normalizar_numero_br(telefone)
    if permanente:
        pausar_permanentemente(sessao)
        tipo = "permanente"
    else:
        pausar_temporariamente(sessao)
        tipo = f"{PAUSA_HUMANA_HORAS:.0f}h"
    _cancelar_debounce(sessao)
    return {"status": f"Bot pausado ({tipo}) para {sessao}."}


@app.post("/admin/reativar/{telefone}", dependencies=[Depends(verificar_senha_admin)])
def admin_reativar(telefone: str):
    """Reativa o bot imediatamente para um número."""
    sessao = normalizar_numero_br(telefone)
    reativar_bot(sessao)
    return {"status": f"Bot reativado para {sessao}."}


@app.post("/admin/recarregar", dependencies=[Depends(verificar_senha_admin)])
def admin_recarregar():
    """Recarrega o banco vetorial ChromaDB e limpa históricos em RAM após atualizar PDF."""
    recarregar_db()
    limpar_historico()
    _ultimo_aviso_fechado.clear()
    return {"status": "Base vetorial e históricos recarregados."}


@app.get("/admin/prompt", dependencies=[Depends(verificar_senha_admin)])
def admin_obter_prompt():
    """Retorna o prompt ativo (personalizado ou padrão)."""
    return {
        "prompt": obter_prompt(),
        "personalizado": prompt_personalizado_ativo(),
    }


@app.post("/admin/prompt", dependencies=[Depends(verificar_senha_admin)])
def admin_salvar_prompt(dados: PromptEntrada):
    """Salva o prompt personalizado em dados/prompt.txt e opcionalmente limpa memórias."""
    try:
        salvo = salvar_prompt(dados.prompt)
    except ValueError as erro:
        raise HTTPException(status_code=400, detail=str(erro))

    if dados.limpar_memorias:
        limpar_historico()
    return {
        "status": "Prompt atualizado com sucesso.",
        "tamanho": len(salvo),
        "memorias_limpas": dados.limpar_memorias,
    }


@app.post("/admin/prompt/restaurar", dependencies=[Depends(verificar_senha_admin)])
def admin_restaurar_prompt():
    """Restaura o SYSTEM_PROMPT_PADRAO e limpa históricos em RAM."""
    padrao = restaurar_prompt_padrao()
    limpar_historico()
    return {
        "status": "Prompt restaurado para o padrão.",
        "prompt": padrao,
    }


# =========================================================
# WEBHOOK META
# =========================================================
@app.get("/webhook/whatsapp")
def verificar_webhook(
    hub_mode: str = Query(default="", alias="hub.mode"),
    hub_verify_token: str = Query(default="", alias="hub.verify_token"),
    hub_challenge: str = Query(default="", alias="hub.challenge"),
):
    if hub_mode == "subscribe" and hub_verify_token == WEBHOOK_VERIFY_TOKEN:
        return PlainTextResponse(content=hub_challenge)
    raise HTTPException(status_code=403, detail="Token de verificação inválido.")


@app.post("/webhook/whatsapp")
async def receber_webhook(payload: dict, background_tasks: BackgroundTasks):
    try:
        entrada = payload.get("entry", [{}])[0]
        mudanca = entrada.get("changes", [{}])[0].get("value", {})
        print(f"[WEBHOOK POST RECEBIDO] chaves={list(mudanca.keys())}")

        for status_msg in mudanca.get("statuses", []):
            if status_msg.get("status") == "failed":
                print(f"[FALHA DE ENTREGA META]: {status_msg.get('errors')}")

        mensagens = mudanca.get("messages", [])
        for msg in mensagens:
            if msg.get("type") == "text":
                telefone = msg["from"]
                texto = msg["text"]["body"]
                print(f"[MENSAGEM RECEBIDA <- {telefone}]: {texto}")
                background_tasks.add_task(
                    processar_e_responder_whatsapp, telefone, texto
                )
    except Exception as erro:
        print(f"[ERRO NO PAYLOAD DO WEBHOOK]: {erro}")

    return {"status": "recebido"}


# =========================================================
# WEBHOOK EVOLUTION API (COM HUMAN TAKEOVER + DEBOUNCE)
# =========================================================
@app.post("/webhook/evolution")
async def receber_webhook_evolution(payload: dict):
    try:
        evento = str(payload.get("event", "")).lower()
        if evento not in ("messages.upsert", "messages_upsert"):
            return {"status": "ignorado"}

        data = payload.get("data", {})
        if isinstance(data, list):
            data = data[0] if data else {}

        key = data.get("key", {})
        remote_jid = key.get("remoteJid", "")
        msg_id = key.get("id", "")

        # 1) Ignora grupos, status e duplicatas
        if (
            not remote_jid
            or remote_jid.endswith("@g.us")
            or remote_jid == "status@broadcast"
        ):
            return {"status": "ignorado"}

        if _ja_processada(msg_id):
            return {"status": "duplicada"}

        # 2) Ignora mensagens antigas (sincronização/reconexão do WhatsApp)
        ts = _extrair_timestamp(data)
        if ts and (time.time() - ts) > MAX_IDADE_MENSAGEM_SEGUNDOS:
            print(f"[IGNORADA - ANTIGA] {remote_jid} ({int(time.time() - ts)}s atrás)")
            return {"status": "antiga"}

        # Resolve contas @lid usando remoteJidAlt quando disponível
        jid_real = (
            key.get("remoteJidAlt")
            if remote_jid.endswith("@lid") and key.get("remoteJidAlt")
            else remote_jid
        )
        numero_bruto = jid_real.split("@")[0].split(":")[0]
        sessao = (
            normalizar_numero_br(numero_bruto)
            if numero_bruto.isdigit()
            else numero_bruto
        )

        # Identifica o número da própria instância (para chat "Você mesmo")
        sender_raw = str(payload.get("sender", ""))
        sender_num = sender_raw.split("@")[0].split(":")[0]
        sessao_propria = (
            normalizar_numero_br(sender_num)
            if sender_num.isdigit()
            else (normalizar_numero_br(NUMERO_ADMIN_ENV) if NUMERO_ADMIN_ENV else "")
        )

        msg = desembrulhar_mensagem(data.get("message", {}))
        texto = extrair_texto_evolution(msg)

        # 3) MENSAGENS ENVIADAS PELO PRÓPRIO NÚMERO (fromMe = True)
        if key.get("fromMe"):
            # Se foi o próprio bot quem mandou, não pausa
            if _foi_mensagem_do_bot(sessao, msg_id, texto):
                return {"status": "echo_bot"}

            # Comandos administrativos enviados no chat "Você mesmo"
            if sessao_propria and sessao == sessao_propria and texto.startswith("#"):
                await asyncio.to_thread(_processar_comando_admin, jid_real, sessao, texto)
                return {"status": "comando_admin"}

            # Qualquer outra mensagem enviada por você a um cliente -> Human Takeover (48h)
            if sessao != sessao_propria:
                pausar_temporariamente(sessao)
                _cancelar_debounce(sessao)
                print(
                    f"[HUMANO ASSUMIU -> {sessao}] Bot pausado/renovado por "
                    f"{PAUSA_HUMANA_HORAS:.0f}h."
                )
                return {"status": "humano_assumiu"}

            return {"status": "ignorado_self"}

        # 4) MENSAGENS RECEBIDAS DE CLIENTES (fromMe = False)
        # Trava de Modo Teste (se NUMEROS_TESTE estiver preenchido no .env)
        if NUMEROS_TESTE and sessao not in NUMEROS_TESTE:
            print(f"[MODO TESTE] Ignorando cliente real: {sessao}")
            return {"status": "bloqueado_modo_teste"}

        # Verifica se já está pausado no arquivo local
        motivo_pausa = obter_motivo_pausa(sessao)
        if motivo_pausa:
            print(f"[BOT PAUSADO <- {sessao}] Motivo: {motivo_pausa}")
            return {"status": "pausado"}

        # Primeira vez que este número fala desde que o servidor subiu:
        # confere na Evolution API se já havia conversa humana recente nas últimas 48h
        ja_atendido = await asyncio.to_thread(
            cliente_teve_atendimento_humano_recente, remote_jid, sessao
        )
        if ja_atendido:
            return {"status": "ja_em_atendimento_humano"}

        # 5) Encaminha texto, áudio ou foto/vídeo para o agrupamento (debounce)
        if texto:
            print(f"[RECEBIDO TEXTO <- {sessao}]: {texto}")
            _buffers_texto.setdefault(sessao, []).append(texto)
            _agendar_debounce(sessao, jid_real)
            return {"status": "enfileirado_texto"}

        if "audioMessage" in msg:
            if not loja_esta_aberta() and MODO_FORA_HORARIO == "aviso_fixo":
                _buffers_texto.setdefault(sessao, []).append("[áudio fora do horário]")
                _agendar_debounce(sessao, jid_real)
                return {"status": "enfileirado_fora_horario"}

            print(f"[RECEBIDO ÁUDIO <- {sessao}] transcrevendo...")
            asyncio.create_task(
                _transcrever_e_enfileirar_audio(jid_real, sessao, key, msg["audioMessage"])
            )
            return {"status": "transcrevendo_audio"}

        if "imageMessage" in msg or "videoMessage" in msg:
            eh_imagem = "imageMessage" in msg
            chave_midia = "foto" if eh_imagem else "video"
            conteudo = msg["imageMessage"] if eh_imagem else msg["videoMessage"]
            legenda = (conteudo.get("caption") or "").strip()

            contagem = _buffers_midia.setdefault(sessao, {})
            contagem[chave_midia] = contagem.get(chave_midia, 0) + 1
            if legenda:
                _buffers_texto.setdefault(sessao, []).append(legenda)

            print(f"[RECEBIDO MÍDIA <- {sessao}]: {chave_midia} | legenda='{legenda}'")
            _agendar_debounce(sessao, jid_real)
            return {"status": "enfileirado_midia"}

        return {"status": "sem_conteudo_suportado"}
    except Exception as erro:
        print(f"[ERRO NO WEBHOOK EVOLUTION]: {erro}")
        return {"status": "erro"}