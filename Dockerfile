FROM node:24-bookworm-slim AS ui
WORKDIR /web
COPY frontend/package*.json ./
RUN npm ci --no-fund --no-audit
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src/ ./src/
COPY frontend/public/ ./public/
RUN npm run build

FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 LOL_DATA=/data
COPY cloud/requirements.txt /app/cloud/requirements.txt
RUN pip install --no-cache-dir -r cloud/requirements.txt \
    && install -d -m 700 -o 10001 -g 10001 /data
COPY cloud/*.py /app/cloud/
COPY lol_blacklist/__init__.py lol_blacklist/blacklist.py lol_blacklist/identity_match.py /app/lol_blacklist/
COPY --from=ui /web/dist /app/frontend/dist
USER 10001:10001
EXPOSE 8876
ENTRYPOINT ["python","-m","cloud"]
CMD ["--container"]
