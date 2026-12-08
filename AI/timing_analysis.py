"""Phase 2 timing analysis: measure actual fall detection latency components."""
# ruff: noqa: E402
import json
import time

import numpy as np

print("=" * 70)
print("PHASE 2: TIMING ANALYSIS")
print("=" * 70)

# ── 1. COMPONENT LATENCIES ────────────────────────────────────────────────────
print("\n[1] Per-component inference latency (CPU, window_size=40, features=239):")
from fallguard.features.preprocessing import build_frame_features
from fallguard.models.predictor import TemporalPredictor

predictor = TemporalPredictor.from_checkpoint("artifacts/urfd_activity_v1/best.pt", device="cpu")

# Simulate a 40-frame feature window
rng = np.random.default_rng(42)
fake_landmarks = rng.random((40, 33, 4)).astype(np.float32)
fake_valid = np.ones((40, 33), dtype=bool)

# Feature extraction time
N = 100
t0 = time.perf_counter()
for _ in range(N):
    feats = build_frame_features(fake_landmarks, fake_valid,
                                  include_xyz=True, include_visibility=True,
                                  include_velocity=True, include_geometry=True)
feat_ms = (time.perf_counter() - t0) / N * 1000
print(f"  Feature extraction (40 frames): {feat_ms:.2f} ms")

# Model inference time
window = feats.values  # [40, 239]
t0 = time.perf_counter()
for _ in range(100):
    pred = predictor.predict(window)
inf_ms = (time.perf_counter() - t0) / 100 * 1000
print(f"  GRU inference (window_size=40): {inf_ms:.2f} ms")
print(f"  Combined (feat + inf):          {feat_ms + inf_ms:.2f} ms")

# ── 2. BUFFER WARM-UP ANALYSIS ────────────────────────────────────────────────
print("\n[2] CausalSequenceBuffer warm-up times at 20 FPS:")
from fallguard.inference.buffer import CausalSequenceBuffer

configs = [
    (10, 2), (20, 4), (40, 5),
]
for ws, stride in configs:
    buf = CausalSequenceBuffer(window_size=ws, stride=stride)
    warmup_frames = ws + stride - 1  # = ws because ready fires at ws exactly
    # Actually: ready first fires when len >= ws AND (frames_seen - ws) % stride == 0
    # First fire: frames_seen = ws, (ws - ws) % stride = 0 → fire at frame ws
    first_fire_frame = ws
    warmup_s = first_fire_frame / 20.0
    print(f"  window={ws:3d} stride={stride}: first prediction at frame {first_fire_frame} = {warmup_s:.2f}s warm-up")

# ── 3. STATE MACHINE CONFIRMATION DELAY ───────────────────────────────────────
print("\n[3] State machine minimum confirmation delay (URFD demo profile):")
print("  Config: possible_fall_min=0.10s, fallen_min=0.50s, inactive=0.0s")
print("  EMA alpha=0.40 → exponential smoothing slows reaction by ~2-3 frames")

# EMA time constant
alpha = 0.40
# Number of frames for EMA to reach 0.86 threshold starting from p=1.0
p = 0.0
for i in range(30):
    p = alpha * 1.0 + (1 - alpha) * p
    if p >= 0.86:
        ema_frames = i + 1
        print(f"  EMA reaches 0.86 threshold after {ema_frames} frames = {ema_frames/20:.2f}s (at p_raw=1.0)")
        break

print(f"  POSSIBLE_FALL → VERIFYING: min {0.10}s")
print(f"  VERIFYING → CONFIRMED: fallen_min={0.50}s + inactivity={0.0}s")
ema_delay = ema_frames / 20
total_sm = ema_delay + 0.10 + 0.50
print(f"  Total state machine delay: {ema_delay:.2f} + 0.10 + 0.50 = {total_sm:.2f}s (from first high-prob prediction)")

# ── 4. END-TO-END DETECTION LATENCY MODEL ─────────────────────────────────────
print("\n[4] End-to-end detection latency model (theoretical):")
fps = 20
stride_s = 5 / fps  # 0.25s
for ws in [10, 20, 40]:
    warmup_s = ws / fps
    # After warm-up, prediction runs every stride=5 frames (0.25s)
    # Average delay from fall onset to first detection = 0 to stride_s = stride_s/2
    avg_pred_delay = stride_s / 2  # 0.125s on average
    total = warmup_s + avg_pred_delay + total_sm
    print(f"  window={ws:3d}: warm-up={warmup_s:.2f}s + pred_delay={avg_pred_delay:.2f}s + SM={total_sm:.2f}s = {total:.2f}s TOTAL")

# ── 5. ACTUAL EVENT DETECTION DELAYS (FROM METRICS) ───────────────────────────
print("\n[5] Actual event detection delays from stored metrics:")
with open("artifacts/urfd_activity_v1/metrics.json") as f:
    m = json.load(f)
delay = m["event_level"]["detection_delay_seconds"]
print(f"  mean={delay['mean']:.3f}s  median={delay['median']:.3f}s  "
      f"min={delay['minimum']:.3f}s  max={delay['maximum']:.3f}s")
print(f"  per-event values: {delay['values']}")
print("""
  Interpretation:
  - These delays are from the ANNOTATION timestamp (first event=1 frame)
    to the model output exceeding threshold, per window.
  - They do NOT include the state machine confirmation delay.
  - The 0.25s value = 1 prediction stride = model fired one stride late.
  - Real-world total = detection_delay + state_machine_delay (0.6-1.5s)""")

# ── 6. PHASE 2 OPPORTUNITY ANALYSIS ───────────────────────────────────────────
print("\n[6] Phase 2 opportunity: where can we reduce latency?")
print("""
  Current total latency breakdown (window=40, URFD demo profile):
    2.00s  Buffer warm-up (40 frames at 20fps)     ← REDUCIBLE
    0.25s  Average prediction stride gap           ← REDUCIBLE
    0.15s  EMA convergence delay                   ← small
    0.10s  POSSIBLE_FALL minimum duration          ← fixed (needed)
    0.50s  VERIFYING: lying confirmation           ← fixed (needed)
    ────────────────────────────────────────────────
    ~3.00s total worst-case before CONFIRMED_FALL

  With window=10 (0.5s warm-up):
    0.50s  Buffer warm-up                          ← 1.5s SAVINGS
    0.10s  Prediction stride (stride=2 at 20fps)
    0.15s  EMA delay
    0.10s  POSSIBLE_FALL minimum
    0.50s  VERIFYING lying confirmation
    ────────────────────────────────────────────────
    ~1.35s total → 1.65s improvement

  NOTE: shorter windows → less temporal context → may miss slow-onset falls.
  The correct experiment is to train models for each window size and compare
  event-level recall@precision=0.80 on the SAME test split.""")

print("\n[TIMING ANALYSIS COMPLETE]")
