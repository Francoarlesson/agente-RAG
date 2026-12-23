import hashlib
import os
import re
import time
from datetime import datetime, time as dt_time, timezone
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv
from langchain_core.messages import HumanMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from sqlalchemy.orm import Session

import evolution_client
from database import SessionLocal, redis_client
from models import Atendimento, ConsumoToken, Empresa
from motor import LLM_MODEL, responder

load_dotenv()

WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "").strip()
WHATSAPP_PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
WHATSAPP_API_VERSION = os.getenv("WHATSAPP_API_VERSION", "v25.0").strip()
META_EMPRESA_ID = int(os.getenv("META_EMPRESA_ID", "1"))
MAX_IDADE_MENSAGEM_SEGUNDOS = int(os.getenv("MAX_IDADE_MENSAGEM_SEGUNDOS", "180"))

_modelo_transcricao = ChatGoogleGenerativeAI(
    model=LLM_MODEL,
    thinking_level="minimal",
)


def normalizar_numero_br(telefone: str) -> str:
    digitos = re.sub(r"\D", "", str(telefone or ""))
    if not digitos:
        return ""
    if len(digitos) in (10, 11):
        digitos = "55" + digitos
    if digitos.startswith("55") and len(digitos) == 12 and digitos[4] in "6789":
        digitos = digitos[:4] + "9" + digitos[4:]
    return digitos


def parse_numeros_teste(numeros_teste: str | None) -> set[str]:
    if not numeros_teste:
        return set()
    itens = [normalizar_numero_br(n) for n in re.split(r"[,;\n\s]+", numeros_teste) if n.strip()]
    return {n for n in itens if n}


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


def extrair_timestamp(data: dict) -> int | None:
    ts = data.get("messageTimestamp")
    if isinstance(ts, dict):
        ts = ts.get("low")
    try:
        valor = int(ts)
        return valor // 1000 if valor > 10**12 else valor
    except (TypeError, ValueError):
        return None


def desembrulhar_mensagem(msg: dict) -> dict:
    atual = msg or {}
    for _ in range(5):
        if not isinstance(atual, dict):
            return {}
        for chave in (
            "ephemeralMessage",
            "viewOnceMessage",
            "viewOnceMessageV2",
            "documentWithCaptionMessage",
        ):
            if chave in atual and isinstance(atual[chave], dict):
                atual = atual[chave].get("message", {})
                break
        else:
            break
    return atual if isinstance(atual, dict) else {}


def extrair_texto_evolution(msg: dict) -> str:
    if not isinstance(msg, dict):
        return ""
    if msg.get("conversation"):
        return str(msg["conversation"]).strip()
    ext = msg.get("extendedTextMessage")
    if isinstance(ext, dict) and ext.get("text"):
        return str(ext["text"]).strip()
    return ""


# =========================================================
# CONTROLE DE HORÁRIO POR EMPRESA
# =========================================================
def _agora_local(fuso: str) -> datetime:
    try:
        tz = ZoneInfo(fuso or "America/Sao_Paulo")
    except Exception:
        tz = ZoneInfo("America/Sao_Paulo")
    return datetime.now(tz)


def _esta_no_intervalo(intervalos: str | None, agora_hora: dt_time) -> bool:
    if not intervalos or not intervalos.strip():
        return False
    for bloco in intervalos.split(","):
        bloco = bloco.strip()
        if "-" not in bloco:
            continue
        try:
            ini_str, fim_str = bloco.split("-", 1)
            h_ini, m_ini = map(int, ini_str.strip().split(":"))
            h_fim, m_fim = map(int, fim_str.strip().split(":"))
            if dt_time(h_ini, m_ini) <= agora_hora <= dt_time(h_fim, m_fim):
                return True
        except ValueError:
            continue
    return False


def loja_esta_aberta(empresa: Empresa) -> bool:
    if not empresa.horario_ativo:
        return True
    agora = _agora_local(empresa.fuso_horario)
    dia = agora.weekday()  # 0=seg .. 4=sex, 5=sab, 6=dom
    if dia <= 4:
        return _esta_no_intervalo(empresa.horario_semana, agora.time())
    if dia == 5:
        return _esta_no_intervalo(empresa.horario_sabado, agora.time())
    return _esta_no_intervalo(empresa.horario_domingo, agora.time())


