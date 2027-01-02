FROM python:3.10-slim@sha256:6ff506466f8b1e981719b468cc0023b8ef000b983cdec0eafe119d01f379e31d

RUN apt-get update && apt-get install -y --no-install-recommends \
    git libgomp1 ca-certificates curl && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

ENV PIP_TRUSTED_HOST="pypi.org pypi.python.org files.pythonhosted.org download.pytorch.org" \
    PIP_TIMEOUT=600 \
    PIP_RETRIES=20

RUN pip install --no-cache-dir --upgrade pip 'setuptools<72'

RUN pip install --no-cache-dir torch==2.2.2 --extra-index-url https://download.pytorch.org/whl/cpu

RUN pip install --no-cache-dir 'setuptools<72' grpcio-tools

COPY bitsandbytes-0.41.1-py3-none-any.whl /tmp/
RUN pip install --no-cache-dir /tmp/bitsandbytes-0.41.1-py3-none-any.whl && rm /tmp/bitsandbytes-0.41.1-py3-none-any.whl

RUN pip install --no-cache-dir --no-build-isolation 'numpy<2' \
    'petals @ git+https://github.com/bigscience-workshop/petals.git@22afba627a7eb4fcfe9418c49472c6a51334b8ac'

ENV HF_HOME=/cache/huggingface PETALS_CACHE=/cache/petals PYTHONUNBUFFERED=1 HF_HUB_DISABLE_XET=1

RUN pip install --no-cache-dir websockets==13.1
COPY gateway.py generate_job.py worker.py bootstrap_probe.py layer_server.py relay_transport.py route_selection.py capacity_probe.py model_adapter.py ./
EXPOSE 8002 31330 31331
CMD ["python", "/app/gateway.py"]
