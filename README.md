# Agente Universal RAG para WhatsApp (FastAPI + LangChain + Gemini + Evolution API)

Assistente de IA **white-label** (agnóstico de nicho) pronto para produção no WhatsApp. O agente assume a identidade, catálogo, regras de negócio, preços e políticas da empresa **exclusivamente a partir dos documentos PDF** fornecidos na base de conhecimento — para mudar o ramo de atuação, basta substituir os arquivos PDF e reindexar o banco vetorial, sem alterar o código-fonte.

---

## Principais Funcionalidades

### Inteligência & RAG
* **Busca Semântica (RAG):** consulta obrigatória em documentos PDF vetorizados no ChromaDB com similaridade de cosseno, bloqueando alucinações e conhecimento externo.
* **Tool Calling Autônomo:** decide quando responder diretamente (saudações), buscar informações na base (`buscar_base_conhecimento`) ou executar cálculos determinísticos com segurança via AST (`calculadora`).
* **Persona Calibrada para WhatsApp:** prompt com *few-shot* e revisão de concisão para respostas curtas, naturais, sem listas robotizadas e formatadas para leitura rápida no celular.

### Atendimento Real no WhatsApp (Multimodal & Guardrails)
* **Transcrição Nativa de Áudios:** baixa áudios via Evolution API em base64 e transcreve diretamente com o Gemini, sem necessidade de serviços pagos externos.
* **Tratamento de Fotos e Vídeos:** reconhece envio de mídias (com ou sem legenda), agrupa múltiplos envios e mantém contexto no histórico do atendimento.
* **Agrupamento de Mensagens (*Debounce*):** aguarda uma janela configurável (padrão `8s`) para consolidar mensagens picadas, áudios e fotos em uma única chamada ao motor RAG.
* **Status *Digitando...*:** dispara presença (`composing`/`paused`) em paralelo na Evolution API enquanto a resposta é gerada.
* **Human Takeover Híbrido (48h + Permanente):** detecta automaticamente quando um atendente humano responde pelo celular (`fromMe`), pausa o bot em janela renovável de 48 horas, consulta histórico recente na inicialização e suporta lista de pausa permanente persistida em disco (`dados/estado_atendimento.json`).
* **Controle Operacional pelo Próprio WhatsApp:** comandos enviados no chat *"Você mesmo"* (`#status`, `#pausar`, `#fixar`, `#bot`) e rotas administrativas REST (`/admin/*`).
* **Modo Teste (*Whitelist*) e Proteções:** trava opcional por `NUMEROS_TESTE` no `.env`, deduplicação de webhooks e descarte de mensagens antigas em reconexões.

---

## Arquitetura e Stack

| Camada | Tecnologia | Função no projeto |
| :--- | :--- | :--- |
| **LLM & Transcrição** | Google Gemini (`gemini-3.5-flash-lite`, `thinking_level="minimal"`) | Raciocínio, *tool calling*, geração de respostas e transcrição de áudios |
| **Embeddings** | Google Gemini (`models/gemini-embedding-001`) | Vetorização semântica dos chunks de PDFs e perguntas |
| **Banco Vetorial** | ChromaDB (`hnsw:space: cosine`) | Armazenamento local persistente em `db/` e busca por similaridade |
| **Orquestração** | LangChain (`langchain-core`, `langchain-google-genai`, `langchain-chroma`) | Ingestão de PDFs, chunking, memória de sessão e loop de ferramentas |
| **Backend & Webhooks** | FastAPI + Uvicorn + HTTPX | API assíncrona, webhooks (Evolution API / Meta Cloud API), *debounce* e rotas `/admin` |
| **Gateway WhatsApp** | Evolution API (`v2.3.8`) + PostgreSQL 15 + Redis 7 | Conexão com WhatsApp Web, persistência de sessões/mensagens e cache |
| **Interface Web** | Streamlit | Painel para upload de PDFs, reindexação ao vivo com recarga da API e testes |
| **Infraestrutura** | Docker + Docker Compose | Orquestração de 5 containers em rede isolada pronta para deploy 24/7 em VPS Linux |

---

## Fluxo de Atendimento

```text
Cliente (Texto / Áudio / Foto)
        │
        ▼
  Evolution API (Docker) ──► Webhook POST /webhook/evolution (FastAPI)
                                        │
                      ┌─────────────────┴─────────────────┐
                      ▼                                   ▼
            Humano respondeu?                    Filtro + Debounce (8s)
         Pausa bot 48h (JSON)                (Transcreve áudio / agrupa mídia)
                                                          │
                                                          ▼
                                             Status "digitando..." + Motor RAG
                                              (ChromaDB + Gemini + Calculadora)
                                                          │
                                                          ▼
                                              Resposta enviada via Evolution API
```

---

## Estrutura do Projeto

