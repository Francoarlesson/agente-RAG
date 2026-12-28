import asyncio
import hashlib
import hmac
import json
import os
import re
import shutil
import time

import chromadb
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

import evolution_client
import whatsapp_service as ws
from auth import (
    criar_token_acesso,
    exigir_superadmin,
    gerar_hash_senha,
    obter_usuario_atual,
    resolver_empresa_autorizada,
    verificar_senha,
)
from criar_db import criar_db, pasta_base_empresa
from database import Base, SessionLocal, engine, get_db, redis_client
from ferramentas import CAMINHO_DB, nome_collection, recarregar_db
from models import Atendimento, ConsumoToken, Documento, Empresa, Usuario
from motor import (
    SYSTEM_PROMPT_PADRAO,
    limpar_historico,
    responder,
    restaurar_prompt_padrao,
)

load_dotenv()

WEBHOOK_VERIFY_TOKEN = os.getenv("WEBHOOK_VERIFY_TOKEN", "").strip()
WEBHOOK_SECRET_TOKEN = os.getenv("WEBHOOK_SECRET_TOKEN", "").strip()
META_APP_SECRET = os.getenv("META_APP_SECRET", "").strip()
HABILITAR_DOCS = os.getenv("HABILITAR_DOCS", "false").strip().lower() == "true"
MAX_PDF_BYTES = int(os.getenv("MAX_PDF_MB", "15")) * 1024 * 1024
LOGIN_MAX_TENTATIVAS = int(os.getenv("LOGIN_MAX_TENTATIVAS", "10"))
LOGIN_JANELA_SEGUNDOS = int(os.getenv("LOGIN_JANELA_SEGUNDOS", "900"))

app = FastAPI(
    title="Agente RAG WhatsApp SaaS (Multi-Tenant)",
    version="2.0.0",
    docs_url="/docs" if HABILITAR_DOCS else None,
    redoc_url="/redoc" if HABILITAR_DOCS else None,
    openapi_url="/openapi.json" if HABILITAR_DOCS else None,
)

