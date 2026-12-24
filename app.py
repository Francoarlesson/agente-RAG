import base64
import os
from urllib.parse import quote

import requests
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

API_URL = os.getenv("API_URL", "http://localhost:8000").rstrip("/")

st.set_page_config(
    page_title="Agente RAG WhatsApp — Painel SaaS",
    page_icon="🤖",
    layout="wide",
)
from ui_theme import aplicar_tema_saas
aplicar_tema_saas()


# =========================================================
# CLIENTE HTTP AUTENTICADO (JWT)
# =========================================================
def _headers() -> dict:
    token = st.session_state.get("jwt_token", "")
    return {"Authorization": f"Bearer {token}"} if token else {}


def api_request(
    method: str,
    path: str,
    *,
    params: dict | None = None,
    json_body: dict | None = None,
    files: dict | None = None,
    timeout: int = 120,
) -> tuple[bool, dict | str]:
    url = f"{API_URL}{path}"
    try:
        resp = requests.request(
            method=method,
            url=url,
            headers=_headers(),
            params=params,
            json=json_body,
            files=files,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        return False, f"Falha ao conectar na API ({API_URL}): {exc}"

    if resp.status_code == 401:
        st.session_state.pop("jwt_token", None)
        st.session_state.pop("usuario", None)
        return False, "Sessão expirada ou credenciais inválidas. Faça login novamente."

    try:
        dados = resp.json()
    except ValueError:
        dados = {"detail": resp.text}

    if not resp.ok:
        detalhe = dados.get("detail") if isinstance(dados, dict) else str(dados)
        return False, str(detalhe or f"Erro HTTP {resp.status_code}")

    return True, dados


def _extrair_base64_qr(dados: dict) -> str:
    if not isinstance(dados, dict):
        return ""
    candidatos = [
        dados.get("base64"),
        (dados.get("qrcode") or {}).get("base64") if isinstance(dados.get("qrcode"), dict) else None,
        (dados.get("dados") or {}).get("base64") if isinstance(dados.get("dados"), dict) else None,
        ((dados.get("dados") or {}).get("qrcode") or {}).get("base64")
        if isinstance((dados.get("dados") or {}).get("qrcode"), dict)
        else None,
    ]
    for item in candidatos:
        if isinstance(item, str) and item.strip():
            return item.strip()
    return ""


# =========================================================
# TELA DE LOGIN
# =========================================================
def render_login() -> None:
    col_esq, col_centro, col_dir = st.columns([1, 1.2, 1])
    with col_centro:
        st.title("🤖 Agente RAG SaaS")
        st.caption("Acesse o painel com o seu e-mail e senha cadastrados.")

        with st.form("form_login"):
            email = st.text_input("E-mail", placeholder="admin@ermelinda.com")
            senha = st.text_input("Senha", type="password")
            entrar = st.form_submit_button("Entrar", type="primary")

        if entrar:
            if not email.strip() or not senha:
                st.warning("Preencha e-mail e senha.")
                return
            ok, dados = api_request(
                "POST",
                "/auth/login",
                json_body={"email": email.strip(), "senha": senha},
                timeout=15,
            )
            if not ok:
                st.error(dados)
                return

            st.session_state["jwt_token"] = dados["access_token"]
            st.session_state["usuario"] = dados["usuario"]
            st.session_state.pop("mensagens_chat", None)
            st.rerun()


# =========================================================
# ABAS DO PAINEL
# =========================================================
def render_aba_chat(empresa_id: int) -> None:
    st.subheader("💬 Chat de Teste (RAG Isolado)")

    chave_hist = f"mensagens_chat_{empresa_id}"
    mensagens = st.session_state.setdefault(chave_hist, [])

    col1, col2, col3 = st.columns([2, 1.5, 1])
    with col1:
        telefone_teste = st.text_input(
            "ID / Telefone da sessão de teste",
            value=st.session_state.get("tel_teste", "teste_painel"),
            key=f"input_tel_teste_{empresa_id}",
        )
        st.session_state["tel_teste"] = telefone_teste.strip() or "teste_painel"
    with col2:
        notificar = st.checkbox(
            "Testar envio real de transbordo à equipe",
            value=False,
            key=f"chk_notificar_{empresa_id}",
        )
    with col3:
        st.write("")
        if st.button("🧹 Limpar conversa", key=f"btn_limpar_{empresa_id}"):
            api_request(
                "DELETE",
                f"/empresa/chat/{quote(st.session_state['tel_teste'], safe='')}",
                params={"empresa_id": empresa_id},
            )
            st.session_state[chave_hist] = []
            st.rerun()

    container_mensagens = st.container()
    with container_mensagens:
        for msg in mensagens:
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])
                if msg.get("meta"):
                    with st.expander("Detalhes técnicos (ferramentas e tokens)"):
                        st.json(msg["meta"])

    pergunta = st.chat_input(
        "Digite uma mensagem como se fosse um cliente no WhatsApp...",
        key=f"chat_input_{empresa_id}",
    )
    if pergunta:
        mensagens.append({"role": "user", "content": pergunta})
        with container_mensagens:
            with st.chat_message("user"):
                st.markdown(pergunta)

            with st.chat_message("assistant"):
                with st.spinner("Consultando base e gerando resposta..."):
                    ok, dados = api_request(
                        "POST",
                        "/empresa/chat",
                        params={
                            "empresa_id": empresa_id,
                            "notificar_equipe": str(notificar).lower(),
                        },
                        json_body={
                            "telefone": st.session_state["tel_teste"],
                            "mensagem": pergunta,
                        },
                    )
                if not ok:
                    st.error(dados)
                    return

                resposta = dados.get("resposta", "")
                meta = {
                    "passos": dados.get("passos", []),
                    "transbordo": dados.get("transbordo"),
                    "uso": dados.get("uso"),
                }
                mensagens.append({"role": "assistant", "content": resposta, "meta": meta})
        st.rerun()


