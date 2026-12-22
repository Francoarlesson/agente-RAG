import ast
import operator
from contextvars import ContextVar
from pathlib import Path

from dotenv import load_dotenv
from langchain_chroma import Chroma
from langchain_core.tools import tool
from langchain_google_genai import GoogleGenerativeAIEmbeddings

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
CAMINHO_DB = str(BASE_DIR / "db")
EMBEDDING_MODEL = "models/gemini-embedding-001"

_embeddings = GoogleGenerativeAIEmbeddings(model=EMBEDDING_MODEL)
_db = None

# Espaço isolado por requisição para capturar o resumo do transbordo com segurança
_caixa_transbordo: ContextVar[dict | None] = ContextVar(
    "caixa_transbordo", default=None
)


def iniciar_captura_transbordo() -> dict:
    """Inicializa um dicionário isolado para capturar eventual transbordo na chamada atual."""
    caixa: dict = {}
    _caixa_transbordo.set(caixa)
    return caixa


def obter_db():
    """Abre o banco vetorial na memória se ele ainda não estiver aberto."""
    global _db
    if _db is None:
        _db = Chroma(persist_directory=CAMINHO_DB, embedding_function=_embeddings)
    return _db


def recarregar_db():
    """Solta o banco antigo da memória antes/depois de trocar os PDFs."""
    global _db
    _db = None
    try:
        from chromadb.api.client import SharedSystemClient
        SharedSystemClient.clear_system_cache()
    except Exception:
        pass


_OPERADORES = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _avaliar_ast(no):
    if isinstance(no, ast.Constant) and isinstance(no.value, (int, float)):
        return no.value
    if isinstance(no, ast.BinOp) and type(no.op) in _OPERADORES:
        return _OPERADORES[type(no.op)](_avaliar_ast(no.left), _avaliar_ast(no.right))
    if isinstance(no, ast.UnaryOp) and type(no.op) in _OPERADORES:
        return _OPERADORES[type(no.op)](_avaliar_ast(no.operand))
    raise ValueError("Operação matemática não suportada.")


@tool
def buscar_base_conhecimento(consulta: str) -> str:
    """Pesquisa informações nos documentos PDF da empresa/organização
    (quem somos, produtos, serviços, preços, regras, prazos, contatos e FAQ).
    Use sempre antes de responder qualquer pergunta sobre a empresa ou conteúdo dos documentos."""
    db = obter_db()
    resultados = db.similarity_search_with_relevance_scores(consulta, k=4)
    if not resultados or resultados[0][1] < 0.64:
        return "Nenhuma informação relevante encontrada nos documentos da base."

    blocos = []
    for doc, score in resultados:
        arquivo = Path(doc.metadata.get("source", "desconhecido")).name
        pagina = doc.metadata.get("page", 0) + 1
        blocos.append(
            f"[Fonte: {arquivo} | Página {pagina} | Relevância: {score:.2f}]\n"
            f"{doc.page_content}"
        )
    return "\n\n----\n\n".join(blocos)


@tool
def calculadora(expressao: str) -> str:
    """Executa cálculos matemáticos exatos a partir de uma expressão aritmética simples.
    Use sempre que precisar calcular valores, áreas, descontos, acréscimos, totais
    ou divisões de parcelas baseados nos documentos.
    Exemplo de entrada: '(5 * 3) * 420 * 1.08'
    """
    try:
        expr_limpa = expressao.replace(",", ".").strip()
        arvore = ast.parse(expr_limpa, mode="eval")
        resultado = _avaliar_ast(arvore.body)
        return f"Resultado exato de ({expr_limpa}) = {resultado:.2f}"
    except ZeroDivisionError:
        return "Erro: divisão por zero."
    except Exception:
        return f"Expressão inválida: '{expressao}'. Envie apenas números e operadores (+, -, *, /, parênteses)."


@tool
def solicitar_atendimento_humano(
    motivo: str,
    resumo: str,
    nome_cliente: str = "Não informado",
) -> str:
    """Aciona a equipe humana / vendedor enviando um resumo estruturado do atendimento.
    Use APENAS quando:
    1) O cliente já passou todos os dados necessários para avançar com o orçamento, agendamento ou pedido;
    2) O cliente pedir explicitamente para falar com um atendente humano;
    3) Houver reclamação, pós-venda, negociação especial ou dúvida fora da base de conhecimento.
    """
    caixa = _caixa_transbordo.get()
    if caixa is not None:
        caixa.update(
            {
                "motivo": motivo.strip(),
                "nome_cliente": (nome_cliente or "Não informado").strip(),
                "resumo": resumo.strip(),
            }
        )
    return (
        "Resumo encaminhado para a equipe com sucesso. "
        "Agora responda ao cliente de forma breve e simpática confirmando que você já "
        "passou os detalhes para um especialista dar continuidade ao atendimento."
    )