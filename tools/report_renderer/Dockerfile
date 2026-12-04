FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 libreoffice-writer libreoffice-impress fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home renderer \
    && install -d -m 0700 -o 1000 -g 1000 /var/lib/report-pdf-exchange
COPY adminapp/backend/scripts/report_render_worker.py /opt/report_render_worker.py
USER 1000:1000
ENV PYTHONDONTWRITEBYTECODE=1
CMD ["python3", "/opt/report_render_worker.py"]