def render_aba_documentos(empresa_id: int) -> None:
    st.subheader("📄 Base de Conhecimento (PDFs da Empresa)")

    col_up, col_acao = st.columns([2, 1])
    with col_up:
        arquivo = st.file_uploader("Enviar novo PDF para esta empresa", type=["pdf"])
        limpar_hist = st.checkbox("Limpar históricos do WhatsApp após indexar", value=True)
        if st.button("📤 Enviar e indexar PDF", type="primary", disabled=arquivo is None):
            with st.spinner("Enviando e vetorizando PDF no ChromaDB..."):
                ok, dados = api_request(
                    "POST",
                    "/empresa/documentos",
                    params={
                        "empresa_id": empresa_id,
                        "limpar_historicos": str(limpar_hist).lower(),
                    },
                    files={"arquivo": (arquivo.name, arquivo.getvalue(), "application/pdf")},
                    timeout=300,
                )
            if ok:
                st.success(f"PDF '{arquivo.name}' indexado com sucesso! Resumo: {dados.get('resumo')}")
                st.rerun()
            else:
                st.error(dados)

    with col_acao:
        st.write("")
        st.write("")
        if st.button("🔄 Reindexar toda a base desta empresa"):
            with st.spinner("Reindexando PDFs da empresa..."):
                ok, dados = api_request(
                    "POST",
                    "/empresa/recarregar",
                    params={"empresa_id": empresa_id, "reindexar": "true"},
                    timeout=300,
                )
            if ok:
                st.success(f"Base reindexada: {dados.get('resumo')}")
                st.rerun()
            else:
                st.error(dados)

    st.divider()
    ok, dados = api_request("GET", "/empresa/documentos", params={"empresa_id": empresa_id})
    if not ok:
        st.error(dados)
        return

    docs = dados.get("documentos", [])
    if not docs:
        st.info("Nenhum PDF cadastrado para esta empresa ainda.")
        return

    for doc in docs:
        c1, c2, c3, c4 = st.columns([4, 1.2, 1.2, 1])
        c1.write(f"**{doc['nome_arquivo']}**")
        c2.write(f"{doc['total_chunks']} chunks")
        c3.write(doc["status"])
        if c4.button("🗑️ Excluir", key=f"del_doc_{empresa_id}_{doc['id']}"):
            with st.spinner("Removendo e atualizando base vetorial..."):
                ok_del, resp_del = api_request(
                    "DELETE",
                    f"/empresa/documentos/{quote(doc['nome_arquivo'], safe='')}",
                    params={"empresa_id": empresa_id},
                    timeout=300,
                )
            if ok_del:
                st.success(f"Arquivo '{doc['nome_arquivo']}' removido.")
                st.rerun()
            else:
                st.error(resp_del)