_cors_raw = os.getenv("CORS_ORIGINS", "http://localhost:8501,http://127.0.0.1:8501").strip()
CORS_ORIGINS = [o.strip() for o in _cors_raw.split(",") if o.strip() and o.strip() != "*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

# Garante tabelas criadas ao subir a API
Base.metadata.create_all(bind=engine)

# Buffers de debounce em RAM indexados por (empresa_id, sessao)
_buffers_texto: dict[tuple[int, str], list[str]] = {}
_buffers_midia: dict[tuple[int, str], dict[str, int]] = {}
_destinos_jid: dict[tuple[int, str], str] = {}
_tarefas_debounce: dict[tuple[int, str], asyncio.Task] = {}


# =========================================================
# SCHEMAS PYDANTIC
# =========================================================
class LoginRequest(BaseModel):
    email: str
    senha: str


class MensagemEntrada(BaseModel):
    telefone: str = Field(default="teste_painel")
    mensagem: str


class EmpresaCreate(BaseModel):
    nome: str
    slug: str
    evolution_instance: str
    prompt_sistema: str = SYSTEM_PROMPT_PADRAO
    destino_equipe: Optional[str] = None
    limite_mensagens_mes: int = 1000
    criar_instancia_evolution: bool = False
    admin_nome: Optional[str] = None
    admin_email: Optional[str] = None
    admin_senha: Optional[str] = None


class EmpresaUpdate(BaseModel):
    nome: Optional[str] = None
    evolution_instance: Optional[str] = None
    limite_mensagens_mes: Optional[int] = None
    ativo: Optional[bool] = None


class UsuarioCreate(BaseModel):
    empresa_id: Optional[int] = None
    nome: str
    email: str
    senha: str
    papel: str = "cliente"  # superadmin | cliente


class ConfigEmpresaUpdate(BaseModel):
    prompt_sistema: Optional[str] = None
    destino_equipe: Optional[str] = None
    pausar_apos_transbordo: Optional[bool] = None
    pausa_humana_horas: Optional[int] = None
    debounce_segundos: Optional[int] = None
    horario_ativo: Optional[bool] = None
    fuso_horario: Optional[str] = None
    modo_fora_horario: Optional[str] = None
    horario_semana: Optional[str] = None
    horario_sabado: Optional[str] = None
    horario_domingo: Optional[str] = None
    descricao_horario: Optional[str] = None
    cooldown_aviso_fechado_horas: Optional[int] = None
    modo_teste: Optional[bool] = None
    numeros_teste: Optional[str] = None
    limpar_historicos: bool = False


def _serializar_empresa(emp: Empresa) -> dict:
    return {
        "id": emp.id,
        "nome": emp.nome,
        "slug": emp.slug,
        "evolution_instance": emp.evolution_instance,
        "prompt_sistema": emp.prompt_sistema,
        "destino_equipe": emp.destino_equipe,
        "pausar_apos_transbordo": emp.pausar_apos_transbordo,
        "pausa_humana_horas": emp.pausa_humana_horas,
        "debounce_segundos": emp.debounce_segundos,
        "horario_ativo": emp.horario_ativo,
        "fuso_horario": emp.fuso_horario,
        "modo_fora_horario": emp.modo_fora_horario,
        "horario_semana": emp.horario_semana,
        "horario_sabado": emp.horario_sabado,
        "horario_domingo": emp.horario_domingo,
        "descricao_horario": emp.descricao_horario,
        "cooldown_aviso_fechado_horas": emp.cooldown_aviso_fechado_horas,
        "modo_teste": emp.modo_teste,
        "numeros_teste": emp.numeros_teste,
        "limite_mensagens_mes": emp.limite_mensagens_mes,
        "ativo": emp.ativo,
    }


# =========================================================
# DEBOUNCE, ÁUDIO E COMANDOS ADMIN VIA WHATSAPP
# =========================================================
def _cancelar_debounce(empresa_id: int, sessao: str) -> None:
    chave = (empresa_id, sessao)
    tarefa = _tarefas_debounce.pop(chave, None)
    if tarefa and not tarefa.done():
        tarefa.cancel()
    _buffers_texto.pop(chave, None)
    _buffers_midia.pop(chave, None)
    _destinos_jid.pop(chave, None)


def _agendar_debounce(empresa_id: int, sessao: str, destino_jid: str, segundos: int) -> None:
    chave = (empresa_id, sessao)
    _destinos_jid[chave] = destino_jid
    tarefa_anterior = _tarefas_debounce.get(chave)
    if tarefa_anterior and not tarefa_anterior.done():
        tarefa_anterior.cancel()
    _tarefas_debounce[chave] = asyncio.create_task(
        _executar_apos_debounce(empresa_id, sessao, max(1, int(segundos or 8)))
    )


async def _executar_apos_debounce(empresa_id: int, sessao: str, segundos: int) -> None:
    chave = (empresa_id, sessao)
    try:
        await asyncio.sleep(segundos)
    except asyncio.CancelledError:
        return

    textos = _buffers_texto.pop(chave, [])
    midias = _buffers_midia.pop(chave, {})
    destino_jid = _destinos_jid.pop(chave, sessao)
    _tarefas_debounce.pop(chave, None)

    partes = list(textos)
    if midias:
        desc_midias = ", ".join(f"{qtd} {tipo}(s)" for tipo, qtd in midias.items())
        partes.append(f"[O cliente enviou {desc_midias} pelo WhatsApp]")

    mensagem_consolidada = "\n".join(p for p in partes if p).strip()
    if not mensagem_consolidada:
        return

    db = SessionLocal()
    try:
        empresa = db.get(Empresa, empresa_id)
        if not empresa or not empresa.ativo:
            return
        if ws.obter_motivo_pausa(empresa.id, sessao):
            return
        if ws.empresa_atingiu_limite_mensal(db, empresa):
            print(f"[LIMITE MENSAL] Empresa {empresa.id} ({empresa.nome}) atingiu o limite.")
            return

        # Modo fora do horário com aviso fixo (não chama IA)
        if not ws.loja_esta_aberta(empresa) and empresa.modo_fora_horario == "aviso_fixo":
            aviso = ws.prefixo_fora_horario(empresa, sessao)
            if aviso:
                await asyncio.to_thread(ws.enviar_mensagem_evolution, empresa, destino_jid, sessao, aviso)
            return

        await asyncio.to_thread(ws.enviar_presenca_evolution, empresa, destino_jid, "composing")

        resultado = await asyncio.to_thread(
            responder,
            empresa.id,
            sessao,
            mensagem_consolidada,
            empresa.prompt_sistema,
        )

        prefixo = ws.prefixo_fora_horario(empresa, sessao)
        texto_final = f"{prefixo}{resultado['resposta']}".strip()

        await asyncio.to_thread(
            ws.enviar_mensagem_evolution,
            empresa,
            destino_jid,
            sessao,
            texto_final,
        )

        if resultado.get("transbordo"):
            await asyncio.to_thread(
                ws.notificar_equipe_evolution,
                empresa,
                sessao,
                resultado["transbordo"],
            )
    except Exception as erro:
        print(f"[ERRO DEBOUNCE empresa={empresa_id} sessao={sessao}]: {erro}")
    finally:
        db.close()


async def _transcrever_e_enfileirar_audio(
    empresa_id: int,
    destino_jid: str,
    sessao: str,
    key: dict,
    audio_msg: dict,
    debounce_segundos: int,
) -> None:
    db = SessionLocal()
    try:
        empresa = db.get(Empresa, empresa_id)
        if not empresa or not empresa.ativo:
            return
        mime_padrao = audio_msg.get("mimetype") or "audio/ogg"
        audio_b64, mime_limpo = await asyncio.to_thread(
            ws.baixar_audio_base64_evolution, empresa, key, mime_padrao
        )
        transcricao = await asyncio.to_thread(ws.transcrever_audio_gemini, audio_b64, mime_limpo)
        if not transcricao:
            await asyncio.to_thread(
                ws.enviar_mensagem_evolution,
                empresa,
                destino_jid,
                sessao,
                "Não consegui entender o áudio, pode mandar em texto ou gravar novamente?",
            )
            return
        print(f"[ÁUDIO TRANSCRITO empresa={empresa_id} <- {sessao}]: {transcricao}")
        _buffers_texto.setdefault((empresa_id, sessao), []).append(transcricao)
        _agendar_debounce(empresa_id, sessao, destino_jid, debounce_segundos)
    except Exception as erro:
        print(f"[ERRO ÁUDIO empresa={empresa_id} <- {sessao}]: {erro}")
    finally:
        db.close()


def _processar_comando_admin(empresa: Empresa, destino_jid: str, sessao_admin: str, texto: str) -> None:
    partes = texto.strip().split()
    cmd = partes[0].lower()
    alvo = ws.normalizar_numero_br(partes[1]) if len(partes) > 1 else ""

    if cmd == "#status":
        dados = ws.listar_pausados(empresa)
        temp = dados["pausados_temporarios_horas_restantes"]
        perm = dados["pausados_permanentes"]
        status_loja = "ABERTA" if dados["loja_aberta"] else f"FECHADA ({empresa.modo_fora_horario})"
        linhas = [
            f"*Status do Agente — {empresa.nome}*",
            f"• Loja agora: {status_loja}",
            f"• Transbordo equipe: {'CONFIGURADO' if empresa.destino_equipe else 'NÃO CONFIGURADO'}",
            f"• Modo teste: {'ATIVO (' + ', '.join(dados['numeros_teste']) + ')' if dados['modo_teste_ativo'] else 'DESATIVADO'}",
            f"• Pausas temporárias ({len(temp)}): "
            + (", ".join(f"{n} ({h}h)" for n, h in temp.items()) or "nenhuma"),
            f"• Pausas permanentes ({len(perm)}): " + (", ".join(perm) or "nenhuma"),
            "",
            "Comandos: `#pausar NUM`, `#fixar NUM`, `#bot NUM`, `#status`",
        ]
        ws.enviar_mensagem_evolution(empresa, destino_jid, sessao_admin, "\n".join(linhas))
        return

    if not alvo:
        ws.enviar_mensagem_evolution(
            empresa,
            destino_jid,
            sessao_admin,
            "Informe o número com DDD. Ex.: `#fixar 31999990000` ou `#bot 31999990000`.",
        )
        return

    if cmd == "#pausar":
        horas = empresa.pausa_humana_horas or 48
        ws.pausar_temporariamente(empresa.id, alvo, horas)
        _cancelar_debounce(empresa.id, alvo)
        ws.enviar_mensagem_evolution(empresa, destino_jid, sessao_admin, f"Bot pausado por {horas}h para *{alvo}*.")
    elif cmd == "#fixar":
        ws.pausar_permanentemente(empresa.id, alvo)
        _cancelar_debounce(empresa.id, alvo)
        ws.enviar_mensagem_evolution(empresa, destino_jid, sessao_admin, f"Bot pausado *permanentemente* para *{alvo}*.")
    elif cmd == "#bot":
        ws.reativar_bot(empresa.id, alvo)
        ws.enviar_mensagem_evolution(empresa, destino_jid, sessao_admin, f"Bot *reativado* para *{alvo}*.")
    else:
        ws.enviar_mensagem_evolution(
            empresa,
            destino_jid,
            sessao_admin,
            "Comando não reconhecido. Use: `#pausar NUM`, `#fixar NUM`, `#bot NUM` ou `#status`.",
        )


# =========================================================
# HEALTH E AUTENTICAÇÃO
# =========================================================
@app.get("/health")
def health(db: Session = Depends(get_db)):
    total_empresas = db.query(Empresa).count()
    redis_ok = False
    try:
        redis_ok = bool(redis_client.ping())
    except Exception:
        pass
    return {
        "status": "online",
        "modo": "multi-tenant",
        "empresas_cadastradas": total_empresas,
        "redis_ok": redis_ok,
    }


@app.post("/auth/login")
def login(dados: LoginRequest, db: Session = Depends(get_db)):
    email = dados.email.strip().lower()
    chave_rl = f"rag:login_fail:{hashlib.sha256(email.encode()).hexdigest()[:24]}"
    try:
        tentativas = int(redis_client.get(chave_rl) or 0)
        if tentativas >= LOGIN_MAX_TENTATIVAS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Muitas tentativas inválidas. Aguarde alguns minutos e tente novamente.",
            )
    except HTTPException:
        raise
    except Exception:
        pass

    usuario = db.query(Usuario).filter(Usuario.email == email).first()
    if not usuario or not usuario.ativo or not verificar_senha(dados.senha, usuario.senha_hash):
        try:
            atual = redis_client.incr(chave_rl)
            if atual == 1:
                redis_client.expire(chave_rl, LOGIN_JANELA_SEGUNDOS)
        except Exception:
            pass
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="E-mail ou senha inválidos.",
        )
    try:
        redis_client.delete(chave_rl)
    except Exception:
        pass
    token = criar_token_acesso(usuario)
    return {
        "access_token": token,
        "token_type": "bearer",
        "usuario": {
            "id": usuario.id,
            "nome": usuario.nome,
            "email": usuario.email,
            "papel": usuario.papel,
            "empresa_id": usuario.empresa_id,
        },
    }


