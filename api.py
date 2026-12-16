import os
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, BackgroundTasks, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from motor import responder, limpar_historico

load_dotenv()

WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
WHATSAPP_PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
WEBHOOK_VERIFY_TOKEN = os.getenv("WEBHOOK_VERIFY_TOKEN", "meu_token_secreto")
WHATSAPP_API_VERSION = os.getenv("WHATSAPP_API_VERSION", "v25.0")

app = FastAPI(
    title="API Agente Universal RAG",
    description="Backend do agente pronto para WhatsApp e integrações externas.",
    version="1.0.0",
)


class MensagemEntrada(BaseModel):
    telefone: str
    mensagem: str


def normalizar_numero_br(telefone: str) -> str:
    """Insere o 9º dígito em celulares brasileiros recebidos com 12 dígitos (55 + DDD + 8 dígitos)."""
    digitos = "".join(filter(str.isdigit, telefone))
    if digitos.startswith("55") and len(digitos) == 12:
        return f"{digitos[:4]}9{digitos[4:]}"
    return digitos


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
    """Roda em segundo plano: consulta o agente e devolve no WhatsApp."""
    try:
        sessao = normalizar_numero_br(telefone)
        resultado = responder(session_id=sessao, pergunta=texto_cliente)
        enviar_mensagem_whatsapp(sessao, resultado["resposta"])
    except Exception as erro:
        print(f"[ERRO NO MOTOR RAG -> {telefone}]: {erro}")


@app.get("/health")
def status():
    return {"status": "online"}


@app.post("/chat")
def simular_chat(dados: MensagemEntrada):
    """Rota direta para testar o agente simulando diferentes números de WhatsApp."""
    resultado = responder(session_id=dados.telefone, pergunta=dados.mensagem)
    return {
        "telefone": dados.telefone,
        "resposta": resultado["resposta"],
        "bastidores": resultado["passos"],
    }


@app.delete("/chat/{telefone}")
def resetar_conversa(telefone: str):
    """Apaga o histórico de um número específico."""
    limpar_historico(telefone)
    return {"status": f"Histórico de {telefone} limpo."}


@app.get("/webhook/whatsapp")
def verificar_webhook(
    hub_mode: str = Query(default="", alias="hub.mode"),
    hub_verify_token: str = Query(default="", alias="hub.verify_token"),
    hub_challenge: str = Query(default="", alias="hub.challenge"),
):
    """Etapa obrigatória de validação da URL no painel da Meta."""
    if hub_mode == "subscribe" and hub_verify_token == WEBHOOK_VERIFY_TOKEN:
        return PlainTextResponse(content=hub_challenge)
    raise HTTPException(status_code=403, detail="Token de verificação inválido.")


@app.post("/webhook/whatsapp")
async def receber_webhook(payload: dict, background_tasks: BackgroundTasks):
    """Recebe mensagens reais do WhatsApp e processa sem travar o webhook."""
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

    # Sempre retorna 200 OK imediato para a Meta não reenviar a mensagem
    return {"status": "recebido"}