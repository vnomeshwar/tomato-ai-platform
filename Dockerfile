FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home tomato && mkdir -p /app/data && chown tomato:tomato /app/data
COPY gateway gateway
COPY control_plane control_plane
COPY trace_worker trace_worker
COPY eval_runner eval_runner
COPY refund_agent refund_agent
COPY deployment deployment
USER tomato
EXPOSE 8000
CMD ["python", "-m", "deployment.start"]