@app.get("/auth/me")
def me(usuario: Usuario = Depends(obter_usuario_atual)):
    return {
        "id": usuario.id,
        "nome": usuario.nome,
        "email": usuario.email,
        "papel": usuario.papel,
        "empresa_id": usuario.empresa_id,
    }


# =========================================================
# ROTAS SUPER ADMIN (GESTÃO DO SAAS)
# =========================================================
@app.get("/admin/empresas")
def admin_listar_empresas(
    _: Usuario = Depends(exigir_superadmin),
    db: Session = Depends(get_db),
):
    empresas = db.query(Empresa).order_by(Empresa.id.asc()).all()
    resultado = []
    for emp in empresas:
        totais = (
            db.query(
                func.count(ConsumoToken.id),
                func.coalesce(func.sum(ConsumoToken.tokens_entrada), 0),
                func.coalesce(func.sum(ConsumoToken.tokens_saida), 0),
                func.coalesce(func.sum(ConsumoToken.custo_estimado_usd), 0),
            )
            .filter(ConsumoToken.empresa_id == emp.id)
            .first()
        )
        item = _serializar_empresa(emp)
        item["consumo"] = {
            "requisicoes": int(totais[0] or 0),
            "tokens_entrada": int(totais[1] or 0),
            "tokens_saida": int(totais[2] or 0),
            "custo_estimado_usd": float(totais[3] or 0),
        }
        resultado.append(item)
    return {"empresas": resultado}


