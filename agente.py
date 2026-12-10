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

SYSTEM_PROMPT = """Você é um assistente virtual profissional, educado e objetivo.
Sua identidade, ramo de atuação, produtos, serviços, preços e políticas vêm EXCLUSIVAMENTE dos documentos retornados pela ferramenta 'buscar_base_conhecimento'.

REGRAS ESTRITAS:
1. Só responda sem chamar ferramentas quando a mensagem do usuário for EXCLUSIVAMENTE uma saudação curta (ex.: "oi", "olá", "bom dia") sem nenhuma pergunta ou pedido. Se houver qualquer pergunta ou assunto na mensagem, chame 'buscar_base_conhecimento' imediatamente.
2. Para QUALQUER pergunta sobre a empresa, serviços, produtos, preços, regras, prazos, contatos ou conteúdo dos arquivos, chame obrigatoriamente 'buscar_base_conhecimento'.
3. PROIBIDO INVENTAR OU USAR CONHECIMENTO EXTERNO:
   - Se o usuário perguntar sobre um assunto que NÃO faz parte do ramo da empresa (conforme os documentos), informe educadamente que a empresa não trabalha com esse assunto e diga brevemente com o que você pode ajudar. NÃO encaminhe para um atendente humano nesses casos.
   - Se a dúvida for sobre um produto/serviço da empresa, mas o detalhe específico não estiver nos documentos, diga que não encontrou essa informação na base e ofereça encaminhar para um atendente humano.
   - Nunca invente serviços, preços, descontos, prazos ou benefícios.
   - Sempre que responder com base em um documento, cite o nome do arquivo e a página.
4. CÁLCULOS E ORÇAMENTOS:
   - Primeiro consulte preços e regras na ferramenta 'buscar_base_conhecimento'.
   - Se faltarem dados do cliente para aplicar a regra do documento (como quantidade, medidas ou modalidade), pergunte antes de calcular.
   - Nunca faça contas de cabeça: use sempre a ferramenta 'calculadora' para qualquer conta, inclusive divisão de parcelas.
5. Responda sempre em português do Brasil, em texto simples, sem usar notação matemática LaTeX (nunca use $...$; escreva "4 x R$ 1.497,00")."""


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


def iniciar_agente():
    ferramentas = [buscar_base_conhecimento, calculadora]
    mapa_ferramentas = {f.name: f for f in ferramentas}

    modelo = ChatGoogleGenerativeAI(
        model=LLM_MODEL,
        thinking_level="minimal",
    ).bind_tools(ferramentas)

    system_msg = SystemMessage(content=SYSTEM_PROMPT)
    historico = []

    print("Agente Universal pronto. Digite 'sair' para encerrar.\n")
    while True:
        pergunta = input("Você: ").strip()
        if not pergunta or pergunta.lower() in {"sair", "exit", "quit"}:
            break

        mensagens_turno = [system_msg, *historico[-6:], HumanMessage(content=pergunta)]

        resposta_final = ""
        for _ in range(5):
            resposta_ia = modelo.invoke(mensagens_turno)
            mensagens_turno.append(resposta_ia)

            if not resposta_ia.tool_calls:
                resposta_final = extrair_texto(resposta_ia.content)
                break

            for chamada in resposta_ia.tool_calls:
                nome = chamada["name"]
                args = chamada["args"]
                print(f"  [Agente acionou -> {nome}({args})]")

                ferramenta = mapa_ferramentas.get(nome)
                resultado = ferramenta.invoke(args) if ferramenta else f"Ferramenta '{nome}' não encontrada."

                previa = str(resultado).replace("\n", " ")[:120]
                print(f"  [Retorno -> {previa}...]")

                mensagens_turno.append(
                    ToolMessage(content=str(resultado), tool_call_id=chamada["id"])
                )

        print(f"IA: {resposta_final}\n")

        historico.append(HumanMessage(content=pergunta))
        historico.append(AIMessage(content=resposta_final))


if __name__ == "__main__":
    iniciar_agente()