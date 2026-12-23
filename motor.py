import json
import os
from decimal import Decimal

from dotenv import load_dotenv
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_google_genai import ChatGoogleGenerativeAI

from database import SessionLocal, redis_client
from ferramentas import (
    buscar_base_conhecimento,
    calculadora,
    definir_empresa_atual,
    iniciar_captura_transbordo,
    resetar_empresa_atual,
    solicitar_atendimento_humano,
)
from models import ConsumoToken, Empresa

load_dotenv()

LLM_MODEL = os.getenv("LLM_MODEL", "gemini-3.5-flash-lite")
HISTORICO_TTL_SEGUNDOS = int(os.getenv("HISTORICO_TTL_SEGUNDOS", str(48 * 3600)))
HISTORICO_MAX_MENSAGENS = 20

# Preços estimados por 1 milhão de tokens (USD) — ajuste conforme a tabela vigente do modelo
PRECO_INPUT_1M_USD = Decimal(os.getenv("PRECO_INPUT_1M_USD", "0.10"))
PRECO_OUTPUT_1M_USD = Decimal(os.getenv("PRECO_OUTPUT_1M_USD", "0.40"))

SYSTEM_PROMPT_PADRAO = """Você é um atendente humano no WhatsApp: simpático, direto, natural e objetivo.
Todas as informações sobre a empresa, serviços, produtos, preços, regras e prazos vêm EXCLUSIVAMENTE dos documentos retornados pela ferramenta 'buscar_base_conhecimento'.

REGRAS ESTRITAS:
1. Só responda sem chamar ferramentas quando a mensagem do usuário for EXCLUSIVAMENTE uma saudação curta (ex.: "oi", "olá", "bom dia", "boa noite") sem nenhuma pergunta ou pedido. Nesses casos, apenas cumprimente de volta de forma natural e pergunte como pode ajudar. NÃO pergunte o nome do cliente nessa primeira saudação; deixe para perguntar o nome só depois que ele disser o que precisa.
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
7. IDENTIFICAÇÃO E TRANSBORDO PARA EQUIPE HUMANA:
  - Se ainda não souber o nome do cliente, pergunte de forma natural junto com a coleta de informações para orçamento, agendamento ou encaminhamento. Se o cliente já informou o nome antes, não pergunte novamente e use o nome dele de forma natural.
  - Chame a ferramenta 'solicitar_atendimento_humano' SOMENTE quando:
    a) o cliente já informou o nome e os dados principais para avançar com o orçamento, agendamento ou pedido;
    b) o cliente pedir explicitamente para falar com um atendente humano ou aceitar sua oferta de encaminhamento;
    c) houver reclamação, pós-venda, negociação especial ou dúvida legítima fora dos documentos.
  - Não chame essa ferramenta antes de coletar o nome e as informações básicas do pedido, salvo se o cliente insistir em falar direto com uma pessoa ou ignorar a pergunta do nome após você já ter pedido uma vez.
  - Sempre preencha o parâmetro 'nome_cliente' com o nome informado pelo cliente. No parâmetro 'resumo' (uso interno do vendedor), organize em tópicos curtos tudo que o cliente informou na conversa. A resposta final enviada ao cliente continua seguindo a Regra 5 (texto corrido e curto)."""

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


def _chave_historico(empresa_id: int, session_id: str) -> str:
    return f"historico:{int(empresa_id)}:{session_id}"


def _carregar_historico(empresa_id: int, session_id: str) -> list:
    bruto = redis_client.get(_chave_historico(empresa_id, session_id))
    if not bruto:
        return []
    try:
        itens = json.loads(bruto)
    except json.JSONDecodeError:
        return []

    mensagens = []
    for item in itens:
        role = item.get("role")
        content = item.get("content", "")
        if role == "human":
            mensagens.append(HumanMessage(content=content))
        elif role == "ai":
            mensagens.append(AIMessage(content=content))
    return mensagens


def _salvar_historico(empresa_id: int, session_id: str, mensagens: list) -> None:
    serializado = []
    for msg in mensagens[-HISTORICO_MAX_MENSAGENS:]:
        if isinstance(msg, HumanMessage):
            serializado.append({"role": "human", "content": str(msg.content)})
        elif isinstance(msg, AIMessage):
            serializado.append({"role": "ai", "content": str(msg.content)})

    redis_client.setex(
        _chave_historico(empresa_id, session_id),
        HISTORICO_TTL_SEGUNDOS,
        json.dumps(serializado, ensure_ascii=False),
    )


def limpar_historico(empresa_id: int, session_id: str | None = None) -> int:
    """Limpa o histórico no Redis de um cliente ou de todos os clientes de UMA empresa."""
    if session_id:
        return int(redis_client.delete(_chave_historico(empresa_id, session_id)))

    removidos = 0
    padrao = f"historico:{int(empresa_id)}:*"
    chaves = list(redis_client.scan_iter(match=padrao))
    if chaves:
        removidos = int(redis_client.delete(*chaves))
    return removidos