@app.post("/admin/empresas", status_code=201)
async def admin_criar_empresa(
    dados: EmpresaCreate,
    _: Usuario = Depends(exigir_superadmin),
    db: Session = Depends(get_db),
):
    slug = re.sub(r"[^a-z0-9-]+", "-", dados.slug.strip().lower()).strip("-")
    instancia = dados.evolution_instance.strip()

    if db.query(Empresa).filter((Empresa.slug == slug) | (Empresa.evolution_instance == instancia)).first():
        raise HTTPException(
            status_code=409,
            detail="Já existe uma empresa com esse slug ou evolution_instance.",
        )

    empresa = Empresa(
        nome=dados.nome.strip(),
        slug=slug,
        evolution_instance=instancia,
        prompt_sistema=dados.prompt_sistema.strip() or SYSTEM_PROMPT_PADRAO,
        destino_equipe=ws.normalizar_numero_br(dados.destino_equipe) if dados.destino_equipe else None,
        limite_mensagens_mes=dados.limite_mensagens_mes,
        ativo=True,
    )
    db.add(empresa)
    db.commit()
    db.refresh(empresa)

    pasta_base_empresa(empresa.id)

    usuario_criado = None
    if dados.admin_email and dados.admin_senha:
        email_u = dados.admin_email.strip().lower()
        if db.query(Usuario).filter(Usuario.email == email_u).first():
            raise HTTPException(status_code=409, detail="E-mail do usuário já cadastrado.")
        u = Usuario(
            empresa_id=empresa.id,
            nome=(dados.admin_nome or empresa.nome).strip(),
            email=email_u,
            senha_hash=gerar_hash_senha(dados.admin_senha),
            papel="cliente",
            ativo=True,
        )
        db.add(u)
        db.commit()
        usuario_criado = {"id": u.id, "email": u.email, "papel": u.papel}

    evolution_info = None
    if dados.criar_instancia_evolution:
        try:
            evolution_info = await asyncio.to_thread(evolution_client.criar_instancia, instancia, True)
        except Exception as erro:
            evolution_info = {"erro": str(erro)}

    return {
        "empresa": _serializar_empresa(empresa),
        "usuario": usuario_criado,
        "evolution": evolution_info,
    }


@app.patch("/admin/empresas/{empresa_id}")
def admin_atualizar_empresa(
    empresa_id: int,
    dados: EmpresaUpdate,
    _: Usuario = Depends(exigir_superadmin),
    db: Session = Depends(get_db),
):
    empresa = db.get(Empresa, empresa_id)
    if not empresa:
        raise HTTPException(status_code=404, detail="Empresa não encontrada.")

    for campo, valor in dados.model_dump(exclude_none=True).items():
        setattr(empresa, campo, valor)
    db.commit()
    db.refresh(empresa)
    return {"empresa": _serializar_empresa(empresa)}


