import ast
import operator
from contextvars import ContextVar, Token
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
_dbs: dict[str, Chroma] = {}

# Contextos isolados por requisição/thread (nunca expostos ao LLM)
_empresa_id_atual: ContextVar[int | None] = ContextVar("empresa_id_atual", default=None)
_caixa_transbordo: ContextVar[dict | None] = ContextVar("caixa_transbordo", default=None)


def nome_collection(empresa_id: int) -> str:
    return f"empresa_{int(empresa_id)}"


def definir_empresa_atual(empresa_id: int) -> Token:
    """Fixa o tenant ativo na requisição atual."""
    return _empresa_id_atual.set(int(empresa_id))


def resetar_empresa_atual(token: Token) -> None:
    """Restaura o contexto do tenant ao final da requisição."""
    _empresa_id_atual.reset(token)


def iniciar_captura_transbordo() -> dict:
    """Inicializa um dicionário isolado para capturar eventual transbordo na chamada atual."""
    caixa: dict = {}
    _caixa_transbordo.set(caixa)
    return caixa


def obter_db(empresa_id: int) -> Chroma:
    """Abre (e mantém em cache) exclusivamente a collection ChromaDB da empresa informada."""
    colecao = nome_collection(empresa_id)
    if colecao not in _dbs:
        _dbs[colecao] = Chroma(
            collection_name=colecao,
            persist_directory=CAMINHO_DB,
            embedding_function=_embeddings,
            collection_metadata={"hnsw:space": "cosine"},
        )
    return _dbs[colecao]


def recarregar_db(empresa_id: int | None = None) -> None:
    """Descarta do cache apenas a collection da empresa atualizada (ou todas se None)."""
    if empresa_id is not None:
        _dbs.pop(nome_collection(empresa_id), None)
    else:
        _dbs.clear()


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
    empresa_id = _empresa_id_atual.get()
    if empresa_id is None:
        return "Erro interno: contexto da empresa não definido para consulta."

    db = obter_db(empresa_id)
    total_docs = db._collection.count()
    if total_docs == 0:
        return "Nenhuma informação relevante encontrada nos documentos da base."

    resultados = db.similarity_search_with_relevance_scores(
        consulta,
        k=min(4, total_docs),
    )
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
