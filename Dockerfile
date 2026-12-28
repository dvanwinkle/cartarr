FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends 7zip mame-tools && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir -r requirements.txt && mkdir /config && chown 10001:10001 /config
COPY app.py dats.py inventory.py local.py packed.py worker.py services.py dashboard.html ui.js style.css LICENSE ./
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 BIND=0.0.0.0 PORT=7879 DB=/config/cartarr.sqlite DOWNLOADS=/downloads INBOX=/inbox
USER 10001:10001
EXPOSE 7879
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD ["python","-c","import urllib.request; urllib.request.urlopen('http://127.0.0.1:7879/health',timeout=3)"]
CMD ["python","app.py"]