@app.delete("/admin/empresas/{empresa_id}")
async def admin_excluir_empresa(
    empresa_id: int,
    deletar_instancia_evolution: bool = Query(default=False),
    _: Usuario = Depends(exigir_superadmin),
    db: Session = Depends(get_db),
):
    empresa = db.get(Empresa, empresa_id)
    if not empresa:
        raise HTTPException(status_code=404, detail="Empresa não encontrada.")

    nome_empresa = empresa.nome
    slug_empresa = empresa.slug
    instancia = empresa.evolution_instance

    # 1. Cancela buffers e tarefas de debounce em RAM dessa empresa
    for _, sessao in [k for k in list(_tarefas_debounce.keys()) if k[0] == empresa_id]:
        _cancelar_debounce(empresa_id, sessao)
    for mapa in (_buffers_texto, _buffers_midia, _destinos_jid):
        for k in [k for k in list(mapa.keys()) if k[0] == empresa_id]:
            mapa.pop(k, None)

    # 2. Apaga no PostgreSQL (CASCADE remove usuarios, documentos, atendimentos e consumo_tokens)
    db.delete(empresa)
    db.commit()

    # 3. Remove collection isolada do ChromaDB e limpa cache
    recarregar_db(empresa_id)
    chroma_removido = False
    try:
        chromadb.PersistentClient(path=CAMINHO_DB).delete_collection(
            name=nome_collection(empresa_id)
        )
        chroma_removido = True
    except Exception:
        pass

    # 4. Remove pasta local de PDFs da empresa
    pasta = pasta_base_empresa(empresa_id)
    shutil.rmtree(pasta, ignore_errors=True)

    # 5. Remove chaves da empresa no Redis
    prefixos_redis = (
        "historico",
        "pausa_temp",
        "pausa_perm",
        "cooldown_fechado",
        "msg_proc",
        "bot_envio_txt",
        "bot_envio_id",
        "hist_checado",
    )
    chaves_removidas = 0
    for prefixo in prefixos_redis:
        chaves = list(redis_client.scan_iter(match=f"{prefixo}:{empresa_id}:*"))
        if chaves:
            chaves_removidas += int(redis_client.delete(*chaves))

    # 6. Opcional: remove a instância na Evolution API
    evolution_info = None
    if deletar_instancia_evolution and instancia:
        try:
            evolution_info = await asyncio.to_thread(evolution_client.deletar_instancia, instancia)
        except Exception as erro:
            evolution_info = {"erro": str(erro)}

    return {
        "status": "excluida",
        "empresa_id": empresa_id,
        "nome": nome_empresa,
        "slug": slug_empresa,
        "chroma_removido": chroma_removido,
        "chaves_redis_removidas": chaves_removidas,
        "evolution": evolution_info,
    }


@app.post("/admin/usuarios", status_code=201)
def admin_criar_usuario(
    dados: UsuarioCreate,
    _: Usuario = Depends(exigir_superadmin),
    db: Session = Depends(get_db),
):
    email = dados.email.strip().lower()
    if db.query(Usuario).filter(Usuario.email == email).first():
        raise HTTPException(status_code=409, detail="E-mail já cadastrado.")
    if dados.papel not in ("superadmin", "cliente"):
        raise HTTPException(status_code=400, detail="Papel deve ser 'superadmin' ou 'cliente'.")
    if dados.papel == "cliente" and not dados.empresa_id:
        raise HTTPException(status_code=400, detail="Usuário 'cliente' precisa de empresa_id.")

    usuario = Usuario(
        empresa_id=dados.empresa_id if dados.papel == "cliente" else None,
        nome=dados.nome.strip(),
        email=email,
        senha_hash=gerar_hash_senha(dados.senha),
        papel=dados.papel,
        ativo=True,
    )
    db.add(usuario)
    db.commit()
    db.refresh(usuario)
    return {
        "id": usuario.id,
        "nome": usuario.nome,
        "email": usuario.email,
        "papel": usuario.papel,
        "empresa_id": usuario.empresa_id,
    }