```text
agente-RAG/
├── base/                         # PDFs da empresa/cliente atual (volume persistente)
├── db/                           # Banco vetorial ChromaDB (volume persistente)
├── dados/
│   └── estado_atendimento.json   # Persistência das pausas (48h e permanentes)
├── api.py                        # Backend FastAPI, webhooks, debounce, áudio e Human Takeover
├── motor.py                      # Núcleo do agente RAG, system prompt e gestão de histórico
├── ferramentas.py                # Ferramentas do agente (busca no ChromaDB + Calculadora AST)
├── criar_db.py                   # Pipeline de ingestão: leitura de PDFs, chunking e vetorização
├── app.py                        # Painel Streamlit para gestão da base PDF e chat de testes
├── Dockerfile                    # Imagem Python compartilhada entre FastAPI e Streamlit
├── docker-compose.yml            # Stack unificada (Evolution API, Postgres, Redis, API e Streamlit)
├── .dockerignore                 # Exclusões do contexto de build do Docker
├── requirements.txt              # Dependências Python congeladas
├── .env                          # Variáveis sensíveis (nunca versionar)
└── .gitignore                    # Regras de exclusão do Git
```

---

## Configuração do Ambiente (`.env`)

Crie um arquivo `.env` na raiz do projeto com as variáveis abaixo:

```env
# Google Gemini
GOOGLE_API_KEY=sua_chave_google_gemini

# Evolution API & Banco
EVOLUTION_URL=http://localhost:8080
EVOLUTION_API_KEY=defina_uma_chave_forte
EVOLUTION_INSTANCE=agente-rag
POSTGRES_USER=evolution
POSTGRES_PASSWORD=defina_uma_senha_forte
POSTGRES_DB=evolution

# Regras de Atendimento
PAUSA_HUMANA_HORAS=48
DEBOUNCE_SEGUNDOS=8
MAX_IDADE_MENSAGEM_SEGUNDOS=90
DIGITANDO_MIN_SEGUNDOS=1.5
DIGITANDO_MAX_MS=6000

# Modo Teste (preencha números separados por vírgula para testar; deixe vazio em produção)
NUMEROS_TESTE=

# Fallback opcional: WhatsApp Cloud API (Meta)
WHATSAPP_TOKEN=
WHATSAPP_PHONE_NUMBER_ID=
WEBHOOK_VERIFY_TOKEN=meu_token_secreto
```

---

## Como Executar

### 1. Modo Produção / VPS (Docker Compose unificado)

Sobe todos os 5 serviços (`evolution-api`, `postgres`, `redis`, `agente_api` e `agente_streamlit`) na mesma rede privada `rede_agente`, com portas vinculadas a `127.0.0.1` para acesso seguro via túnel SSH:

```bash
docker compose up -d --build
```

Para acessar os painéis de uma VPS remota sem expor portas na internet:

```bash
ssh -L 8080:127.0.0.1:8080 -L 8501:127.0.0.1:8501 -L 8000:127.0.0.1:8000 usuario@IP_DA_VPS
```

* **Evolution Manager:** `http://localhost:8080/manager` (configure o webhook da instância para `http://agente_api:8000/webhook/evolution`, evento `MESSAGES_UPSERT`).
* **Painel Streamlit (PDFs):** `http://localhost:8501`
* **Swagger FastAPI:** `http://localhost:8000/docs`

### 2. Modo Desenvolvimento Local (Python `.venv`)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Iniciar o backend FastAPI
uvicorn api:app --reload --host 0.0.0.0 --port 8000

# Iniciar o painel Streamlit (em outro terminal)
streamlit run app.py
```

---

## Comandos Administrativos

### Pelo WhatsApp (chat "Você mesmo" do número conectado)

| Comando | Ação |
| :--- | :--- |
| `#status` | Exibe se o modo teste está ativo e lista os números pausados |
| `#pausar 31999990000` | Pausa o agente por 48h para o número informado |
| `#fixar 31999990000` | Adiciona o número à pausa permanente (clientes em obra, fornecedores, contatos pessoais) |
| `#bot 31999990000` | Reativa o atendimento automático imediatamente para o número |

### Rotas REST principais (`api.py`)

* `GET /health` — Status da API e indicador do modo teste.
* `POST /chat` — Simulação direta do agente via JSON (`telefone`, `mensagem`).
* `DELETE /chat/{telefone}` — Limpa o histórico em memória de uma sessão.
* `GET /admin/pausados` — Lista pausas temporárias e permanentes ativas.
* `POST /admin/pausar/{telefone}?permanente=false` — Pausa temporária ou permanente.
* `POST /admin/reativar/{telefone}` — Remove a pausa de um número.
* `POST /admin/recarregar` — Recarrega o banco vetorial ChromaDB e limpa históricos sem reiniciar o servidor.