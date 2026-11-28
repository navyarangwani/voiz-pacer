FROM python:3.14-slim
WORKDIR /app
RUN useradd --create-home --uid 10001 pacer
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY pacer ./pacer
RUN chown -R pacer:pacer /app
USER pacer
CMD ["python", "-m", "pacer.main"]
