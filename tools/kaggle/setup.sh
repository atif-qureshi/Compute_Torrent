#!/usr/bin/env bash
# Build the pinned Petals runtime in its own Python 3.10, matching the Docker images.
# The notebook's own Python is too new for these pins.
set -euo pipefail
VENV="${1:-/tmp/ct-venv}"
python3 -m pip install -q uv
python3 -m uv venv -p 3.10 "$VENV"
python3 -m uv pip install -q --python "$VENV/bin/python" 'setuptools<72' grpcio-tools
# The default Linux torch 2.2.2 wheel on PyPI includes CUDA 12.1.
python3 -m uv pip install -q --python "$VENV/bin/python" torch==2.2.2
python3 -m uv pip install -q --python "$VENV/bin/python" --no-build-isolation 'numpy<2' websockets==13.1 psutil \
  'petals @ git+https://github.com/bigscience-workshop/petals.git@22afba627a7eb4fcfe9418c49472c6a51334b8ac'
"$VENV/bin/python" -c 'import torch, petals; print("torch", torch.__version__, "CUDA", torch.cuda.is_available())'
