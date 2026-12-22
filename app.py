import hmac
import os
from pathlib import Path

import httpx
import streamlit as st
from dotenv import load_dotenv

from criar_db import criar_db
from ferramentas import recarregar_db
from motor import (
    limpar_historico,
    obter_prompt,
    prompt_personalizado_ativo,
    responder,
    restaurar_prompt_padrao,
    salvar_prompt,
)

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
PASTA_BASE = BASE_DIR / "base"
API_URL = os.getenv("API_URL", "http://localhost:8000").rstrip("/")
ADMIN_SENHA = os.getenv("ADMIN_SENHA", "").strip()
SESSAO_STREAMLIT = "painel_streamlit"


def _admin_liberado() -> bool:
    return bool(ADMIN_SENHA) and st.session_state.get("admin_autenticado", False)


def _renderizar_login_admin(chave_form: str, mensagem: str):
    """Exibe o formulário de desbloqueio com comparação segura de senha."""
    if not ADMIN_SENHA:
        st.warning(
            "Defina `ADMIN_SENHA` no arquivo `.env` e reinicie o painel para liberar edições."
        )
        return

    st.info(mensagem)
    with st.form(key=chave_form):
        senha_digitada = st.text_input("Senha de administrador", type="password")
        confirmar = st.form_submit_button("🔓 Desbloquear", use_container_width=True)

    if confirmar:
        if hmac.compare_digest(senha_digitada.strip(), ADMIN_SENHA):
            st.session_state["admin_autenticado"] = True
            st.session_state["admin_senha"] = senha_digitada.strip()
            st.rerun()
        else:
            st.error("Senha incorreta.")


def _sincronizar_api(rota: str, payload: dict | None = None) -> tuple[bool, str]:
    """Notifica o backend FastAPI (se estiver rodando) enviando a chave administrativa."""
    headers = {}
    senha_ativa = st.session_state.get("admin_senha") or ADMIN_SENHA
    if senha_ativa:
        headers["X-Admin-Key"] = senha_ativa

    try:
        resp = httpx.post(f"{API_URL}{rota}", json=payload, headers=headers, timeout=5)
        if resp.status_code == 401:
            return False, "senha_invalida"
        return resp.status_code < 400, "ok"
    except Exception:
        return False, "offline"


def _formatar_passos(passos: list[dict]) -> list[str]:
    linhas = []
    for passo in passos:
        previa = str(passo.get("retorno", "")).replace("\n", " ")[:160]
        linhas.append(
            f"**Ferramenta:** `{passo.get('ferramenta')}`  \n"
            f"**Entrada:** `{passo.get('entrada')}`  \n"
            f"**Retorno:** {previa}..."
        )
    return linhas


# --- BLOCO 1: CONFIGURAÇÃO DA PÁGINA E MEMÓRIA VISUAL ---
st.set_page_config(page_title="Agente Universal RAG", page_icon="🤖", layout="centered")

if "mensagens" not in st.session_state:
    st.session_state.mensagens = []


