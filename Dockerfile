FROM python:3.12-slim-trixie

# CUPS with the driverless filters: converts ClogBot's PDF test page to the raster
# formats inkjets accept (PWG raster, URF). Drivers for USB/legacy printers come later.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      cups cups-daemon cups-client cups-filters ghostscript poppler-utils tzdata \
 && rm -rf /var/lib/apt/lists/*

COPY docker/cupsd.conf docker/cups-files.conf /etc/cups/

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . && rm -rf /root/.cache

# No CLOGBOT_CONFIG_DIR here: ClogBot picks /config on its own, or /data inside Home
# Assistant, the only folder Home Assistant keeps across updates and backs up.
ENV PYTHONUNBUFFERED=1
VOLUME /config
EXPOSE 8080

HEALTHCHECK --interval=1m --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=4).status == 200 else 1)"

CMD ["clogbot"]