def render_aba_config(empresa_id: int) -> None:
    st.subheader("⚙️ Personalidade (Prompt) e Regras de Atendimento")

    ok, cfg = api_request("GET", "/empresa/config", params={"empresa_id": empresa_id})
    if not ok:
        st.error(cfg)
        return

    with st.form(f"form_config_{empresa_id}"):
        prompt = st.text_area(
            "Prompt do Sistema",
            value=cfg.get("prompt_sistema", ""),
            height=300,
        )

        st.markdown("**Transbordo e Comportamento**")
        c1, c2, c3, c4 = st.columns(4)
        destino_equipe = c1.text_input("WhatsApp da Equipe (transbordo)", value=cfg.get("destino_equipe") or "")
        pausar_apos = c2.checkbox("Pausar após transbordo", value=bool(cfg.get("pausar_apos_transbordo", True)))
        pausa_horas = c3.number_input("Pausa humana (horas)", min_value=1, max_value=720, value=int(cfg.get("pausa_humana_horas") or 48))
        debounce_seg = c4.number_input("Debounce (segundos)", min_value=1, max_value=60, value=int(cfg.get("debounce_segundos") or 8))

        st.markdown("**Horário de Funcionamento**")
        h1, h2, h3 = st.columns(3)
        horario_ativo = h1.checkbox("Ativar controle de horário", value=bool(cfg.get("horario_ativo", False)))
        modos = ["atender_com_aviso", "aviso_fixo"]
        modo_atual = cfg.get("modo_fora_horario") or "atender_com_aviso"
        modo_fora = h2.selectbox(
            "Modo fora do horário",
            options=modos,
            index=modos.index(modo_atual) if modo_atual in modos else 0,
        )
        cooldown_h = h3.number_input(
            "Cooldown aviso fechado (h)",
            min_value=1,
            max_value=72,
            value=int(cfg.get("cooldown_aviso_fechado_horas") or 6),
        )

        d1, d2, d3 = st.columns(3)
        h_semana = d1.text_input("Segunda a Sexta", value=cfg.get("horario_semana") or "")
        h_sabado = d2.text_input("Sábado", value=cfg.get("horario_sabado") or "")
        h_domingo = d3.text_input("Domingo (vazio = fechado)", value=cfg.get("horario_domingo") or "")
        desc_horario = st.text_input("Texto descritivo do horário", value=cfg.get("descricao_horario") or "")

        st.markdown("**Modo Teste**")
        t1, t2 = st.columns([1, 3])
        modo_teste = t1.checkbox("Ativar Modo Teste", value=bool(cfg.get("modo_teste", False)))
        numeros_teste = t2.text_input(
            "Números autorizados no Modo Teste (separados por vírgula)",
            value=cfg.get("numeros_teste") or "",
        )

        limpar_hist = st.checkbox("Limpar históricos de conversa desta empresa ao salvar", value=True)
        salvar = st.form_submit_button("💾 Salvar configurações", type="primary")

    if salvar:
        payload = {
            "prompt_sistema": prompt,
            "destino_equipe": destino_equipe.strip(),
            "pausar_apos_transbordo": pausar_apos,
            "pausa_humana_horas": int(pausa_horas),
            "debounce_segundos": int(debounce_seg),
            "horario_ativo": horario_ativo,
            "modo_fora_horario": modo_fora,
            "cooldown_aviso_fechado_horas": int(cooldown_h),
            "horario_semana": h_semana.strip(),
            "horario_sabado": h_sabado.strip(),
            "horario_domingo": h_domingo.strip(),
            "descricao_horario": desc_horario.strip(),
            "modo_teste": modo_teste,
            "numeros_teste": numeros_teste.strip(),
            "limpar_historicos": limpar_hist,
        }
        ok_save, resp_save = api_request(
            "PUT",
            "/empresa/config",
            params={"empresa_id": empresa_id},
            json_body=payload,
        )
        if ok_save:
            st.success("Configurações salvas e aplicadas imediatamente no WhatsApp!")
            st.rerun()
        else:
            st.error(resp_save)

    if st.button("↩️ Restaurar prompt padrão de fábrica"):
        ok_rest, resp_rest = api_request(
            "POST",
            "/empresa/prompt/restaurar",
            params={"empresa_id": empresa_id},
        )
        if ok_rest:
            st.success("Prompt restaurado para o padrão.")
            st.rerun()
        else:
            st.error(resp_rest)


