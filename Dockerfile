# vāk — single container: FastAPI backend + production frontend bundle.
# Sized for Render's free web service (512MB RAM): no Kokoro model, TTS is
# Cartesia when keyed, else Edge-TTS. Data lives in Turso, not on disk.

FROM python:3.12-slim

RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    ENVIRONMENT=production \
    WEB_DIR=dist_web \
    USE_LOCAL_TTS=false \
    PORT=10000
WORKDIR $HOME/app

COPY --chown=user backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir --user -r backend/requirements.txt

COPY --chown=user backend backend
COPY --chown=user web_test web_test
COPY --chown=user deploy/build_frontend.py deploy/build_frontend.py

# Production frontend with the dev auth bypass stripped
RUN python deploy/build_frontend.py --prod --src web_test --out dist_web

WORKDIR $HOME/app/backend
EXPOSE 10000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --ws-max-size 5242880 --proxy-headers --forwarded-allow-ips='*'"]
