# vāk — single container: FastAPI backend + production frontend bundle.
# Built for Hugging Face Spaces (Docker SDK): runs as uid 1000, serves on 7860.

FROM python:3.12-slim

RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    ENVIRONMENT=production \
    WEB_DIR=dist_web \
    PORT=7860
WORKDIR $HOME/app

COPY --chown=user backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir --user -r backend/requirements.txt

COPY --chown=user backend backend
COPY --chown=user web_test web_test
COPY --chown=user deploy/build_frontend.py deploy/build_frontend.py

# Production frontend (dev auth bypass stripped), and Kokoro TTS model baked in
RUN python deploy/build_frontend.py --prod --src web_test --out dist_web \
 && cd backend && python -c "from app.voice.tts import KokoroTTS; KokoroTTS()"

WORKDIR $HOME/app/backend
EXPOSE 7860
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --ws-max-size 5242880 --proxy-headers --forwarded-allow-ips='*'"]
