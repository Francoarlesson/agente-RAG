# Agente Universal RAG com Ferramentas (LangChain + Gemini + Streamlit)

Assistente de IA **white-label** (agnóstico de nicho) que assume a identidade, regras de negócio, catálogo e políticas **exclusivamente a partir dos documentos PDF** fornecidos na base de conhecimento. Para mudar o ramo de atuação da empresa, basta trocar os arquivos PDF e atualizar o banco vetorial — sem alterar o código-fonte.

---

## Arquitetura e Stack

| Camada | Tecnologia | Função no projeto |
| :--- | :--- | :--- |
| **LLM (Raciocínio e Tool Calling)** | Google Gemini (`gemini-3.5-flash-lite`, `thinking_level="minimal"`) | Decide autonomamente quando responder direto, consultar documentos ou acionar cálculos |
| **Embeddings** | Google Gemini (`models/gemini-embedding-001`) | Converte chunks de texto e perguntas em vetores semânticos |
| **Banco Vetorial** | ChromaDB (`hnsw:space: cosine`) | Armazena vetores localmente em `db/` e executa busca por similaridade |
| **Orquestração** | LangChain (`langchain-core`, `langchain-google-genai`, `langchain-chroma`) | Carregamento de PDFs, chunking, histórico e loop de ferramentas |
| **Interface Web** | Streamlit | Chat no navegador com upload de PDFs, reindexação ao vivo e painel de auditoria |
| **Segurança e Ambiente** | Python `.venv` + `python-dotenv` | Isolamento de dependências e proteção da `GOOGLE_API_KEY` fora do código |

---

## Estrutura do Projeto

```text
agente-RAG/
├── base/                 # PDFs da empresa/cliente atual
├── db/                   # Banco vetorial ChromaDB (gerado automaticamente)
├── criar_db.py           # Fase de ingestão: lê PDFs, faz chunking e vetoriza em lotes
├── ferramentas.py        # Ferramentas universais do agente (RAG + Calculadora AST)
├── agente.py             # Interface do agente universal via terminal (CLI)
├── app.py                # Interface web no navegador (Streamlit) com upload de PDFs
├── main.py               # Pipeline RAG fixo inicial (mantido para referência/estudo)
├── requirements.txt      # Dependências exatas do projeto
├── .env                  # Chave GOOGLE_API_KEY (nunca versionar)
└── .gitignore            # Regras de exclusão do Git