# Vissim result receiver (tools/vissim_result_receiver.py) as a container: consumes the PTV Vissim results and 3D replay
# pages from RabbitMQ, keeps them in /data and serves them on port 8780. The simulation itself runs on the Windows PC
# with PTV Vissim (vissim_queue_worker.py), not in Docker. Build and run: compose.yaml in this folder.
FROM python:3.13-slim

# TZ: India Standard Time in POSIX form (UTC+5:30, no daylight saving), which needs no time zone database
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=IST-5:30 \
    VISSIM_RESULTS_DIR=/data

RUN pip install --no-cache-dir "pika==1.4.1" \
    && useradd --system --user-group --uid 10001 --home-dir /nonexistent --shell /usr/sbin/nologin receiver \
    && mkdir /data \
    && chown receiver:receiver /data

WORKDIR /app
COPY vissim_result_receiver.py .

USER receiver
EXPOSE 8780
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8780/health', timeout=4)"]
ENTRYPOINT ["python", "/app/vissim_result_receiver.py"]
CMD ["--serve", "8780"]
