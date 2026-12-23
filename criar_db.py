import sys
import time
from pathlib import Path

import chromadb
from dotenv import load_dotenv
from langchain_chroma import Chroma
from langchain_community.document_loaders import PyPDFLoader
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

from database import SessionLocal
from ferramentas import CAMINHO_DB, EMBEDDING_MODEL, nome_collection, recarregar_db
from models import Documento, Empresa

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
PASTA_BASE_RAIZ = BASE_DIR / "base"
TAMANHO_LOTE = 80  # fica abaixo do limite gratuito de 100/minuto
PAUSA_SEGUNDOS = 65


def pasta_base_empresa(empresa_id: int) -> Path:
    pasta = PASTA_BASE_RAIZ / f"empresa_{int(empresa_id)}"
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


def _apagar_collection_empresa(empresa_id: int) -> None:
    """Remove apenas a collection da empresa alvo, preservando todos os outros tenants."""
    colecao = nome_collection(empresa_id)
    recarregar_db(empresa_id)
    Path(CAMINHO_DB).mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=CAMINHO_DB)
    try:
        client.delete_collection(name=colecao)
    except Exception:
        # Collection ainda não existia — segue normalmente
        pass


def _sincronizar_documentos_postgres(empresa_id: int, resumo_arquivos: list[dict]) -> None:
    db = SessionLocal()
    try:
        db.query(Documento).filter(Documento.empresa_id == empresa_id).delete()
        for item in resumo_arquivos:
            db.add(
                Documento(
                    empresa_id=empresa_id,
                    nome_arquivo=item["nome_arquivo"],
                    caminho_arquivo=item["caminho_arquivo"],
                    total_chunks=item["total_chunks"],
                    status="ativo",
                )
            )
        db.commit()
    finally:
        db.close()


def criar_db(empresa_id: int = 1) -> dict:
    """Indexa todos os PDFs de uma empresa específica em sua collection isolada no ChromaDB."""
    empresa_id = int(empresa_id)

    db_sql = SessionLocal()
    try:
        empresa = db_sql.get(Empresa, empresa_id)
        if not empresa:
            raise ValueError(f"Empresa id={empresa_id} não encontrada no PostgreSQL.")
    finally:
        db_sql.close()

    pasta = pasta_base_empresa(empresa_id)
    arquivos_pdf = sorted(pasta.glob("*.pdf"))

    if not arquivos_pdf:
        _apagar_collection_empresa(empresa_id)
        _sincronizar_documentos_postgres(empresa_id, [])
        print(f"[Empresa {empresa_id}] Nenhum PDF em {pasta}. Collection limpa.")
        return {"empresa_id": empresa_id, "arquivos": 0, "chunks": 0}

    separador = RecursiveCharacterTextSplitter(
        chunk_size=1200,
        chunk_overlap=200,
        length_function=len,
        add_start_index=True,
    )

    todos_chunks = []
    resumo_arquivos = []

    for pdf_path in arquivos_pdf:
        paginas = PyPDFLoader(str(pdf_path)).load()
        chunks_arquivo = separador.split_documents(paginas)
        for chunk in chunks_arquivo:
            chunk.metadata["empresa_id"] = empresa_id
            chunk.metadata["source"] = pdf_path.name
        todos_chunks.extend(chunks_arquivo)
        resumo_arquivos.append(
            {
                "nome_arquivo": pdf_path.name,
                "caminho_arquivo": str(pdf_path.relative_to(BASE_DIR)),
                "total_chunks": len(chunks_arquivo),
            }
        )

    print(f"[Empresa {empresa_id}] Arquivos: {len(arquivos_pdf)} | Total de chunks: {len(todos_chunks)}")

    _apagar_collection_empresa(empresa_id)

    embeddings = GoogleGenerativeAIEmbeddings(model=EMBEDDING_MODEL)
    colecao = nome_collection(empresa_id)
    vectorstore = Chroma(
        collection_name=colecao,
        embedding_function=embeddings,
        persist_directory=CAMINHO_DB,
        collection_metadata={"hnsw:space": "cosine"},
    )

    total = len(todos_chunks)
    for inicio in range(0, total, TAMANHO_LOTE):
        fim = min(inicio + TAMANHO_LOTE, total)
        lote = todos_chunks[inicio:fim]
        print(f"[Empresa {empresa_id}] Vetorizando chunks {inicio + 1} até {fim} de {total}...")
        vectorstore.add_documents(lote)

        if fim < total:
            print(f"Aguardando {PAUSA_SEGUNDOS}s para respeitar o limite gratuito...")
            time.sleep(PAUSA_SEGUNDOS)

    recarregar_db(empresa_id)
    _sincronizar_documentos_postgres(empresa_id, resumo_arquivos)
    print(f"[Empresa {empresa_id}] Collection '{colecao}' criada com sucesso em {CAMINHO_DB}")

    return {
        "empresa_id": empresa_id,
        "collection": colecao,
        "arquivos": len(arquivos_pdf),
        "chunks": total,
    }


if __name__ == "__main__":
    alvo = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    criar_db(alvo)
