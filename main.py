import time
from pathlib import Path
from dotenv import load_dotenv
from langchain_chroma import Chroma
from langchain_google_genai import GoogleGenerativeAIEmbeddings, ChatGoogleGenerativeAI
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain_core.messages import HumanMessage, AIMessage

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
CAMINHO_DB = str(BASE_DIR / "db")
EMBEDDING_MODEL = "models/gemini-embedding-001"
LLM_MODEL = "gemini-3.5-flash-lite" # se o 1º token demorar, teste "gemini-2.5-flash-lite"
LIMIAR_RELEVANCIA = 0.45

modelo = ChatGoogleGenerativeAI(
    model=LLM_MODEL,
    thinking_level="minimal",
)

prompt_template = ChatPromptTemplate.from_messages([
    (
        "system",
        "Você é um assistente que responde em português com base exclusivamente "
        "no contexto fornecido. Sempre cite o arquivo e a página de onde tirou "
        "a resposta. Se a informação não estiver no contexto, diga claramente "
        "que não encontrou na base.\n\nContexto:\n{base_conhecimento}",
    ),
    MessagesPlaceholder(variable_name="historico"),
    ("human", "{pergunta}"),
])


def extrair_texto(conteudo) -> str:
    if isinstance(conteudo, str):
        return conteudo
    if isinstance(conteudo, list):
        textos = []
        for bloco in conteudo:
            if isinstance(bloco, str):
                textos.append(bloco)
            elif isinstance(bloco, dict) and bloco.get("type") == "text":
                textos.append(bloco.get("text", ""))
        return "".join(textos)
    return ""


def iniciar_chat():
    embeddings = GoogleGenerativeAIEmbeddings(model=EMBEDDING_MODEL)
    db = Chroma(persist_directory=CAMINHO_DB, embedding_function=embeddings)
    modelo = ChatGoogleGenerativeAI(model=LLM_MODEL)
    historico = []

    print("Agente RAG (100% Gemini) pronto. Digite 'sair' para encerrar.\n")
    while True:
        pergunta = input("Você: ").strip()
        if not pergunta or pergunta.lower() in {"sair", "exit", "quit"}:
            break

        t0 = time.perf_counter()
        resultados = db.similarity_search_with_relevance_scores(pergunta, k=3)
        t_busca = time.perf_counter() - t0

        if not resultados or resultados[0][1] < LIMIAR_RELEVANCIA:
            melhor = f"{resultados[0][1]:.2f}" if resultados else "0"
            print(f"IA: Não encontrei informações relevantes na base (melhor score: {melhor} | busca: {t_busca:.2f}s).\n")
            continue

        blocos = []
        for doc, score in resultados:
            arquivo = Path(doc.metadata.get("source", "desconhecido")).name
            pagina = doc.metadata.get("page", 0) + 1
            blocos.append(f"[Fonte: {arquivo} | Página {pagina} | Score: {score:.2f}]\n{doc.page_content}")

        mensagens = prompt_template.invoke({
            "pergunta": pergunta,
            "base_conhecimento": "\n\n----\n\n".join(blocos),
            "historico": historico[-6:],
        })

        t1 = time.perf_counter()
        primeiro_token = None
        print("IA: ", end="", flush=True)
        partes = []
        for pedaco in modelo.stream(mensagens):
            texto = extrair_texto(pedaco.content)
            if texto:
                if primeiro_token is None:
                    primeiro_token = time.perf_counter() - t1
                print(texto, end="", flush=True)
                partes.append(texto)
        t_total_llm = time.perf_counter() - t1

        ttft = f"{primeiro_token:.2f}s" if primeiro_token is not None else "n/a"
        print(f"\n[Tempo -> Busca: {t_busca:.2f}s | 1º token: {ttft} | Total LLM: {t_total_llm:.2f}s]\n")

        historico.append(HumanMessage(content=pergunta))
        historico.append(AIMessage(content="".join(partes)))


if __name__ == "__main__":
    iniciar_chat()