def render_aba_pausas(empresa_id: int) -> None:
    st.subheader("⏸️ Pausas Humanas e Atendimentos")

    ok, dados = api_request("GET", "/empresa/pausados", params={"empresa_id": empresa_id})
    if not ok:
        st.error(dados)
        return

    m1, m2, m3 = st.columns(3)
    m1.metric("Loja agora", "ABERTA" if dados.get("loja_aberta") else "FECHADA")
    m2.metric("Pausas temporárias", len(dados.get("pausados_temporarios_horas_restantes", {})))
    m3.metric("Pausas permanentes", len(dados.get("pausados_permanentes", [])))

    with st.form(f"form_pausar_{empresa_id}"):
        c1, c2, c3 = st.columns([2, 1, 1])
        tel = c1.text_input("Número para pausar (com DDD)", placeholder="31999990000")
        perm = c2.checkbox("Permanente")
        pausar_btn = c3.form_submit_button("⏸️ Pausar número")

    if pausar_btn and tel.strip():
        ok_p, resp_p = api_request(
            "POST",
            f"/empresa/pausar/{quote(tel.strip(), safe='')}",
            params={"empresa_id": empresa_id, "permanente": str(perm).lower()},
        )
        if ok_p:
            st.success(f"Bot pausado para {resp_p.get('telefone')}.")
            st.rerun()
        else:
            st.error(resp_p)

    col_temp, col_perm = st.columns(2)
    with col_temp:
        st.markdown("**Pausas temporárias**")
        temp = dados.get("pausados_temporarios_horas_restantes", {})
        if not temp:
            st.caption("Nenhum número em pausa temporária.")
        for numero, horas in temp.items():
            a, b = st.columns([3, 1])
            a.write(f"`{numero}` — {horas}h restantes")
            if b.button("▶️ Reativar", key=f"reat_t_{empresa_id}_{numero}"):
                api_request("POST", f"/empresa/reativar/{numero}", params={"empresa_id": empresa_id})
                st.rerun()

    with col_perm:
        st.markdown("**Pausas permanentes**")
        perm_lista = dados.get("pausados_permanentes", [])
        if not perm_lista:
            st.caption("Nenhum número em pausa permanente.")
        for numero in perm_lista:
            a, b = st.columns([3, 1])
            a.write(f"`{numero}`")
            if b.button("▶️ Reativar", key=f"reat_p_{empresa_id}_{numero}"):
                api_request("POST", f"/empresa/reativar/{numero}", params={"empresa_id": empresa_id})
                st.rerun()

    st.divider()
    st.markdown("**Histórico de Transbordos / Atendimentos**")
    ok_at, dados_at = api_request("GET", "/empresa/atendimentos", params={"empresa_id": empresa_id})
    if ok_at:
        atendimentos = dados_at.get("atendimentos", [])
        if not atendimentos:
            st.caption("Nenhum transbordo registrado ainda para esta empresa.")
        else:
            st.dataframe(atendimentos, hide_index=True)


