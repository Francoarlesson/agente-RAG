import shutil
import time
from pathlib import Path
from dotenv import load_dotenv
from langchain_community.document_loaders import PyPDFDirectoryLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_chroma import Chroma
from langchain_google_genai import GoogleGenerativeAIEmbeddings

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
PASTA_BASE = str(BASE_DIR / "base")
CAMINHO_DB = str(BASE_DIR / "db")
EMBEDDING_MODEL = "models/gemini-embedding-001"
TAMANHO_LOTE = 80  # fica abaixo do limite gratuito de 100/minuto
PAUSA_SEGUNDOS = 65


def criar_db():
    documentos = carregar_documentos()
    if not documentos:
        print(f"Nenhum PDF encontrado em {PASTA_BASE}")
        return
    chunks = dividir_chunks(documentos)
    vetorizar_chunks(chunks)


def carregar_documentos():
    carregador = PyPDFDirectoryLoader(PASTA_BASE, glob="*.pdf")
    return carregador.load()


def dividir_chunks(documentos):
    separador = RecursiveCharacterTextSplitter(
        chunk_size=1200,
        chunk_overlap=200,
        length_function=len,
        add_start_index=True,
    )
    chunks = separador.split_documents(documentos)
    print(f"Total de chunks criados: {len(chunks)}")
    return chunks


def vetorizar_chunks(chunks):
    shutil.rmtree(CAMINHO_DB, ignore_errors=True)
    embeddings = GoogleGenerativeAIEmbeddings(model=EMBEDDING_MODEL)

    db = Chroma(
        embedding_function=embeddings,
        persist_directory=CAMINHO_DB,
        collection_metadata={"hnsw:space": "cosine"},
    )

    total = len(chunks)
    for inicio in range(0, total, TAMANHO_LOTE):
        fim = min(inicio + TAMANHO_LOTE, total)
        lote = chunks[inicio:fim]
        print(f"Vetorizando chunks {inicio + 1} até {fim} de {total}...")
        db.add_documents(lote)

        if fim < total:
            print(f"Aguardando {PAUSA_SEGUNDOS}s para respeitar o limite gratuito...")
            time.sleep(PAUSA_SEGUNDOS)

    print("Banco de dados criado com sucesso em:", CAMINHO_DB)


if __name__ == "__main__":
    criar_db()
