# 1. Base Linux Debian enxuta já com Python 3.12 (muito menor que a imagem completa)
FROM python:3.12-slim

# 2. Evita criar arquivos .pyc e força os logs (print) a aparecerem na hora no "docker logs"
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=America/Sao_Paulo

# 3. Define a pasta interna onde o código vai morar dentro do container
WORKDIR /app

# 4. Dependências mínimas de sistema para compilar bibliotecas nativas (ex.: ChromaDB/hnswlib)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    && rm -rf /var/lib/apt/lists/*

# 5. Copia e instala APENAS as bibliotecas primeiro (aproveita o cache do Docker!)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 6. Só agora copia os seus arquivos .py (se você editar o api.py, não reinstala tudo)
COPY *.py ./
COPY .streamlit ./.streamlit

# 7. Garante que as pastas de dados existam dentro do container
RUN groupadd -g 1001 appuser \
    && useradd -u 1001 -g 1001 -m -s /bin/bash appuser \
    && mkdir -p /app/base /app/db /app/dados \
    && chown -R appuser:appuser /app

USER appuser

# 8. Comando padrão (sobrescrito no docker-compose para o container do Streamlit)
CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000"]