def render_aba_whatsapp(empresa_id: int) -> None:
    st.subheader("📱 Conexão WhatsApp (Evolution API)")

    estado_atual = ""
    ok, status_data = api_request("GET", "/empresa/whatsapp/status", params={"empresa_id": empresa_id})
    if ok:
        inst = status_data.get("instance", "-")
        if status_data.get("erro"):
            st.warning(f"Instância `{inst}` ainda não criada ou desconectada: {status_data['erro']}")
        else:
            estado_atual = str(
                ((status_data.get("dados") or {}).get("instance") or {}).get("state") or ""
            ).lower()
            if estado_atual == "open":
                st.success(f"Instância **{inst}** conectada (`open`). Para vincular outro número, use **Trocar número**.")
            else:
                st.info(f"Instância: **{inst}** | Estado atual: **{estado_atual or 'desconectado'}**")
    else:
        st.error(status_data)

    c1, c2, c3, c4 = st.columns(4)
    qr_b64 = ""

    if c1.button("➕ Criar instância", key=f"btn_criar_ev_{empresa_id}"):
        with st.spinner("Criando instância e configurando webhook..."):
            ok_c, resp_c = api_request("POST", "/empresa/whatsapp/criar", params={"empresa_id": empresa_id})
        if ok_c:
            st.success("Instância criada e webhook configurado!")
            qr_b64 = _extrair_base64_qr(resp_c)
        else:
            st.error(resp_c)

    if c2.button("📷 Gerar / Atualizar QR", type="primary", key=f"btn_qr_ev_{empresa_id}"):
        with st.spinner("Solicitando QR Code..."):
            ok_q, resp_q = api_request("GET", "/empresa/whatsapp/qrcode", params={"empresa_id": empresa_id})
        if ok_q:
            qr_b64 = _extrair_base64_qr(resp_q)
            if not qr_b64:
                estado_qr = (((resp_q.get("dados") or {}).get("instance") or {}).get("state") or "")
                if str(estado_qr).lower() == "open":
                    st.info("Este WhatsApp já está conectado (`open`). Clique em **Trocar número** para gerar um novo QR Code.")
                else:
                    st.warning("QR Code ainda não disponível. Tente clicar em **Trocar número** para reiniciar a instância.")
        else:
            st.error(resp_q)

    if c3.button("🔄 Trocar número", key=f"btn_trocar_ev_{empresa_id}"):
        with st.spinner("Removendo sessão antiga, recriando instância e gerando novo QR Code..."):
            ok_t, resp_t = api_request(
                "POST",
                "/empresa/whatsapp/trocar-numero",
                params={"empresa_id": empresa_id},
                timeout=45,
            )
        if ok_t:
            qr_b64 = _extrair_base64_qr(resp_t)
            st.success("Sessão antiga limpa! Escaneie o novo QR Code abaixo com o outro número.")
            if not qr_b64:
                st.info("Instância recriada. Clique em **📷 Gerar / Atualizar QR** se a imagem não aparecer abaixo.")
        else:
            st.error(resp_t)

    if c4.button("🔗 Atualizar Webhook", key=f"btn_hook_ev_{empresa_id}"):
        with st.spinner("Aplicando webhook na Evolution API..."):
            ok_w, resp_w = api_request("POST", "/empresa/whatsapp/webhook", params={"empresa_id": empresa_id})
        if ok_w:
            st.success("Webhook atualizado com sucesso!")
        else:
            st.error(resp_w)

    if st.button("🔌 Apenas desconectar WhatsApp", key=f"btn_desc_ev_{empresa_id}"):
        with st.spinner("Encerrando sessão..."):
            ok_d, resp_d = api_request("POST", "/empresa/whatsapp/desconectar", params={"empresa_id": empresa_id})
        if ok_d:
            st.success("Sessão encerrada com sucesso.")
            st.rerun()
        else:
            st.error(resp_d)

    if qr_b64:
        puro = qr_b64.split(",", 1)[1] if "," in qr_b64 else qr_b64
        try:
            st.image(
                base64.b64decode(puro),
                caption="Abra o novo WhatsApp → Aparelhos conectados → Conectar aparelho",
                width=320,
            )
        except Exception as exc:
            st.error(f"Não foi possível renderizar o QR Code: {exc}")


