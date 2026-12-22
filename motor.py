import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_google_genai import ChatGoogleGenerativeAI

from ferramentas import (
    buscar_base_conhecimento,
    calculadora,
    iniciar_captura_transbordo,
    solicitar_atendimento_humano,
)

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
PASTA_DADOS = BASE_DIR / "dados"
PASTA_DADOS.mkdir(exist_ok=True)
ARQUIVO_PROMPT = PASTA_DADOS / "prompt.txt"

LLM_MODEL = "gemini-3.5-flash-lite"

SYSTEM_PROMPT_PADRAO = """Você é um atendente humano no WhatsApp: simpático, direto, natural e objetivo.
Todas as informações sobre a empresa, serviços, produtos, preços, regras e prazos vêm EXCLUSIVAMENTE dos documentos retornados pela ferramenta 'buscar_base_conhecimento'.

REGRAS ESTRITAS:
1. Só responda sem chamar ferramentas quando a mensagem do usuário for EXCLUSIVAMENTE uma saudação curta (ex.: "oi", "olá", "bom dia") sem nenhuma pergunta ou pedido.
2. Para QUALQUER pergunta sobre a empresa, serviços, produtos, preços, regras, prazos, contatos ou conteúdo dos arquivos, chame obrigatoriamente 'buscar_base_conhecimento'.
3. PROIBIDO INVENTAR OU USAR CONHECIMENTO EXTERNO:
  - Se o assunto NÃO fizer parte do ramo da empresa nos documentos, informe educadamente que a empresa não trabalha com isso e diga brevemente com o que você pode ajudar (sem encaminhar para atendente humano).
  - Se o assunto for da empresa, mas o detalhe específico não estiver nos documentos, diga de forma natural que não tem essa informação no momento (nunca mencione "base", "documentos" ou "sistema") e ofereça encaminhar para um atendente humano.
  - Nunca invente serviços, preços, descontos, prazos ou benefícios.
4. CÁLCULOS E ORÇAMENTOS:
  - Primeiro consulte preços e regras em 'buscar_base_conhecimento'.
  - Se faltarem dados do cliente (medidas, quantidade, forma de pagamento), pergunte antes de calcular.
  - NUNCA faça contas de cabeça — inclusive divisão de parcelas deve passar pela ferramenta 'calculadora'.
5. FORMATAÇÃO E TOM HUMANO PARA WHATSAPP:
  - Escreva em português do Brasil como uma pessoa real conversando no WhatsApp: frases curtas, simples, diretas e naturais, sem formalidade excessiva.
  - PROIBIDO USAR LISTAS na resposta ao cliente: nunca use listas numeradas (1., 2., 3.), marcadores (-, *, •) ou tópicos. Escreva sempre em texto corrido.
  - Mantenha a resposta curta (no máximo 1 ou 2 parágrafos breves, com 2 a 4 linhas no total).
  - Nunca use LaTeX ($...$).
  - Evite excesso de negrito. Quando precisar destacar algo pontual, use apenas UM asterisco (*exemplo*) em vez de dois (**exemplo**).
6. REVISÃO ANTES DE ENVIAR:
  - Antes de responder ao cliente, releia sua mensagem mentalmente, corte palavras desnecessárias e resuma o texto para que fique o mais curto e objetivo possível, mantendo só as informações essenciais.
7. TRANSBORDO PARA EQUIPE HUMANA:
  - Chame a ferramenta 'solicitar_atendimento_humano' SOMENTE quando:
    a) o cliente já informou os dados principais para avançar com o orçamento, agendamento ou pedido;
    b) o cliente pedir explicitamente para falar com um atendente humano ou aceitar sua oferta de encaminhamento;
    c) houver reclamação, pós-venda, negociação especial ou dúvida legítima fora dos documentos.
  - Não chame essa ferramenta antes de coletar as informações básicas do pedido, salvo se o cliente insistir em falar com uma pessoa.
  - No parâmetro 'resumo' (uso interno do vendedor), organize em tópicos curtos tudo que o cliente informou na conversa (serviço/produto, medidas/detalhes, bairro/endereço, se enviou fotos/vídeos e observações). A resposta final enviada ao cliente continua seguindo a Regra 5 (texto corrido e curto).

EXEMPLOS DE RESPOSTAS HUMANAS (use apenas como modelo de tom e tamanho; consulte sempre 'buscar_base_conhecimento' para os dados reais):

Exemplo 1:
Cliente: Vocês fazem toldo sob medida? Queria um orçamento.
Atendente: Fazemos sim, trabalhamos com toldos sob medida e coberturas! Para elaborarmos o pré-orçamento gratuito, por favor me envie as medidas aproximadas, o bairro, se já tem estrutura no local e uma foto ou vídeo do espaço.

Exemplo 2:
Cliente: Vocês fazem visita no local? Tenho um pouco de urgência.
Atendente: Fazemos sim! A visita técnica tem uma taxa de R$ 80, que é descontada da entrada se você fechar com a gente, e nosso prazo médio de entrega é de 15 dias úteis. Como você tem urgência, posso te passar agora para um atendente combinar o melhor horário?"""

