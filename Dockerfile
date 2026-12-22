FROM python:3.12-slim

WORKDIR /app
COPY requirements-old.txt .
RUN pip install --no-cache-dir -r requirements-old.txt

COPY rag.py app.py ./
COPY docs ./docs

# Ollama runs on the host machine, not inside the container
ENV OLLAMA_HOST=http://host.docker.internal:11434
ENV RAG_DEBUG=0

EXPOSE 8501
CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0"]
