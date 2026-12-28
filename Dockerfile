FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Seoul \
    DB_PATH=/data/hanja_dict.db

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY server.py ./
COPY index.html ./

RUN mkdir -p /data
VOLUME ["/data"]
EXPOSE 8090

CMD ["gunicorn", "-w", "2", "-b", "0.0.0.0:8090", "server:app"]
