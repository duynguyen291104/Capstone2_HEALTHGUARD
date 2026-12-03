FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLCONFIGDIR=/tmp/matplotlib

WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 libportaudio2 \
    && rm -rf /var/lib/apt/lists/*

# Use the CPU wheel so the image can run without a CUDA runtime or GPU.
RUN pip install --no-cache-dir --no-deps --index-url https://download.pytorch.org/whl/cpu torch==2.11.0+cpu

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . mediapipe==0.10.35 \
    && pip check

COPY healthguard_service.py .
COPY configs ./configs
COPY artifacts/urfd_preview_gru/best.pt ./artifacts/urfd_preview_gru/best.pt
COPY data/models/pose_landmarker_full.task ./data/models/pose_landmarker_full.task

RUN useradd --create-home appuser
USER appuser

EXPOSE 8001
CMD ["python", "healthguard_service.py"]
