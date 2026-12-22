FROM node:22-alpine AS frontend
WORKDIR /build
COPY frontend/package*.json ./
RUN npm ci --no-fund --no-audit
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY quant/ quant/
COPY --from=frontend /build/dist frontend/dist
USER 10001
CMD ["python","-m","uvicorn","quant.main:app","--host","0.0.0.0","--port","8765","--workers","1"]