def _deve_enviar_aviso_fechado(empresa: Empresa, sessao: str) -> bool:
    chave = f"cooldown_fechado:{empresa.id}:{sessao}"
    if redis_client.exists(chave):
        return False
    ttl = max(60, int((empresa.cooldown_aviso_fechado_horas or 6) * 3600))
    redis_client.setex(chave, ttl, "1")
    return True


def prefixo_fora_horario(empresa: Empresa, sessao: str) -> str:
    if loja_esta_aberta(empresa):
        return ""
    if not _deve_enviar_aviso_fechado(empresa, sessao):
        return ""
    desc = (empresa.descricao_horario or "horário comercial").strip()
    if empresa.modo_fora_horario == "aviso_fixo":
        return (
            f"Olá! No momento estamos fora do nosso horário de atendimento ({desc}). "
            "Assim que retornarmos, nossa equipe entra em contato com você!"
        )
    return (
        f"Olá! No momento estamos fora do horário de atendimento presencial ({desc}), "
        "mas já posso adiantar suas dúvidas por aqui.\n\n"
    )


# =========================================================
# PAUSAS, ANTI-ECO E DEDUPLICAÇÃO NO REDIS (POR EMPRESA)
# =========================================================
def pausar_temporariamente(empresa_id: int, sessao: str, horas: float = 48.0) -> None:
    ttl = max(60, int(horas * 3600))
    redis_client.setex(f"pausa_temp:{empresa_id}:{sessao}", ttl, "1")


def pausar_permanentemente(empresa_id: int, sessao: str) -> None:
    redis_client.set(f"pausa_perm:{empresa_id}:{sessao}", "1")
    redis_client.delete(f"pausa_temp:{empresa_id}:{sessao}")


def reativar_bot(empresa_id: int, sessao: str) -> None:
    redis_client.delete(
        f"pausa_perm:{empresa_id}:{sessao}",
        f"pausa_temp:{empresa_id}:{sessao}",
    )


def obter_motivo_pausa(empresa_id: int, sessao: str) -> str | None:
    if redis_client.exists(f"pausa_perm:{empresa_id}:{sessao}"):
        return "permanente"
    ttl = redis_client.ttl(f"pausa_temp:{empresa_id}:{sessao}")
    if ttl and ttl > 0:
        horas_rest = round(ttl / 3600, 1)
        return f"temporaria ({horas_rest}h restantes)"
    return None


def listar_pausados(empresa: Empresa) -> dict:
    temp: dict[str, float] = {}
    for chave in redis_client.scan_iter(match=f"pausa_temp:{empresa.id}:*"):
        sessao = chave.rsplit(":", 1)[-1]
        ttl = redis_client.ttl(chave)
        if ttl and ttl > 0:
            temp[sessao] = round(ttl / 3600, 1)

    perm: list[str] = []
    for chave in redis_client.scan_iter(match=f"pausa_perm:{empresa.id}:*"):
        perm.append(chave.rsplit(":", 1)[-1])

    numeros_teste = sorted(parse_numeros_teste(empresa.numeros_teste))
    return {
        "empresa_id": empresa.id,
        "loja_aberta": loja_esta_aberta(empresa),
        "modo_teste_ativo": bool(empresa.modo_teste and numeros_teste),
        "numeros_teste": numeros_teste,
        "pausados_temporarios_horas_restantes": dict(sorted(temp.items())),
        "pausados_permanentes": sorted(perm),
    }


def ja_processada(empresa_id: int, msg_id: str) -> bool:
    if not msg_id:
        return False
    chave = f"msg_proc:{empresa_id}:{msg_id}"
    # SET NX garante atomicidade: retorna True só na primeira vez
    inserido = redis_client.set(chave, "1", ex=600, nx=True)
    return not bool(inserido)


