#!/bin/sh
# Install optional eraser models separately from the existing app environment.
set -eu
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! command -v uv >/dev/null; then
  echo "Install uv to set up the Python 3.11 model environment."
  exit 1
fi
if [ ! -x .eraser-venv/bin/python ]; then uv venv --python 3.11 .eraser-venv; fi
python=.eraser-venv/bin/python
uv pip install --python "$python" -r requirements.txt easyocr torch torchvision
mkdir -p .eraser-models
"$python" - <<'PY'
from pathlib import Path
from urllib.request import urlretrieve
import easyocr
import torch
easyocr.Reader(["en"], gpu=False, detect_network="craft")
directory = Path(".eraser-models")
path = directory / "big-lama.pt"
if not path.exists():
    partial = directory / "big-lama.part"
    urlretrieve("https://github.com/enesmsahin/simple-lama-inpainting/releases/download/v0.1.0/big-lama.pt", partial)
    torch.jit.load(str(partial), map_location="cpu")
    partial.replace(path)
PY
if [ "${1:-}" = "--diffusion" ]; then
  uv pip install --python "$python" diffusers transformers accelerate safetensors
  "$python" - <<'PY'
from diffusers import StableDiffusionInpaintPipeline
from pathlib import Path
model = StableDiffusionInpaintPipeline.from_pretrained("stable-diffusion-v1-5/stable-diffusion-inpainting")
target = Path(".eraser-models/sd-inpaint")
model.save_pretrained(target)
PY
fi
touch .eraser-venv/.ready
echo "Eraser models installed. Restart Framecraft to use them."
