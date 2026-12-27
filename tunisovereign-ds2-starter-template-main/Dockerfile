FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app:/app/backend:/app/protos

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && python -c "import solcx; solcx.install_solc('0.8.20')"

COPY . .
EXPOSE 8000 8501 50051
CMD ["streamlit", "run", "dashboard/streamlit_command_center.py", "--server.port=8501", "--server.address=0.0.0.0"]
