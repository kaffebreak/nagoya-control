FROM python:3.12-slim

# 日本時間で動かす。入航予定の月日には年が無く「今日」を起点に推定するため、
# UTC のままだと日付が9時間ずれて判定がずれる。
ENV TZ=Asia/Tokyo \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    APP_MOUNT_PATH=/nagoya-control \
    HARBOR_STATE_DIR=/app/state \
    COLLECT_SNAPSHOTS=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
 && echo $TZ > /etc/timezone \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY harbor/ ./harbor/
COPY data/ ./data/
COPY web/ ./web/

# 収集した信号スナップショットと学習した所要時間の置き場（ボリュームを当てる）
RUN useradd --create-home --uid 1000 app \
 && mkdir -p /app/state/snapshots \
 && chown -R app:app /app/state
USER app

EXPOSE 8000

# / はマウント位置へリダイレクトするので、APP_MOUNT_PATH を問わずこれで確認できる
HEALTHCHECK --interval=60s --timeout=10s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=8)"

CMD ["uvicorn", "harbor.server:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
