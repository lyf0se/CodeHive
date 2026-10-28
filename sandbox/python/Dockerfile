FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN useradd --create-home --shell /bin/bash runner \
    && python -m pip install --no-cache-dir "pytest==8.3.4" "pytest-cov==5.0.0"

USER runner
WORKDIR /workspace

CMD ["python", "-m", "pytest", "-q"]
