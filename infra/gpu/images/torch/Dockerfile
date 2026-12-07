# The slim PyTorch image: training from scratch and scoring. Layers run from what changes least to
# what changes most, so bumping a library rebuilds only the layers above torch. torch's wheels
# bring the CUDA runtime, so the box needs only the NVIDIA driver and the container toolkit.
FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
COPY --from=ghcr.io/astral-sh/uv:0.13.12@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb /uv /uvx /bin/
# A job adds packages with `uv pip install` into this Python. run-job sets UV_CONSTRAINT to
# constraint.txt, so a package that needs another torch or CUDA is refused, not installed.
ENV UV_SYSTEM_PYTHON=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 HF_HUB_DISABLE_TELEMETRY=1
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=torch.txt,target=/tmp/torch.txt \
    uv pip install --require-hashes -r /tmp/torch.txt
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=libs.txt,target=/tmp/libs.txt \
    uv pip install --require-hashes -r /tmp/libs.txt
COPY constraint.txt /etc/pip/constraint.txt
WORKDIR /workspace
