# 合同智能审核系统 · Web 可视化界面（命题 A24）
# 无第三方依赖即可启动（stdlib http.server + 内存/SQLite 存储）。
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    TZ=Asia/Shanghai

WORKDIR /app

# 可选增强（默认不装，保持"零依赖可跑"）：
#   RUN pip install --no-cache-dir pypdf            # .pdf 文本层解析
#   RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-chi-sim \
#       && pip install --no-cache-dir pillow pytesseract && rm -rf /var/lib/apt/lists/*

COPY contract_review/ /app/contract_review/
COPY webapp/ /app/webapp/
COPY data/ /app/data/

RUN mkdir -p /app/out && useradd -m -u 10001 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status==200 else 1)"

CMD ["python", "-m", "webapp.server", "--host", "0.0.0.0", "--port", "8000"]
