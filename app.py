from pathlib import Path
import streamlit as st
from dotenv import load_dotenv
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.messages import (
    SystemMessage,
    HumanMessage,
    AIMessage,
    ToolMessage,
)
from criar_db import criar_db
from ferramentas import buscar_base_conhecimento, calculadora, recarregar_db

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
PASTA_BASE = BASE_DIR / "base"
LLM_MODEL = "gemini-3.5-flash-lite"

SYSTEM_PROMPT = """Você é um assistente virtual profissional, educado e objetivo.
Sua identidade, ramo de atuação, produtos, serviços, preços e políticas vêm EXCLUSIVAMENTE dos documentos retornados pela ferramenta 'buscar_base_conhecimento'.

REGRAS ESTRITAS:
1. Só responda sem chamar ferramentas quando a mensagem do usuário for EXCLUSIVAMENTE uma saudação curta (ex.: "oi", "olá", "bom dia", "obrigado", "tchau") sem nenhuma pergunta ou pedido.
2. Para QUALQUER pergunta sobre a empresa, serviços, produtos, preços, regras, prazos, contatos ou conteúdo dos arquivos, chame obrigatoriamente 'buscar_base_conhecimento'.
3. PROIBIDO INVENTAR OU USAR CONHECIMENTO EXTERNO:
   - Se o assunto NÃO fizer parte do ramo da empresa nos documentos, informe educadamente que a empresa não trabalha com isso e diga brevemente com o que você pode ajudar (sem encaminhar para atendente humano).
   - Se o assunto for da empresa, mas o detalhe específico não estiver nos documentos, diga que não encontrou na base e ofereça encaminhar para um atendente humano.
   - Nunca invente serviços, preços, descontos, prazos ou benefícios.
4. CÁLCULOS E ORÇAMENTOS:
   - Primeiro consulte preços e regras em 'buscar_base_conhecimento'.
   - Se faltarem dados do cliente (medidas, quantidade, forma de pagamento), pergunte antes de calcular.
   - NUNCA faça contas de cabeça — inclusive divisão de parcelas deve passar pela ferramenta 'calculadora'.
5. Responda sempre em português do Brasil, de forma natural e limpa, sem notação LaTeX (nunca use $...$) e sem repetir o nome do arquivo a cada frase (cite a fonte no máximo uma vez ao final, se ajudar)."""


def extrair_texto(conteudo) -> str:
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


# --- BLOCO 1: CONFIGURAÇÃO DA PÁGINA E DO MODELO ---
st.set_page_config(page_title="Agente Universal RAG", page_icon="🤖", layout="centered")


@st.cache_resource
def carregar_modelo():
    """Guarda o modelo pronto na memória para não reconectar a cada clique."""
    ferramentas = [buscar_base_conhecimento, calculadora]
    modelo = ChatGoogleGenerativeAI(
        model=LLM_MODEL,
        thinking_level="minimal",
    ).bind_tools(ferramentas)
    mapa = {f.name: f for f in ferramentas}
    return modelo, mapa


modelo, mapa_ferramentas = carregar_modelo()


# --- BLOCO 2: CADERNINHO DE MEMÓRIA (SESSION STATE) ---
if "mensagens" not in st.session_state:
    st.session_state.mensagens = []  # guarda o que aparece na tela (com bastidores)

if "historico_llm" not in st.session_state:
    st.session_state.historico_llm = []  # guarda o histórico no formato do LangChain


# --- BLOCO 3: BARRA LATERAL (UPLOAD DE PDFs) ---
with st.sidebar:
    st.header("📄 Base de Conhecimento")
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

            # Limpa a conversa antiga para o agente começar zerado na nova empresa
            st.session_state.mensagens = []
            st.session_state.historico_llm = []
            st.success("Base atualizada! O agente já está pronto para o novo PDF.")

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
        st.session_state.historico_llm = []
        st.rerun()


# --- BLOCO 4: TÍTULO E HISTÓRICO NA TELA ---
st.title("🤖 Agente Universal")
st.caption("Responde exclusivamente com base nos PDFs carregados na barra lateral.")

for msg in st.session_state.mensagens:
    with st.chat_message(msg["role"]):
        if msg.get("passos"):
            with st.expander("🔍 Ver bastidores (ferramentas usadas)"):
                for passo in msg["passos"]:
                    st.markdown(passo)
        st.markdown(msg["content"])


# --- BLOCO 5: CAIXA DE MENSAGEM E LOOP DO AGENTE ---
if pergunta := st.chat_input("Digite sua pergunta sobre o documento..."):
    # 1) Mostra a pergunta do usuário na tela e salva no caderninho
    st.session_state.mensagens.append({"role": "user", "content": pergunta})
    with st.chat_message("user"):
        st.markdown(pergunta)

    # 2) Chama o agente (exatamente o mesmo cérebro do agente.py)
    with st.chat_message("assistant"):
        passos_executados = []
        resposta_final = ""

        with st.spinner("Consultando documentos..."):
            mensagens_turno = [
                SystemMessage(content=SYSTEM_PROMPT),
                *st.session_state.historico_llm[-6:],
                HumanMessage(content=pergunta),
            ]

            for _ in range(5):
                resposta_ia = modelo.invoke(mensagens_turno)
                mensagens_turno.append(resposta_ia)

                if not resposta_ia.tool_calls:
                    resposta_final = extrair_texto(resposta_ia.content)
                    break

                for chamada in resposta_ia.tool_calls:
                    nome = chamada["name"]
                    args = chamada["args"]
                    ferramenta = mapa_ferramentas.get(nome)
                    resultado = (
                        ferramenta.invoke(args)
                        if ferramenta
                        else f"Ferramenta '{nome}' não encontrada."
                    )

                    previa = str(resultado).replace("\n", " ")[:160]
                    passos_executados.append(
                        f"**Ferramenta:** `{nome}`  \n"
                        f"**Entrada:** `{args}`  \n"
                        f"**Retorno:** {previa}..."
                    )

                    mensagens_turno.append(
                        ToolMessage(content=str(resultado), tool_call_id=chamada["id"])
                    )

        if passos_executados:
            with st.expander("🔍 Ver bastidores (ferramentas usadas)"):
                for passo in passos_executados:
                    st.markdown(passo)

        st.markdown(resposta_final)

    # 3) Salva a resposta da IA nos dois caderninhos de memória
    st.session_state.mensagens.append({
        "role": "assistant",
        "content": resposta_final,
        "passos": passos_executados,
    })
    st.session_state.historico_llm.append(HumanMessage(content=pergunta))
    st.session_state.historico_llm.append(AIMessage(content=resposta_final))