def render_aba_superadmin(empresas: list[dict]) -> None:
    st.subheader("🏢 Gestão de Empresas & Consumo (Super Admin)")

    total_reqs = sum(e.get("consumo", {}).get("requisicoes", 0) for e in empresas)
    total_usd = sum(e.get("consumo", {}).get("custo_estimado_usd", 0.0) for e in empresas)
    m1, m2, m3 = st.columns(3)
    m1.metric("Empresas cadastradas", len(empresas))
    m2.metric("Interações IA (total)", total_reqs)
    m3.metric("Custo estimado (USD)", f"${total_usd:.6f}")

    st.markdown("**Clientes cadastrados**")
    for emp in empresas:
        cons = emp.get("consumo", {})
        c1, c2, c3, c4, c5 = st.columns([2.5, 1.5, 1.8, 1.5, 1.2])
        c1.write(f"**#{emp['id']} {emp['nome']}** (`{emp['slug']}`)")
        c2.write(f"Instância: `{emp['evolution_instance']}`")
        c3.write(f"Reqs: {cons.get('requisicoes', 0)} / {emp['limite_mensagens_mes']}")
        c4.write(f"Custo: ${cons.get('custo_estimado_usd', 0):.6f}")
        novo_status = not emp["ativo"]
        rotulo = "🟢 Ativa" if emp["ativo"] else "🔴 Suspensa"
        if c5.button(rotulo, key=f"toggle_emp_{emp['id']}"):
            ok_t, resp_t = api_request(
                "PATCH",
                f"/admin/empresas/{emp['id']}",
                json_body={"ativo": novo_status},
            )
            if ok_t:
                st.rerun()
            else:
                st.error(resp_t)

    st.divider()
    col_emp, col_usr = st.columns(2)

    with col_emp:
        st.markdown("**➕ Cadastrar Nova Empresa**")
        with st.form("form_nova_empresa"):
            nome = st.text_input("Nome da empresa", placeholder="Barbearia Modelo")
            slug = st.text_input("Slug (sem espaços)", placeholder="barbearia-modelo")
            instancia = st.text_input("Instância Evolution", placeholder="barbearia-modelo")
            destino = st.text_input("WhatsApp da equipe (opcional)", placeholder="31999990000")
            limite = st.number_input("Limite de interações/mês", min_value=50, max_value=100000, value=1000)
            criar_ev = st.checkbox("Criar instância na Evolution API automaticamente", value=False)
            st.caption("Login inicial do cliente (opcional)")
            adm_nome = st.text_input("Nome do responsável", placeholder="Carlos")
            adm_email = st.text_input("E-mail de acesso do cliente", placeholder="carlos@barbearia.com")
            adm_senha = st.text_input("Senha inicial do cliente", type="password")
            enviar_emp = st.form_submit_button("Cadastrar Empresa", type="primary")

        if enviar_emp:
            if not nome.strip() or not slug.strip() or not instancia.strip():
                st.warning("Preencha nome, slug e instância Evolution.")
            else:
                ok_e, resp_e = api_request(
                    "POST",
                    "/admin/empresas",
                    json_body={
                        "nome": nome.strip(),
                        "slug": slug.strip(),
                        "evolution_instance": instancia.strip(),
                        "destino_equipe": destino.strip() or None,
                        "limite_mensagens_mes": int(limite),
                        "criar_instancia_evolution": criar_ev,
                        "admin_nome": adm_nome.strip() or None,
                        "admin_email": adm_email.strip() or None,
                        "admin_senha": adm_senha or None,
                    },
                )
                if ok_e:
                    st.success(f"Empresa '{nome}' cadastrada com sucesso!")
                    st.rerun()
                else:
                    st.error(resp_e)

    with col_usr:
        st.markdown("**👤 Adicionar Usuário a uma Empresa**")
        with st.form("form_novo_usuario"):
            opcoes_emp = {f"#{e['id']} - {e['nome']}": e["id"] for e in empresas}
            emp_escolhida = st.selectbox("Empresa", options=list(opcoes_emp.keys())) if opcoes_emp else None
            u_nome = st.text_input("Nome do usuário")
            u_email = st.text_input("E-mail do usuário")
            u_senha = st.text_input("Senha", type="password")
            u_papel = st.selectbox("Papel", options=["cliente", "superadmin"])
            enviar_u = st.form_submit_button("Criar Usuário")

        if enviar_u:
            if not u_nome.strip() or not u_email.strip() or not u_senha:
                st.warning("Preencha nome, e-mail e senha.")
            else:
                ok_u, resp_u = api_request(
                    "POST",
                    "/admin/usuarios",
                    json_body={
                        "empresa_id": opcoes_emp[emp_escolhida] if (u_papel == "cliente" and emp_escolhida) else None,
                        "nome": u_nome.strip(),
                        "email": u_email.strip(),
                        "senha": u_senha,
                        "papel": u_papel,
                    },
                )
                if ok_u:
                    st.success(f"Usuário '{u_email}' criado!")
                else:
                    st.error(resp_u)


    st.divider()
    with st.expander("🗑️ Zona de Perigo — Excluir Empresa"):
        if not empresas:
            st.caption("Nenhuma empresa cadastrada.")
        else:
            st.warning(
                "A exclusão é permanente e apaga a empresa, todos os usuários vinculados, "
                "PDFs, base vetorial no ChromaDB, histórico no Redis, atendimentos e métricas."
            )
            mapa_del = {f"#{e['id']} — {e['nome']} ({e['slug']})": e for e in empresas}
            alvo_label = st.selectbox(
                "Selecione a empresa para excluir",
                options=list(mapa_del.keys()),
                key="sel_excluir_empresa",
            )
            alvo_emp = mapa_del[alvo_label]
            slug_esperado = alvo_emp["slug"]

            del_evolution = st.checkbox(
                f"Também deletar a instância '{alvo_emp['evolution_instance']}' na Evolution API",
                value=False,
                key=f"chk_del_ev_{alvo_emp['id']}",
            )
            confirmacao = st.text_input(
                f"Para confirmar, digite exatamente o slug `{slug_esperado}` e aperte Enter:",
                key=f"txt_confirma_del_{alvo_emp['id']}",
                placeholder=slug_esperado,
            )

            pode_excluir = confirmacao.strip() == slug_esperado
            if st.button(
                "🗑️ Excluir empresa permanentemente",
                type="primary",
                disabled=not pode_excluir,
                key=f"btn_excluir_emp_{alvo_emp['id']}",
            ):
                with st.spinner("Excluindo empresa e limpando dados isolados..."):
                    ok_del, resp_del = api_request(
                        "DELETE",
                        f"/admin/empresas/{alvo_emp['id']}",
                        params={"deletar_instancia_evolution": str(del_evolution).lower()},
                    )
                if ok_del:
                    st.session_state.pop(f"mensagens_chat_{alvo_emp['id']}", None)
                    st.success(f"Empresa '{alvo_emp['nome']}' excluída com sucesso!")
                    st.rerun()
                else:
                    st.error(resp_del)