# --- BLOCO 2: BARRA LATERAL (NAVEGAÇÃO + ÁREA PROTEGIDA DE PDFs) ---
with st.sidebar:
    st.header("🧭 Navegação")
    pagina = st.radio(
        "Escolha a tela",
        ["💬 Chat de Teste", "⚙️ Personalidade (Prompt)"],
        label_visibility="collapsed",
    )

    st.divider()
    st.header("📄 Base de Conhecimento")

    if _admin_liberado():
        st.write("Arraste os PDFs de qualquer empresa e clique no botão para atualizar o agente.")

        arquivos_enviados = st.file_uploader(
            "Escolha os arquivos PDF",
            type=["pdf"],
            accept_multiple_files=True,
        )

        substituir_antigos = st.checkbox(
            "Apagar PDFs antigos ao atualizar",
            value=True,
            help="Deixe marcado ao trocar de empresa para não misturar assuntos.",
        )

        if st.button("🔄 Atualizar Base", use_container_width=True, type="primary"):
            if not arquivos_enviados:
                st.warning("Arraste pelo menos um PDF antes de clicar em atualizar.")
            else:
                PASTA_BASE.mkdir(exist_ok=True)

                if substituir_antigos:
                    for pdf_antigo in PASTA_BASE.glob("*.pdf"):
                        pdf_antigo.unlink()

                for arquivo in arquivos_enviados:
                    destino = PASTA_BASE / arquivo.name
                    destino.write_bytes(arquivo.getbuffer())

                with st.spinner("Lendo PDFs e montando o banco vetorial..."):
                    recarregar_db()
                    criar_db()
                    recarregar_db()
                    limpar_historico(SESSAO_STREAMLIT)
                    api_ok, motivo = _sincronizar_api("/admin/recarregar")

                st.session_state.mensagens = []
                if api_ok:
                    st.success("Base atualizada no painel e sincronizada com o WhatsApp!")
                elif motivo == "senha_invalida":
                    st.warning(
                        "Base atualizada localmente, mas a API recusou a senha (reinicie o uvicorn se alterou o .env)."
                    )
                else:
                    st.success("Base atualizada localmente! (API do WhatsApp está offline no momento.)")

        st.divider()
        if st.button("🔒 Bloquear edição", use_container_width=True):
            st.session_state["admin_autenticado"] = False
            st.session_state.pop("admin_senha", None)
            st.rerun()
    else:
        _renderizar_login_admin(
            chave_form="form_login_sidebar",
            mensagem="Área protegida. Digite a senha para atualizar PDFs ou editar o prompt.",
        )

    st.divider()
    st.subheader("PDFs carregados agora:")
    pdfs_atuais = sorted(PASTA_BASE.glob("*.pdf")) if PASTA_BASE.exists() else []
    if pdfs_atuais:
        for pdf in pdfs_atuais:
            st.caption(f"• {pdf.name}")
    else:
        st.caption("Nenhum PDF na pasta base/.")

    st.divider()
    if st.button("🗑️ Limpar conversa", use_container_width=True):
        st.session_state.mensagens = []
        limpar_historico(SESSAO_STREAMLIT)
        st.rerun()


# --- TELA 1: CHAT DE TESTE ---
if pagina == "💬 Chat de Teste":
    st.title("🤖 Agente Universal")
    st.caption("Usa o mesmo motor, prompt editável e ferramentas do atendimento no WhatsApp.")

    for msg in st.session_state.mensagens:
        with st.chat_message(msg["role"]):
            if msg.get("passos"):
                with st.expander("🔍 Ver bastidores (ferramentas usadas)"):
                    for passo in msg["passos"]:
                        st.markdown(passo)
            st.markdown(msg["content"])
            if msg.get("transbordo"):
                tb = msg["transbordo"]
                st.info(
                    f"🔔 **Transbordo acionado (o que chegaria ao vendedor):**  \n"
                    f"**Cliente:** {tb.get('nome_cliente', 'Não informado')}  \n"
                    f"**Motivo:** {tb.get('motivo', '')}  \n"
                    f"**Resumo:**\n{tb.get('resumo', '')}"
                )

    if pergunta := st.chat_input("Digite sua pergunta sobre o documento..."):
        st.session_state.mensagens.append({"role": "user", "content": pergunta})
        with st.chat_message("user"):
            st.markdown(pergunta)

        with st.chat_message("assistant"):
            with st.spinner("Consultando documentos..."):
                resultado = responder(session_id=SESSAO_STREAMLIT, pergunta=pergunta)

            passos_formatados = _formatar_passos(resultado.get("passos", []))
            resposta_final = resultado.get("resposta", "")
            transbordo = resultado.get("transbordo")

            if passos_formatados:
                with st.expander("🔍 Ver bastidores (ferramentas usadas)"):
                    for passo in passos_formatados:
                        st.markdown(passo)

            st.markdown(resposta_final)

            if transbordo:
                st.info(
                    f"🔔 **Transbordo acionado (o que chegaria ao vendedor):**  \n"
                    f"**Cliente:** {transbordo.get('nome_cliente', 'Não informado')}  \n"
                    f"**Motivo:** {transbordo.get('motivo', '')}  \n"
                    f"**Resumo:**\n{transbordo.get('resumo', '')}"
                )

        st.session_state.mensagens.append(
            {
                "role": "assistant",
                "content": resposta_final,
                "passos": passos_formatados,
                "transbordo": transbordo,
            }
        )