def _hash_texto(texto: str) -> str:
    return hashlib.sha256(texto.strip().encode("utf-8")).hexdigest()[:16]


def registrar_envio_bot(empresa_id: int, sessao: str, texto: str, msg_id: str = "") -> None:
    if texto:
        redis_client.setex(f"bot_envio_txt:{empresa_id}:{sessao}:{_hash_texto(texto)}", 90, "1")
    if msg_id:
        redis_client.setex(f"bot_envio_id:{empresa_id}:{msg_id}", 300, "1")


def foi_mensagem_do_bot(empresa_id: int, sessao: str, msg_id: str, texto: str) -> bool:
    if msg_id and redis_client.exists(f"bot_envio_id:{empresa_id}:{msg_id}"):
        return True
    if texto:
        chave_txt = f"bot_envio_txt:{empresa_id}:{sessao}:{_hash_texto(texto)}"
        if redis_client.exists(chave_txt):
            redis_client.delete(chave_txt)
            return True
    return False


def empresa_atingiu_limite_mensal(db: Session, empresa: Empresa) -> bool:
    if not empresa.limite_mensagens_mes or empresa.limite_mensagens_mes <= 0:
        return False
    agora = datetime.now(timezone.utc)
    inicio_mes = agora.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    usadas = (
        db.query(ConsumoToken)
        .filter(
            ConsumoToken.empresa_id == empresa.id,
            ConsumoToken.criado_em >= inicio_mes,
        )
        .count()
    )
    return usadas >= empresa.limite_mensagens_mes


# =========================================================
# EVOLUTION API (MULTI-INSTÂNCIA POR EMPRESA)
# =========================================================
def enviar_mensagem_evolution(empresa: Empresa, destino: str, sessao: str, texto: str) -> dict:
    # Registra antes do POST para evitar race condition com o webhook de eco
    registrar_envio_bot(empresa.id, sessao, texto)
    resp = evolution_client.enviar_texto(empresa.evolution_instance, destino, texto)
    msg_id = (resp.get("key") or {}).get("id", "") if isinstance(resp, dict) else ""
    if msg_id:
        registrar_envio_bot(empresa.id, sessao, "", msg_id=msg_id)
    return resp


def enviar_presenca_evolution(empresa: Empresa, destino: str, presenca: str = "composing") -> None:
    try:
        evolution_client.enviar_presenca(empresa.evolution_instance, destino, presenca=presenca)
    except Exception:
        pass


def registrar_transbordo_db(empresa_id: int, sessao_cliente: str, transbordo: dict) -> None:
    db = SessionLocal()
    try:
        atendimento = (
            db.query(Atendimento)
            .filter(
                Atendimento.empresa_id == empresa_id,
                Atendimento.telefone_cliente == sessao_cliente,
                Atendimento.status != "finalizado",
            )
            .order_by(Atendimento.id.desc())
            .first()
        )
        nome = transbordo.get("nome_cliente") or "Não informado"
        resumo = f"[{transbordo.get('motivo', 'Transbordo')}]\n{transbordo.get('resumo', '')}".strip()

        if atendimento:
            atendimento.nome_cliente = nome
            atendimento.resumo_transbordo = resumo
            atendimento.status = "aguardando_humano"
        else:
            db.add(
                Atendimento(
                    empresa_id=empresa_id,
                    telefone_cliente=sessao_cliente,
                    nome_cliente=nome,
                    resumo_transbordo=resumo,
                    status="aguardando_humano",
                )
            )
        db.commit()
    except Exception as erro:
        db.rollback()
        print(f"[AVISO] Falha ao salvar atendimento (empresa {empresa_id}): {erro}")
    finally:
        db.close()


