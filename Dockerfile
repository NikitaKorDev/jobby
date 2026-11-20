# syntax=docker/dockerfile:1

# Stage 1: build the web UI.
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json web/.npmrc ./
RUN npm ci
COPY web/ ./
RUN npm run build

# Stage 2: the Python app, serving the built UI.
FROM python:3.14-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    JOBBY_API_HOST=0.0.0.0 \
    JOBBY_OPEN_BROWSER=0
WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
COPY --from=web /web/dist web/dist

# Run unprivileged. data/ is created here so a new volume mounted on it
# inherits this ownership.
RUN useradd --create-home --uid 1000 jobby \
    && mkdir -p data resumes \
    && chown -R jobby:jobby data resumes samples
USER jobby

EXPOSE 8000
CMD ["python", "main.py"]