# --- TELA 2: EDITOR DE PROMPT (PROTEGIDO POR SENHA) ---
else:
    st.title("⚙️ Personalidade e Regras do Agente")

    if not _admin_liberado():
        _renderizar_login_admin(
            chave_form="form_login_prompt",
            mensagem="Digite a senha de administrador para visualizar e editar o prompt do agente.",
        )
    else:
        st.caption(
            "Edite o tom de voz, regras comerciais e exemplos para qualquer empresa. "
            "Mantenha os nomes das ferramentas ('buscar_base_conhecimento', 'calculadora' e "
            "'solicitar_atendimento_humano') para preservar as automações."
        )

        if "_prompt_para_carregar" in st.session_state:
            st.session_state["editor_prompt"] = st.session_state.pop("_prompt_para_carregar")

        if "editor_prompt" not in st.session_state:
            st.session_state["editor_prompt"] = obter_prompt()

        feedback = st.session_state.pop("_feedback_prompt", None)
        if feedback:
            tipo_fb, texto_fb = feedback
            if tipo_fb == "warning":
                st.warning(texto_fb)
            else:
                st.success(texto_fb)

        origem = (
            "Personalizado (`dados/prompt.txt`)"
            if prompt_personalizado_ativo()
            else "Padrão do sistema"
        )
        st.info(f"Prompt ativo no momento: **{origem}**")

        texto_editado = st.text_area(
            "System Prompt",
            key="editor_prompt",
            height=440,
        )

        limpar_mem = st.checkbox(
            "Limpar histórico das conversas ativas ao salvar (recomendado para aplicar imediatamente)",
            value=True,
        )

        col1, col2, col3 = st.columns([2, 2, 1])

        with col1:
            if st.button("💾 Salvar prompt", type="primary", use_container_width=True):
                try:
                    salvar_prompt(texto_editado)
                    if limpar_mem:
                        limpar_historico()
                        st.session_state.mensagens = []
                    api_ok, motivo = _sincronizar_api(
                        "/admin/prompt",
                        {"prompt": texto_editado, "limpar_memorias": limpar_mem},
                    )
                    if api_ok:
                        st.session_state["_feedback_prompt"] = (
                            "success",
                            "Prompt salvo e já sincronizado com o WhatsApp!",
                        )
                    elif motivo == "senha_invalida":
                        st.session_state["_feedback_prompt"] = (
                            "warning",
                            "Prompt salvo em dados/prompt.txt, mas a API recusou a senha (reinicie o uvicorn se alterou o .env).",
                        )
                    else:
                        st.session_state["_feedback_prompt"] = (
                            "success",
                            "Prompt salvo em dados/prompt.txt! (API do WhatsApp está offline; aplicará ao iniciar.)",
                        )
                    st.rerun()
                except ValueError as erro:
                    st.error(str(erro))

        with col2:
            if st.button("↩️ Restaurar padrão", use_container_width=True):
                padrao = restaurar_prompt_padrao()
                limpar_historico()
                st.session_state.mensagens = []
                _sincronizar_api("/admin/prompt/restaurar")
                st.session_state["_prompt_para_carregar"] = padrao
                st.session_state["_feedback_prompt"] = (
                    "success",
                    "Prompt restaurado para o padrão do sistema.",
                )
                st.rerun()

        with col3:
            if st.button("🔄 Recarregar", use_container_width=True):
                st.session_state["_prompt_para_carregar"] = obter_prompt()
                st.rerun()