def notificar_equipe_evolution(empresa: Empresa, sessao_cliente: str, transbordo: dict) -> None:
    registrar_transbordo_db(empresa.id, sessao_cliente, transbordo)

    if empresa.pausar_apos_transbordo:
        pausar_temporariamente(empresa.id, sessao_cliente, empresa.pausa_humana_horas or 48)

    destino_equipe = normalizar_numero_br(empresa.destino_equipe or "")
    if not destino_equipe:
        print(f"[TRANSBORDO empresa={empresa.id}] Sem destino_equipe configurado para {sessao_cliente}.")
        return

    mensagem = (
        f"*Novo atendimento para equipe — {empresa.nome}*\n\n"
        f"*Cliente:* {transbordo.get('nome_cliente', 'Não informado')}\n"
        f"*WhatsApp:* https://wa.me/{sessao_cliente}\n"
        f"*Motivo:* {transbordo.get('motivo', 'Atendimento humano')}\n\n"
        f"*Resumo:*\n{transbordo.get('resumo', '-')}"
    )
    try:
        enviar_mensagem_evolution(empresa, destino_equipe, destino_equipe, mensagem)
    except Exception as erro:
        print(f"[ERRO TRANSBORDO empresa={empresa.id}]: {erro}")


def cliente_teve_atendimento_humano_recente(empresa: Empresa, remote_jid: str, sessao: str) -> bool:
    chave_checado = f"hist_checado:{empresa.id}:{sessao}"
    if redis_client.exists(chave_checado):
        return False
    redis_client.setex(chave_checado, 24 * 3600, "1")

    try:
        dados = evolution_client.buscar_mensagens(empresa.evolution_instance, remote_jid, limite=10)
        if isinstance(dados, list):
            registros = dados
        else:
            msgs = dados.get("messages", dados)
            registros = msgs.get("records", []) if isinstance(msgs, dict) else []

        limite_segundos = (empresa.pausa_humana_horas or 48) * 3600
        agora = time.time()

        for item in registros:
            key = item.get("key", {})
            if not key.get("fromMe"):
                continue
            msg_id = key.get("id", "")
            if msg_id and redis_client.exists(f"bot_envio_id:{empresa.id}:{msg_id}"):
                continue
            ts = extrair_timestamp(item)
            if ts and (agora - ts) <= limite_segundos:
                pausar_temporariamente(empresa.id, sessao, empresa.pausa_humana_horas or 48)
                print(
                    f"[HISTÓRICO DETECTADO empresa={empresa.id}] Atendimento humano recente para {sessao}."
                )
                return True
    except Exception as erro:
        print(f"[AVISO] Não foi possível consultar histórico prévio de {sessao}: {erro}")

    return False


def baixar_audio_base64_evolution(
    empresa: Empresa,
    key: dict,
    mimetype_padrao: str = "audio/ogg",
) -> tuple[str, str]:
    dados = evolution_client.baixar_midia_base64(empresa.evolution_instance, key, convert_to_mp4=False)
    audio_b64 = dados.get("base64", "")
    if "," in audio_b64:
        audio_b64 = audio_b64.split(",", 1)[1]
    mime_bruto = dados.get("mimetype") or mimetype_padrao or "audio/ogg"
    mime_limpo = mime_bruto.split(";")[0].strip()
    return audio_b64, mime_limpo


def transcrever_audio_gemini(audio_base64: str, mime_type: str) -> str:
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


# =========================================================
# META CLOUD API (MANTIDA PARA COMPATIBILIDADE)
# =========================================================
def enviar_mensagem_meta(telefone_destino: str, texto: str) -> None:
    telefone_destino = normalizar_numero_br(telefone_destino)
    if not WHATSAPP_TOKEN or not WHATSAPP_PHONE_NUMBER_ID:
        print(f"[SIMULAÇÃO META -> {telefone_destino}]: {texto}")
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
        print(f"[META ENVIADO -> {telefone_destino}] OK")
    except Exception as erro:
        print(f"[ERRO META -> {telefone_destino}]: {erro}")


def processar_e_responder_meta(telefone: str, texto_cliente: str) -> None:
    try:
        sessao = normalizar_numero_br(telefone)
        resultado = responder(empresa_id=META_EMPRESA_ID, session_id=sessao, pergunta=texto_cliente)
        enviar_mensagem_meta(sessao, resultado["resposta"])
    except Exception as erro:
        print(f"[ERRO MOTOR RAG (META) -> {telefone}]: {erro}")
