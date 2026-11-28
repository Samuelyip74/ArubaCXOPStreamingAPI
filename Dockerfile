FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml .
COPY cxop cxop
RUN pip install --no-cache-dir . && useradd --uid 10001 --no-create-home collector
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/config/plugins
USER 10001:10001
CMD ["python", "-m", "cxop.service"]