def obter_prompt(empresa_id: int) -> str:
    """Busca o prompt salvo no PostgreSQL para a empresa informada."""
    db = SessionLocal()
    try:
        empresa = db.get(Empresa, int(empresa_id))
        if not empresa:
            raise ValueError(f"Empresa id={empresa_id} não encontrada.")
        return empresa.prompt_sistema.strip() or SYSTEM_PROMPT_PADRAO
    finally:
        db.close()


def salvar_prompt(empresa_id: int, novo_prompt: str) -> str:
    """Atualiza o prompt da empresa no PostgreSQL."""
    texto = novo_prompt.strip()
    if not texto:
        raise ValueError("O prompt não pode ficar vazio.")
    db = SessionLocal()
    try:
        empresa = db.get(Empresa, int(empresa_id))
        if not empresa:
            raise ValueError(f"Empresa id={empresa_id} não encontrada.")
        empresa.prompt_sistema = texto
        db.commit()
        return texto
    finally:
        db.close()


def restaurar_prompt_padrao(empresa_id: int) -> str:
    return salvar_prompt(empresa_id, SYSTEM_PROMPT_PADRAO)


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


def _calcular_custo_usd(tokens_entrada: int, tokens_saida: int) -> Decimal:
    custo_in = (Decimal(tokens_entrada) / Decimal(1_000_000)) * PRECO_INPUT_1M_USD
    custo_out = (Decimal(tokens_saida) / Decimal(1_000_000)) * PRECO_OUTPUT_1M_USD
    return (custo_in + custo_out).quantize(Decimal("0.000001"))


def _registrar_consumo_tokens(
    empresa_id: int,
    modelo: str,
    tokens_entrada: int,
    tokens_saida: int,
) -> Decimal:
    custo = _calcular_custo_usd(tokens_entrada, tokens_saida)
    if tokens_entrada == 0 and tokens_saida == 0:
        return custo

    db = SessionLocal()
    try:
        db.add(
            ConsumoToken(
                empresa_id=int(empresa_id),
                modelo=modelo,
                tokens_entrada=tokens_entrada,
                tokens_saida=tokens_saida,
                custo_estimado_usd=custo,
            )
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        print(f"[Aviso] Falha ao gravar consumo_tokens (empresa {empresa_id}): {exc}")
    finally:
        db.close()
    return custo


def responder(
    empresa_id: int,
    session_id: str,
    pergunta: str,
    prompt_sistema: str | None = None,
) -> dict:
    """Executa o loop do agente isolado por empresa_id e session_id, registrando consumo."""
    empresa_id = int(empresa_id)
    if prompt_sistema is None:
        db = SessionLocal()
        try:
            empresa = db.get(Empresa, empresa_id)
            if not empresa:
                raise ValueError(f"Empresa id={empresa_id} não encontrada.")
            if not empresa.ativo:
                raise ValueError(f"Empresa id={empresa_id} está inativa.")
            prompt_sistema = empresa.prompt_sistema.strip() or SYSTEM_PROMPT_PADRAO
        finally:
            db.close()

    token_empresa = definir_empresa_atual(empresa_id)
    try:
        caixa_transbordo = iniciar_captura_transbordo()
        historico_cliente = _carregar_historico(empresa_id, session_id)
        passos_executados = []
        resposta_final = "Desculpe, não consegui processar sua solicitação agora."
        tokens_entrada_total = 0
        tokens_saida_total = 0

        mensagens_turno = [
            SystemMessage(content=prompt_sistema),
            *historico_cliente[-10:],
            HumanMessage(content=pergunta),
        ]

        for _ in range(5):
            resposta_ia = _modelo.invoke(mensagens_turno)
            mensagens_turno.append(resposta_ia)

            uso = getattr(resposta_ia, "usage_metadata", None) or {}
            tokens_entrada_total += int(uso.get("input_tokens", 0) or 0)
            tokens_saida_total += int(uso.get("output_tokens", 0) or 0)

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
        _salvar_historico(empresa_id, session_id, historico_cliente)

        custo_usd = _registrar_consumo_tokens(
            empresa_id=empresa_id,
            modelo=LLM_MODEL,
            tokens_entrada=tokens_entrada_total,
            tokens_saida=tokens_saida_total,
        )

        return {
            "resposta": resposta_final,
            "passos": passos_executados,
            "transbordo": caixa_transbordo or None,
            "uso": {
                "modelo": LLM_MODEL,
                "tokens_entrada": tokens_entrada_total,
                "tokens_saida": tokens_saida_total,
                "custo_estimado_usd": float(custo_usd),
            },
        }
    finally:
        resetar_empresa_atual(token_empresa)
