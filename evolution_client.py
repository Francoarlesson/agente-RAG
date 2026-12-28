import os
import time
from urllib.parse import quote

import requests
from dotenv import load_dotenv

load_dotenv()

EVOLUTION_URL = os.getenv("EVOLUTION_URL", "http://localhost:8080").rstrip("/")
EVOLUTION_API_KEY = os.getenv("EVOLUTION_API_KEY", "").strip()
if not EVOLUTION_API_KEY:
    raise RuntimeError("EVOLUTION_API_KEY deve estar definida no .env.")
WEBHOOK_EVOLUTION_URL = os.getenv(
    "WEBHOOK_EVOLUTION_URL",
    "http://agente_api:8000/webhook/evolution",
)
WEBHOOK_SECRET_TOKEN = os.getenv("WEBHOOK_SECRET_TOKEN", "").strip()


def _headers() -> dict:
    return {
        "apikey": EVOLUTION_API_KEY,
        "Content-Type": "application/json",
    }


def _url_webhook_padrao(webhook_url: str | None = None) -> str:
    url = (webhook_url or WEBHOOK_EVOLUTION_URL).strip()
    if WEBHOOK_SECRET_TOKEN and "token=" not in url:
        separador = "&" if "?" in url else "?"
        url = f"{url}{separador}token={WEBHOOK_SECRET_TOKEN}"
    return url


def _request(method: str, path: str, payload: dict | None = None, timeout: int = 20) -> dict:
    url = f"{EVOLUTION_URL}{path}"
    resp = requests.request(
        method=method,
        url=url,
        headers=_headers(),
        json=payload,
        timeout=timeout,
    )
    if not resp.ok:
        raise RuntimeError(f"Evolution API erro {resp.status_code} em {path}: {resp.text[:300]}")
    try:
        return resp.json()
    except ValueError:
        return {"raw": resp.text}


def criar_instancia(instance_name: str, configurar_hook: bool = True) -> dict:
    """Cria uma nova instância WhatsApp (Baileys) na Evolution API e configura o webhook."""
    inst = instance_name.strip()
    dados = _request(
        "POST",
        "/instance/create",
        payload={
            "instanceName": inst,
            "integration": "WHATSAPP-BAILEYS",
            "qrcode": True,
        },
    )
    if configurar_hook:
        configurar_webhook(inst)
    return dados


def configurar_webhook(instance_name: str, webhook_url: str | None = None) -> dict:
    inst = quote(instance_name.strip(), safe="")
    return _request(
        "POST",
        f"/webhook/set/{inst}",
        payload={
            "webhook": {
                "enabled": True,
                "url": _url_webhook_padrao(webhook_url),
                "webhookByEvents": False,
                "webhookBase64": False,
                "events": ["MESSAGES_UPSERT"],
            }
        },
    )


def obter_qrcode(instance_name: str) -> dict:
    inst = quote(instance_name.strip(), safe="")
    return _request("GET", f"/instance/connect/{inst}")


def status_conexao(instance_name: str) -> dict:
    inst = quote(instance_name.strip(), safe="")
    return _request("GET", f"/instance/connectionState/{inst}")


def desconectar_instancia(instance_name: str) -> dict:
    inst = quote(instance_name.strip(), safe="")
    try:
        return _request("DELETE", f"/instance/logout/{inst}")
    except RuntimeError as erro:
        msg = str(erro).lower()
        if "connection closed" in msg or "404" in msg or "not found" in msg:
            try:
                return _request("DELETE", f"/instance/delete/{inst}")
            except Exception:
                return {"status": "desconectado", "observacao": "Sessão já estava encerrada."}
        raise


def deletar_instancia(instance_name: str) -> dict:
    inst = quote(instance_name.strip(), safe="")
    return _request("DELETE", f"/instance/delete/{inst}")


def resetar_para_novo_numero(instance_name: str) -> dict:
    """Remove a sessão anterior (mesmo travada), recria a instância, reconfigura o webhook e retorna o novo QR Code."""
    inst = instance_name.strip()
    for acao in (desconectar_instancia, deletar_instancia):
        try:
            acao(inst)
        except Exception:
            pass

    time.sleep(1.5)
    criada = criar_instancia(inst, configurar_hook=True)

    tem_qr = isinstance(criada, dict) and (
        criada.get("base64")
        or (isinstance(criada.get("qrcode"), dict) and criada["qrcode"].get("base64"))
    )
    if not tem_qr:
        time.sleep(1.0)
        try:
            qr = obter_qrcode(inst)
            if isinstance(qr, dict):
                return qr
        except Exception:
            pass
    return criada


def enviar_texto(instance_name: str, numero_ou_jid: str, texto: str) -> dict:
    inst = quote(instance_name.strip(), safe="")
    return _request(
        "POST",
        f"/message/sendText/{inst}",
        payload={
            "number": numero_ou_jid,
            "text": texto,
        },
    )


def enviar_presenca(
    instance_name: str,
    numero_ou_jid: str,
    presenca: str = "composing",
    delay_ms: int = 1200,
) -> dict:
    inst = quote(instance_name.strip(), safe="")
    return _request(
        "POST",
        f"/chat/sendPresence/{inst}",
        payload={
            "number": numero_ou_jid,
            "presence": presenca,
            "delay": delay_ms,
        },
        timeout=10,
    )


def baixar_midia_base64(instance_name: str, message_key: dict, convert_to_mp4: bool = False) -> dict:
    inst = quote(instance_name.strip(), safe="")
    return _request(
        "POST",
        f"/chat/getBase64FromMediaMessage/{inst}",
        payload={
            "message": {"key": message_key},
            "convertToMp4": convert_to_mp4,
        },
        timeout=30,
    )


def buscar_mensagens(instance_name: str, remote_jid: str, limite: int = 10) -> dict | list:
    inst = quote(instance_name.strip(), safe="")
    return _request(
        "POST",
        f"/chat/findMessages/{inst}",
        payload={
            "where": {"key": {"remoteJid": remote_jid}},
            "limit": limite,
        },
        timeout=15,
    )