# =========================================================
# ROTAS DA EMPRESA (PAINEL DO CLIENTE OU SUPER ADMIN)
# =========================================================
@app.get("/empresa/config")
def obter_config_empresa(
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    return _serializar_empresa(empresa)


@app.put("/empresa/config")
def atualizar_config_empresa(
    dados: ConfigEmpresaUpdate,
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    payload = dados.model_dump(exclude_none=True)
    deve_limpar = payload.pop("limpar_historicos", False)

    if "destino_equipe" in payload:
        payload["destino_equipe"] = ws.normalizar_numero_br(payload["destino_equipe"]) or None

    for campo, valor in payload.items():
        setattr(empresa, campo, valor)

    db.commit()
    db.refresh(empresa)

    if deve_limpar:
        limpar_historico(empresa.id)

    return {"status": "atualizado", "empresa": _serializar_empresa(empresa)}


@app.post("/empresa/prompt/restaurar")
def empresa_restaurar_prompt(
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    prompt = restaurar_prompt_padrao(empresa.id)
    limpar_historico(empresa.id)
    return {"status": "restaurado", "prompt_sistema": prompt}


@app.post("/empresa/chat")
async def empresa_simular_chat(
    dados: MensagemEntrada,
    notificar_equipe: bool = False,
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    resultado = await asyncio.to_thread(
        responder,
        empresa.id,
        dados.telefone,
        dados.mensagem,
        empresa.prompt_sistema,
    )
    if notificar_equipe and resultado.get("transbordo"):
        await asyncio.to_thread(
            ws.notificar_equipe_evolution,
            empresa,
            dados.telefone,
            resultado["transbordo"],
        )
    return resultado


@app.delete("/empresa/chat/{telefone}")
def empresa_resetar_chat(
    telefone: str,
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    limpar_historico(empresa.id, telefone)
    return {"status": "historico_limpo", "empresa_id": empresa.id, "telefone": telefone}


@app.get("/empresa/documentos")
def empresa_listar_documentos(
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    docs = (
        db.query(Documento)
        .filter(Documento.empresa_id == empresa.id)
        .order_by(Documento.enviado_em.desc())
        .all()
    )
    return {
        "empresa_id": empresa.id,
        "documentos": [
            {
                "id": d.id,
                "nome_arquivo": d.nome_arquivo,
                "total_chunks": d.total_chunks,
                "status": d.status,
                "enviado_em": d.enviado_em.isoformat() if d.enviado_em else None,
            }
            for d in docs
        ],
    }


@app.post("/empresa/documentos")
async def empresa_upload_documento(
    arquivo: UploadFile = File(...),
    limpar_historicos: bool = True,
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    nome_seguro = Path(arquivo.filename or "").name
    if not nome_seguro or nome_seguro in (".", "..") or not nome_seguro.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Envie apenas arquivos .pdf.")

    pasta = pasta_base_empresa(empresa.id).resolve()
    destino = (pasta / nome_seguro).resolve()
    if destino.parent != pasta:
        raise HTTPException(status_code=400, detail="Nome de arquivo inválido.")

    conteudo = await arquivo.read(MAX_PDF_BYTES + 1)
    if len(conteudo) > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail=f"Arquivo excede o limite de {MAX_PDF_BYTES // (1024 * 1024)} MB.")
    if not conteudo.startswith(b"%PDF-"):
        raise HTTPException(status_code=400, detail="Arquivo inválido: o conteúdo não é um PDF válido.")
    destino.write_bytes(conteudo)

    resumo = await asyncio.to_thread(criar_db, empresa.id)
    if limpar_historicos:
        limpar_historico(empresa.id)
    return {"status": "indexado", "arquivo": nome_seguro, "resumo": resumo}


@app.delete("/empresa/documentos/{nome_arquivo}")
async def empresa_excluir_documento(
    nome_arquivo: str,
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    nome_seguro = Path(nome_arquivo).name
    pasta = pasta_base_empresa(empresa.id).resolve()
    alvo = (pasta / nome_seguro).resolve()
    if alvo.parent != pasta or not alvo.is_file():
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
    alvo.unlink()
    resumo = await asyncio.to_thread(criar_db, empresa.id)
    limpar_historico(empresa.id)
    return {"status": "removido", "arquivo": nome_seguro, "resumo": resumo}


@app.post("/empresa/recarregar")
async def empresa_recarregar_base(
    reindexar: bool = False,
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    resumo = None
    if reindexar:
        resumo = await asyncio.to_thread(criar_db, empresa.id)
    else:
        recarregar_db(empresa.id)
    limpar_historico(empresa.id)
    return {"status": "recarregado", "empresa_id": empresa.id, "resumo": resumo}


@app.get("/empresa/pausados")
def empresa_ver_pausados(
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    return ws.listar_pausados(empresa)


@app.post("/empresa/pausar/{telefone}")
def empresa_pausar(
    telefone: str,
    permanente: bool = False,
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    sessao = ws.normalizar_numero_br(telefone)
    if permanente:
        ws.pausar_permanentemente(empresa.id, sessao)
    else:
        ws.pausar_temporariamente(empresa.id, sessao, empresa.pausa_humana_horas or 48)
    _cancelar_debounce(empresa.id, sessao)
    return {"status": "pausado", "telefone": sessao, "permanente": permanente}


@app.post("/empresa/reativar/{telefone}")
def empresa_reativar(
    telefone: str,
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    sessao = ws.normalizar_numero_br(telefone)
    ws.reativar_bot(empresa.id, sessao)
    return {"status": "reativado", "telefone": sessao}


@app.get("/empresa/atendimentos")
def empresa_listar_atendimentos(
    limite: int = 50,
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    itens = (
        db.query(Atendimento)
        .filter(Atendimento.empresa_id == empresa.id)
        .order_by(Atendimento.atualizado_em.desc())
        .limit(min(limite, 200))
        .all()
    )
    return {
        "atendimentos": [
            {
                "id": a.id,
                "telefone_cliente": a.telefone_cliente,
                "nome_cliente": a.nome_cliente,
                "resumo_transbordo": a.resumo_transbordo,
                "status": a.status,
                "atualizado_em": a.atualizado_em.isoformat() if a.atualizado_em else None,
            }
            for a in itens
        ]
    }


@app.get("/empresa/whatsapp/status")
async def empresa_whatsapp_status(
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    try:
        dados = await asyncio.to_thread(evolution_client.status_conexao, empresa.evolution_instance)
        return {"instance": empresa.evolution_instance, "dados": dados}
    except Exception as erro:
        return {"instance": empresa.evolution_instance, "erro": str(erro)}


@app.post("/empresa/whatsapp/criar")
async def empresa_whatsapp_criar(
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    try:
        dados = await asyncio.to_thread(evolution_client.criar_instancia, empresa.evolution_instance, True)
        return {"instance": empresa.evolution_instance, "dados": dados}
    except Exception as erro:
        raise HTTPException(status_code=502, detail=str(erro))


@app.get("/empresa/whatsapp/qrcode")
async def empresa_whatsapp_qrcode(
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    try:
        dados = await asyncio.to_thread(evolution_client.obter_qrcode, empresa.evolution_instance)
        return {"instance": empresa.evolution_instance, "dados": dados}
    except Exception as erro:
        raise HTTPException(status_code=502, detail=str(erro))


@app.post("/empresa/whatsapp/desconectar")
async def empresa_whatsapp_desconectar(
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    try:
        dados = await asyncio.to_thread(evolution_client.desconectar_instancia, empresa.evolution_instance)
        return {"instance": empresa.evolution_instance, "dados": dados}
    except Exception as erro:
        raise HTTPException(status_code=502, detail=str(erro))


@app.post("/empresa/whatsapp/trocar-numero")
async def empresa_whatsapp_trocar_numero(
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    try:
        dados = await asyncio.to_thread(
            evolution_client.resetar_para_novo_numero,
            empresa.evolution_instance,
        )
        return {"instance": empresa.evolution_instance, "dados": dados}
    except Exception as erro:
        raise HTTPException(status_code=502, detail=str(erro))


@app.post("/empresa/whatsapp/webhook")
async def empresa_whatsapp_configurar_webhook(
    empresa_id: Optional[int] = Query(default=None),
    usuario: Usuario = Depends(obter_usuario_atual),
    db: Session = Depends(get_db),
):
    empresa = resolver_empresa_autorizada(usuario, db, empresa_id)
    try:
        dados = await asyncio.to_thread(
            evolution_client.configurar_webhook,
            empresa.evolution_instance,
        )
        return {"instance": empresa.evolution_instance, "dados": dados}
    except Exception as erro:
        raise HTTPException(status_code=502, detail=str(erro))


# =========================================================
# WEBHOOK META CLOUD API (MANTIDO)
# =========================================================
@app.get("/webhook/whatsapp")
def verificar_webhook_meta(
    hub_mode: str = Query(default="", alias="hub.mode"),
    hub_verify_token: str = Query(default="", alias="hub.verify_token"),
    hub_challenge: str = Query(default="", alias="hub.challenge"),
):
    if (
        WEBHOOK_VERIFY_TOKEN
        and hub_mode == "subscribe"
        and hmac.compare_digest(hub_verify_token, WEBHOOK_VERIFY_TOKEN)
    ):
        return PlainTextResponse(content=hub_challenge)
    raise HTTPException(status_code=403, detail="Token de verificação inválido.")


@app.post("/webhook/whatsapp")
async def receber_webhook_meta(
    request: Request,
    background_tasks: BackgroundTasks,
    x_hub_signature_256: str = Header(default="", alias="X-Hub-Signature-256"),
):
    corpo_bruto = await request.body()
    if not META_APP_SECRET or not x_hub_signature_256.startswith("sha256="):
        raise HTTPException(status_code=401, detail="Assinatura Meta inválida ou não configurada.")
    esperada = "sha256=" + hmac.new(META_APP_SECRET.encode("utf-8"), corpo_bruto, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(esperada, x_hub_signature_256.strip()):
        raise HTTPException(status_code=401, detail="Assinatura Meta inválida.")
    try:
        payload = json.loads(corpo_bruto.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=400, detail="Payload JSON inválido.")
    try:
        entrada = payload.get("entry", [{}])[0]
        mudanca = entrada.get("changes", [{}])[0].get("value", {})
        for status_msg in mudanca.get("statuses", []):
            if status_msg.get("status") == "failed":
                print(f"[FALHA META]: {status_msg.get('errors')}")

        for msg in mudanca.get("messages", []):
            if msg.get("type") == "text":
                telefone = msg["from"]
                texto = msg["text"]["body"]
                background_tasks.add_task(ws.processar_e_responder_meta, telefone, texto)
    except Exception as erro:
        print(f"[ERRO WEBHOOK META]: {erro}")
    return {"status": "recebido"}


# =========================================================
# WEBHOOK EVOLUTION API (MULTI-TENANT POR INSTÂNCIA)
# =========================================================
@app.post("/webhook/evolution")
async def receber_webhook_evolution(
    payload: dict,
    token: str = Query(default=""),
    db: Session = Depends(get_db),
):
    if not WEBHOOK_SECRET_TOKEN or not hmac.compare_digest(token, WEBHOOK_SECRET_TOKEN):
        raise HTTPException(status_code=403, detail="Token do webhook inválido.")

    try:
        evento = str(payload.get("event", "")).lower()
        if evento not in ("messages.upsert", "messages_upsert"):
            return {"status": "ignorado"}

        instancia = str(payload.get("instance", "")).strip()
        if not instancia:
            return {"status": "sem_instancia"}

        empresa = db.query(Empresa).filter(Empresa.evolution_instance == instancia).first()
        if not empresa:
            print(f"[WEBHOOK] Instância não cadastrada no banco: {instancia}")
            return {"status": "empresa_nao_encontrada"}
        if not empresa.ativo:
            return {"status": "empresa_inativa"}

        data = payload.get("data", {})
        if isinstance(data, list):
            data = data[0] if data else {}

        key = data.get("key", {})
        remote_jid = key.get("remoteJid", "")
        msg_id = key.get("id", "")

        if not remote_jid or remote_jid.endswith("@g.us") or remote_jid == "status@broadcast":
            return {"status": "ignorado"}

        if ws.ja_processada(empresa.id, msg_id):
            return {"status": "duplicada"}

        ts = ws.extrair_timestamp(data)
        if ts and (time.time() - ts) > ws.MAX_IDADE_MENSAGEM_SEGUNDOS:
            return {"status": "antiga"}

        jid_real = (
            key.get("remoteJidAlt")
            if remote_jid.endswith("@lid") and key.get("remoteJidAlt")
            else remote_jid
        )
        numero_bruto = jid_real.split("@")[0].split(":")[0]
        sessao = ws.normalizar_numero_br(numero_bruto) if numero_bruto.isdigit() else numero_bruto

        sender_raw = str(payload.get("sender", ""))
        sender_num = sender_raw.split("@")[0].split(":")[0]
        sessao_propria = ws.normalizar_numero_br(sender_num) if sender_num.isdigit() else ""

        msg = ws.desembrulhar_mensagem(data.get("message", {}))
        texto = ws.extrair_texto_evolution(msg)

        # 1) Mensagens enviadas pelo próprio número da empresa (fromMe = True)
        if key.get("fromMe"):
            if ws.foi_mensagem_do_bot(empresa.id, sessao, msg_id, texto):
                return {"status": "echo_bot"}

            if sessao_propria and sessao == sessao_propria and texto.startswith("#"):
                await asyncio.to_thread(_processar_comando_admin, empresa, jid_real, sessao, texto)
                return {"status": "comando_admin"}

            if sessao != sessao_propria:
                ws.pausar_temporariamente(empresa.id, sessao, empresa.pausa_humana_horas or 48)
                _cancelar_debounce(empresa.id, sessao)
                print(f"[HUMANO ASSUMIU empresa={empresa.id} -> {sessao}]")
                return {"status": "humano_assumiu"}

            return {"status": "ignorado_self"}

        # 2) Mensagens recebidas de clientes (fromMe = False)
        numeros_teste = ws.parse_numeros_teste(empresa.numeros_teste)
        if empresa.modo_teste and numeros_teste and sessao not in numeros_teste:
            return {"status": "bloqueado_modo_teste"}

        motivo_pausa = ws.obter_motivo_pausa(empresa.id, sessao)
        if motivo_pausa:
            return {"status": "pausado", "motivo": motivo_pausa}

        ja_atendido = await asyncio.to_thread(
            ws.cliente_teve_atendimento_humano_recente, empresa, remote_jid, sessao
        )
        if ja_atendido:
            return {"status": "ja_em_atendimento_humano"}

        debounce_seg = empresa.debounce_segundos or 8

        if texto:
            _buffers_texto.setdefault((empresa.id, sessao), []).append(texto)
            _agendar_debounce(empresa.id, sessao, jid_real, debounce_seg)
            return {"status": "enfileirado_texto", "empresa_id": empresa.id}

        if "audioMessage" in msg:
            if not ws.loja_esta_aberta(empresa) and empresa.modo_fora_horario == "aviso_fixo":
                _buffers_texto.setdefault((empresa.id, sessao), []).append("[áudio fora do horário]")
                _agendar_debounce(empresa.id, sessao, jid_real, debounce_seg)
                return {"status": "enfileirado_fora_horario"}

            asyncio.create_task(
                _transcrever_e_enfileirar_audio(
                    empresa.id, jid_real, sessao, key, msg["audioMessage"], debounce_seg
                )
            )
            return {"status": "transcrevendo_audio", "empresa_id": empresa.id}

        if "imageMessage" in msg or "videoMessage" in msg:
            eh_imagem = "imageMessage" in msg
            chave_midia = "foto" if eh_imagem else "video"
            conteudo = msg["imageMessage"] if eh_imagem else msg["videoMessage"]
            legenda = (conteudo.get("caption") or "").strip()

            contagem = _buffers_midia.setdefault((empresa.id, sessao), {})
            contagem[chave_midia] = contagem.get(chave_midia, 0) + 1
            if legenda:
                _buffers_texto.setdefault((empresa.id, sessao), []).append(legenda)

            _agendar_debounce(empresa.id, sessao, jid_real, debounce_seg)
            return {"status": "enfileirado_midia", "empresa_id": empresa.id}

        return {"status": "sem_conteudo_suportado"}
    except Exception as erro:
        print(f"[ERRO WEBHOOK EVOLUTION]: {erro}")
        return {"status": "erro"}
