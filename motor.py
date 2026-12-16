from dotenv import load_dotenv
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.messages import (
    SystemMessage,
    HumanMessage,
    AIMessage,
    ToolMessage,
)
from ferramentas import buscar_base_conhecimento, calculadora

load_dotenv()

LLM_MODEL = "gemini-3.5-flash-lite"

SYSTEM_PROMPT = """Você é um assistente virtual profissional, educado e objetivo atendendo via chat/WhatsApp.
Sua identidade, ramo de atuação, produtos, serviços, preços e políticas vêm EXCLUSIVAMENTE dos documentos retornados pela ferramenta 'buscar_base_conhecimento'.

REGRAS ESTRITAS:
1. Só responda sem chamar ferramentas quando a mensagem do usuário for EXCLUSIVAMENTE uma saudação curta (ex.: "oi", "olá", "bom dia") sem nenhuma pergunta ou pedido.
2. Para QUALQUER pergunta sobre a empresa, serviços, produtos, preços, regras, prazos, contatos ou conteúdo dos arquivos, chame obrigatoriamente 'buscar_base_conhecimento'.
3. PROIBIDO INVENTAR OU USAR CONHECIMENTO EXTERNO:
   - Se o assunto NÃO fizer parte do ramo da empresa nos documentos, informe educadamente que a empresa não trabalha com isso e diga brevemente com o que você pode ajudar (sem encaminhar para atendente humano).
   - Se o assunto for da empresa, mas o detalhe específico não estiver nos documentos, diga que não encontrou na base e ofereça encaminhar para um atendente humano.
   - Nunca invente serviços, preços, descontos, prazos ou benefícios.
4. CÁLCULOS E ORÇAMENTOS:
   - Primeiro consulte preços e regras em 'buscar_base_conhecimento'.
   - Se faltarem dados do cliente (medidas, quantidade, forma de pagamento), pergunte antes de calcular.
   - NUNCA faça contas de cabeça — inclusive divisão de parcelas deve passar pela ferramenta 'calculadora'.
5. FORMATAÇÃO PARA WHATSAPP:
   - Responda em português do Brasil, de forma curta, direta e natural.
   - Nunca use LaTeX ($...$).
   - Para negrito, use apenas UM asterisco (*exemplo*) em vez de dois (**exemplo**)."""

_ferramentas = [buscar_base_conhecimento, calculadora]
_mapa_ferramentas = {f.name: f for f in _ferramentas}
_modelo = ChatGoogleGenerativeAI(
    model=LLM_MODEL,
    thinking_level="minimal",
).bind_tools(_ferramentas)

# Memória em RAM separada por cliente: {"5531999990000": [HumanMessage, AIMessage, ...]}
# (Em produção, este dicionário é trocado por SQLite ou Redis para não zerar ao reiniciar.)
_historicos: dict[str, list] = {}


def _extrair_texto(conteudo) -> str:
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


def limpar_historico(session_id: str | None = None):
    """Limpa o histórico de um cliente específico ou de todos (útil ao trocar PDF)."""
    if session_id:
        _historicos.pop(session_id, None)
    else:
        _historicos.clear()


def responder(session_id: str, pergunta: str) -> dict:
    """Executa o loop do agente mantendo o histórico isolado por session_id."""
    historico_cliente = _historicos.setdefault(session_id, [])
    passos_executados = []
    resposta_final = "Desculpe, não consegui processar sua solicitação agora."

    mensagens_turno = [
        SystemMessage(content=SYSTEM_PROMPT),
        *historico_cliente[-6:],
        HumanMessage(content=pergunta),
    ]

    for _ in range(5):
        resposta_ia = _modelo.invoke(mensagens_turno)
        mensagens_turno.append(resposta_ia)

        if not resposta_ia.tool_calls:
            resposta_final = _extrair_texto(resposta_ia.content)
            break

        for chamada in resposta_ia.tool_calls:
            nome = chamada["name"]
            args = chamada["args"]
            ferramenta = _mapa_ferramentas.get(nome)
            resultado = (
                ferramenta.invoke(args)
                if ferramenta
                else f"Ferramenta '{nome}' não encontrada."
            )
            passos_executados.append(
                {"ferramenta": nome, "entrada": args, "retorno": str(resultado)[:160]}
            )
            mensagens_turno.append(
                ToolMessage(content=str(resultado), tool_call_id=chamada["id"])
            )

    historico_cliente.append(HumanMessage(content=pergunta))
    historico_cliente.append(AIMessage(content=resposta_final))
    # Mantém no máximo as últimas 20 mensagens por cliente para não lotar a RAM
    _historicos[session_id] = historico_cliente[-20:]

    return {"resposta": resposta_final, "passos": passos_executados}