# =========================================================
# FLUXO PRINCIPAL
# =========================================================
def main() -> None:
    if not st.session_state.get("jwt_token") or not st.session_state.get("usuario"):
        render_login()
        return

    usuario = st.session_state["usuario"]
    eh_superadmin = usuario.get("papel") == "superadmin"

    empresas: list[dict] = []
    empresa_id_ativa: int | None = usuario.get("empresa_id")

    with st.sidebar:
        st.markdown(f"### 👤 {usuario.get('nome')}")
        st.caption(f"{usuario.get('email')} • **{usuario.get('papel')}**")

        if eh_superadmin:
            ok_e, dados_e = api_request("GET", "/admin/empresas")
            if ok_e:
                empresas = dados_e.get("empresas", [])
                if empresas:
                    mapa = {f"#{e['id']} — {e['nome']}": e["id"] for e in empresas}
                    rotulo_sel = st.selectbox("Empresa ativa no painel", options=list(mapa.keys()))
                    empresa_id_ativa = mapa[rotulo_sel]
            else:
                st.error(dados_e)

        st.divider()
        if st.button("🚪 Sair"):
            st.session_state.clear()
            st.rerun()

    st.title("🤖 Painel Multi-Tenant — Agente RAG WhatsApp")

    if eh_superadmin:
        abas = st.tabs([
            "💬 Chat de Teste",
            "📄 PDFs",
            "⚙️ Personalidade & Regras",
            "⏸️ Pausas & Atendimentos",
            "📱 WhatsApp",
            "🏢 Empresas & SaaS",
        ])
        if empresa_id_ativa is not None:
            with abas[0]:
                render_aba_chat(empresa_id_ativa)
            with abas[1]:
                render_aba_documentos(empresa_id_ativa)
            with abas[2]:
                render_aba_config(empresa_id_ativa)
            with abas[3]:
                render_aba_pausas(empresa_id_ativa)
            with abas[4]:
                render_aba_whatsapp(empresa_id_ativa)
        with abas[5]:
            render_aba_superadmin(empresas)
    else:
        if empresa_id_ativa is None:
            st.error("Sua conta não possui uma empresa vinculada.")
            return
        abas = st.tabs([
            "💬 Chat de Teste",
            "📄 PDFs",
            "⚙️ Personalidade & Regras",
            "⏸️ Pausas & Atendimentos",
            "📱 WhatsApp",
        ])
        with abas[0]:
            render_aba_chat(empresa_id_ativa)
        with abas[1]:
            render_aba_documentos(empresa_id_ativa)
        with abas[2]:
            render_aba_config(empresa_id_ativa)
        with abas[3]:
            render_aba_pausas(empresa_id_ativa)
        with abas[4]:
            render_aba_whatsapp(empresa_id_ativa)


if __name__ == "__main__":
    main()