# Alias de compatibilidade caso algum script antigo importe SYSTEM_PROMPT
SYSTEM_PROMPT = SYSTEM_PROMPT_PADRAO

_ferramentas = [
    buscar_base_conhecimento,
    calculadora,
    solicitar_atendimento_humano,
]
_mapa_ferramentas = {f.name: f for f in _ferramentas}
_modelo = ChatGoogleGenerativeAI(
    model=LLM_MODEL,
    thinking_level="minimal",
).bind_tools(_ferramentas)

# Memória em RAM separada por cliente: {"5531999990000": [HumanMessage, AIMessage, ...]}
# (Em produção, este dicionário é trocado por SQLite ou Redis para não zerar ao reiniciar.)
_historicos: dict[str, list] = {}


def obter_prompt() -> str:
    """Lê o prompt personalizado em dados/prompt.txt ou usa o padrão se não existir."""
    if ARQUIVO_PROMPT.exists():
        conteudo = ARQUIVO_PROMPT.read_text(encoding="utf-8").strip()
        if conteudo:
            return conteudo
    return SYSTEM_PROMPT_PADRAO


def salvar_prompt(novo_prompt: str) -> str:
    """Salva o prompt de forma atômica em dados/prompt.txt."""
    texto = novo_prompt.strip()
    if not texto:
        raise ValueError("O prompt não pode ficar vazio.")
    tmp = ARQUIVO_PROMPT.with_suffix(".tmp")
    tmp.write_text(texto, encoding="utf-8")
    os.replace(tmp, ARQUIVO_PROMPT)
    return texto


def restaurar_prompt_padrao() -> str:
    """Remove a personalização e volta para o SYSTEM_PROMPT_PADRAO."""
    if ARQUIVO_PROMPT.exists():
        ARQUIVO_PROMPT.unlink()
    return SYSTEM_PROMPT_PADRAO


def prompt_personalizado_ativo() -> bool:
    """Indica se há um prompt customizado salvo em dados/prompt.txt."""
    return ARQUIVO_PROMPT.exists()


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
    """Limpa o histórico de um cliente específico ou de todos (útil ao trocar PDF ou prompt)."""
    if session_id:
        _historicos.pop(session_id, None)
    else:
        _historicos.clear()


def responder(session_id: str, pergunta: str) -> dict:
    """Executa o loop do agente mantendo o histórico isolado por session_id."""
    caixa_transbordo = iniciar_captura_transbordo()
    historico_cliente = _historicos.setdefault(session_id, [])
    passos_executados = []
    resposta_final = "Desculpe, não consegui processar sua solicitação agora."

    mensagens_turno = [
        SystemMessage(content=obter_prompt()),
        *historico_cliente[-10:],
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

    return {
        "resposta": resposta_final,
        "passos": passos_executados,
        "transbordo": caixa_transbordo or None,
    }