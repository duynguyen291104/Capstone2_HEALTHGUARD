# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

FallGuard AI is a Windows-first Python 3.12 capstone that detects falls from camera video. It runs MediaPipe pose → normalized skeleton features → causal temporal model (GRU/LSTM/TCN) → post-fall state machine → FastAPI/SQLite/Telegram/dashboard. User-facing docs (README, `docs/fallguard_ai_2/`) are in Vietnamese. It is a research prototype, not a medical device.

## Environment & commands

Bootstrap installs a project-local `uv` (`.tools/uv/uv.exe`) and CPython 3.12 (`.tools/python`), then creates `.venv` from `uv.lock`:

```powershell
.\scripts\bootstrap.ps1                 # first-time setup (runs `uv sync --extra dev`)
.\.tools\uv\uv.exe sync --extra dev     # re-sync deps; pytest/ruff live in the `dev` extra
.\.venv\Scripts\Activate.ps1
fallguard doctor                        # environment check
```

On Windows, PyTorch comes from the CUDA 12.8 index (`[tool.uv.sources]` in `pyproject.toml`). CPU fallback works.

Tests and lint (all tests run offline and never download public data):

```powershell
pytest                                             # full suite
pytest tests/test_inference_pipeline.py            # one file
pytest tests/test_api.py::test_name -q             # one test
pytest -m "not slow"                               # markers: integration, slow (--strict-markers)
ruff check .                                       # line-length 100, rules E,F,I,UP,B,SIM; the baseline is clean, keep it so
```

Tool shells (Claude Code) do not have the venv activated: call `.\.venv\Scripts\pytest.exe`, `ruff.exe`, `fallguard.exe`, `python.exe` directly. Last full verification (2026-11-30): 368 passed, 2 skipped (FK checks are PostgreSQL-only), ruff clean. To run the DB tests against the Docker PostgreSQL instead of `pgserver`:

```powershell
docker compose up -d                               # postgres:16 + adminer (http://127.0.0.1:8081)
$env:FALLGUARD_TEST_DATABASE_URL="postgresql+psycopg://fallguard:fallguard_dev_password@127.0.0.1:5432/fallguard"
pytest
```

`fallguard demo` on CUDA finishes and writes all artifacts but the process then exits with `0xC0000409` (a teardown crash; present on committed code, absent with `CUDA_VISIBLE_DEVICES=-1`). Judge the demo by its output files, not its exit code.

Main workflow (all through the Typer CLI `fallguard` → `src/fallguard/cli.py`):

```powershell
fallguard demo --epochs 3                                   # offline synthetic smoke: train+eval to artifacts/demo/
fallguard data download-urfd --selection full --profile preview --accept-license --no-extract
fallguard data prepare-urfd --source preview                # pose NPZ + manifest + materialized windows
fallguard data validate
fallguard train --config configs/activity_v1.yaml --data-dir data/processed/urfd_preview --output artifacts/<run>
fallguard calibrate artifacts/<run>/best.pt --validation-data data/processed/urfd_preview --output artifacts/<run>/calibration.json
fallguard evaluate artifacts/<run>/best.pt --data-dir data/processed/urfd_preview --split test --calibration artifacts/<run>/calibration.json
fallguard infer video <file.mp4> --checkpoint <ckpt> --config <yaml> [--urfd-preview]
fallguard infer camera --source 0 --checkpoint <ckpt>
fallguard serve --checkpoint <ckpt> --open                  # dashboard http://127.0.0.1:8000/, OpenAPI /docs
fallguard telegram discover | test
```

## Architecture (big picture)

**Data → features → windows** (`data/`, `pose/`, `features/`):
- `data/urfd.py` parses URFD annotations. URFD labels `-1/0/1` are **posture** labels (`UPRIGHT/TRANSITION/LYING`), not fall labels. The fall **event** target is derived only inside fall sequences. ADL sequences are always event-negative, including deliberate lying. `derive_activity_labels()` generates 6-class activity pseudo-labels (`domain/enums.py::ActivityLabel`) from hip velocity and sequence type.
- `pose/prepare.py` runs MediaPipe Tasks (models in `data/models/*.task`) and writes one restartable `.npz` per sequence to `data/interim/.../poses/`. The NPZ contract is in `docs/architecture.md`. URFD "preview" MP4s put depth and RGB side by side, so the pipeline crops the right (RGB) half (`--urfd-preview` at inference).
- `features/preprocessing.py::build_frame_features` resamples 30→20 FPS, interpolates short gaps, hip-centers, torso-scales, and adds velocity and geometry, producing **239 features/frame**. `features/materialize.py` bakes causal windows plus posture, event, and activity targets into `windows_{train,validation,test}.npz`.
- Splits are grouped by **whole sequence** (`data/manifest.py`) to prevent frame leakage. Report results as *cross-sequence*, never cross-subject.

**Model & training** (`models/`, `training/`):
- `models/temporal.py::MultiTaskTemporalModel` uses a pluggable encoder registry (`register_model`, GRU/LSTM/causal TCN) with a posture head, a fall-event head, and an optional activity head (`num_activity_classes`; 0 means no head).
- `training/losses.py::MultiTaskLoss` uses activity CE with `ignore_index=-100`. Checkpoints (`best.pt`/`last.pt`) embed the model spec, `input_size`, and the full training config. `models/predictor.py::TemporalPredictor.from_checkpoint` rebuilds the model from that metadata.
- `training/calibration.py` refuses any data source whose name or metadata says `test`. Thresholds are chosen on validation only.

**Runtime inference** (`inference/`):
- `InferencePipeline` (`pipeline.py`) wires `PoseEstimator` → `CausalSequenceBuffer` (`buffer.py`) → `window_adapter` (`pose_window_to_features`, which must mirror training preprocessing) → `TemporalClassifier` (`classifier.py`) → `FallStateMachine` (`state_machine.py`).
- State flow: `NORMAL → POSSIBLE_FALL → VERIFYING → CONFIRMED_FALL` (or `RECOVERED`). The machine uses EMA-smoothed probability, timestamp-based durations (not frame counts), and cooldown dedup. All thresholds come from `event_detection` in the YAML config.
- The activity head's output (`Prediction.activity`) is only reported by the API and video overlay. `FallStateMachine` decides from fall probability and posture, never from activity.
- `inference/risk.py` turns verification evidence into a 0-100 `risk_score` with Vietnamese `explanation`/`risk_factors`. The state machine puts them in `EventUpdate.metadata` (so SQLite and the API need no schema change); `risk_level` still follows the state. With `event_detection.activity_aware: true`, a benign activity context only raises the confirmation bar and lengthens the lying requirement. It must never block an alert.
- Single-person only: `MediaPipePoseEstimator(num_poses=1)`. `camera_id` and `person_id` are free-form labels stored with events, not tracking.
- `DummyClassifier` is a safe fallback that can never alert.
- `event_state_machine.py`, `sequence_buffer.py`, `fall_classifier.py`, and `api/app.py` are compatibility re-export shims. Edit the real modules instead.

**Alerts, escalation and live monitoring** (`notifications/`, `live/`, `api/live.py`):
- `AlertService` (`notifications/alerts.py`) is the one place that delivers a confirmed fall (Telegram, webhook), runs escalation reminders, and resolves alerts. `EscalationManager` is I/O-free with an injectable clock, so tests never sleep. Resolution (API, Telegram button, feedback, self-recovery) is first-wins and is stored in the `events` table (`ack_*`, `escalation_level`, added by an additive migration in `SQLiteEventStore`).
- Telegram doubles that omit `reply_markup` exist in tests: pass it only when escalation is enabled.
- `LiveMonitor` (`live/monitor.py`) runs one background session (webcam, allowed demo video, or opt-in network stream) through the same pipeline and publishes to `EventHub` (WebSocket `/v1/live/ws`, MJPEG `/v1/live/stream.mjpg`). `resolve_source` enforces `live.allowed_video_dirs` and blocks traversal and network URLs by default. Frames between strided predictions reuse the latest prediction instead of reverting to `WARMING_UP`.
- `calls/` + `api/calls.py` implement the one-tap WebRTC video call (signalling over FastAPI WebSockets, no media server). `CallManager` is the I/O-free state machine (RINGING/ACTIVE/ENDED/DECLINED/MISSED/CANCELLED/FAILED, persisted in the `calls` table); `CallRooms` relays offer/answer/ice only while a call is ACTIVE; tokens (`calls/tokens.py`) are HMAC-signed per call+role (`join`) or per event (`start`, the Telegram link). Operator actions need `X-API-Key` or a loopback client; the home device (`/home`) must press Answer before any camera/mic opens. A missed/declined call must never stop escalation. Token lives in the URL fragment; getUserMedia needs https outside localhost. `scripts/call_smoke_test.py` runs a real WebRTC call between two headless Edge tabs (see its docstring; Telegram off).
- **Database** (`fallguard/db/`): `schema.py` is the single source of truth (9 normalised tables, CHECK/FK constraints, comments) for PostgreSQL and SQLite; `store.py::SqlStore` (SQLAlchemy Core) implements everything the app used to get from the old flat SQLite store, and `SQLiteEventStore` is a thin wrapper that also upgrades an old `runtime/fallguard.db` in place. `FALLGUARD_DATABASE_URL` selects PostgreSQL (`docker-compose.yml`, `db/schema.sql` is GENERATED: `fallguard db schema > db/schema.sql`, a test checks drift). Every instant is stored as UTC (SQLite drops offsets). Tests run on SQLite and a real PostgreSQL via `pgserver` (`tests/conftest.py::make_store`; set `FALLGUARD_TEST_DATABASE_URL` to use the Docker container, each test works in its own schema). Don't add SQL built from user text.
- **Ask FallGuard** (`fallguard/chat/engine.py`, `analysis/insights.py`, `api/insights.py`): a rules-based planner (intent + parameters -> fixed parameterised queries), bilingual, not an LLM. Charts and chatbot share `insights.overview/event_timeline`, so their numbers always agree. Per-frame telemetry (`event_samples`, incl. the always-on `pose_motion`) is recorded by `LiveMonitor` and the video-upload path (`db/telemetry.py`).
- **UI**: every page uses the shared shell (`web/assets/shell.js`: nav, status pill showing the DB backend, footer) and `charts.js` (dependency-free responsive SVG). `scripts/insights_ui_test.py` measures cross-page consistency and cross-checks chatbot/KPI numbers against SQL (needs `FG_DB_URL`).
- Environment: the Docker engine works (verified after the Windows reboot); `docker compose up -d` gives PostgreSQL 16. `scripts/dev_postgres.py` runs one without Docker. `scripts/seed_demo_data.py` refuses to run without `--url` (add `--clear` to replace earlier `FALL-DEMO-*` rows). The smoke scripts leave real events behind, so point them at a server using a throw-away `paths.runtime_dir` copy of the config.
- Uploaded-video alerts deliberately skip escalation (offline analysis of a recorded clip).
- `configs/risk_v1.yaml` enables all of it. `scripts/evaluate_features.py` re-measures baseline vs context-aware settings; its JSON lands in git-ignored `artifacts/feature_eval/`. See `docs/fallguard_ai_2/06_feature_upgrade_report_vi.md`.
- `scripts/ui_smoke_test.py` clicks through the live dashboard in headless Edge (needs a running server and Edge with `--remote-debugging-port=9222`; see its docstring). `insights_ui_test.py` needs a seeded DB, otherwise it dies with a bare `StopIteration`. `call_smoke_test.py` fails 3-5 of 32 checks (no remote video, camera toggle) whenever Edge starts WITHOUT its fake camera: `getUserMedia({video:true})` then throws `NotFoundError` and `call.js` silently falls back to audio-only. Seen after reboots, even with a fresh `--user-data-dir`. Check with `navigator.mediaDevices.enumerateDevices()` (it must list `videoinput:fake_device_0`), restart Edge (kill the `--remote-debugging-port=9222` process; e.g. add `--disable-gpu`) and rerun. It is an Edge environment problem, not a call bug (32/32 on 3 reruns once the camera exists). Separately, with the camera fine, the check "'Đã kiểm tra' during the call resolves the alert" failed twice in a row right after `ui_smoke_test.py` (server had stored the resolution; the dashboard banner only reacts when the resolved event id equals its current alert, see `resolveBanner` in `app.js`), then passed 7 of 7 later runs. Cause not pinned down: rerun before suspecting the product.
- `tests/conftest.py` clears `FALLGUARD_DATABASE_URL` for every test. Before that, one CLI test wrote a stray row into the real PostgreSQL and failed whenever the variable was set in the shell.
- `fallguard infer video ... --output <dir>` keeps results out of `runtime/results`; it does not touch `runtime/fallguard.db`. Short URFD clips (about 2 s) need `artifacts/urfd_early_w10/best.pt` + `configs/early_w10.yaml`; the w=40 `urfd_activity_v1` model gives them only 1-2 predictions and misses the fall.
- `.env` holds a real bot token with `FALLGUARD_TELEGRAM_ENABLED=true`, and the user wants normal runs to keep Telegram ON (chatbot, charts and seeding never send anything; only a confirmed fall from a live session does). Set `FALLGUARD_TELEGRAM_ENABLED=false` only for `ui_smoke_test.py`/`call_smoke_test.py` (they port 8010 and create fake confirmed falls) and for any ad-hoc run that feeds fall videos into a live session. Do not override the variable for the user's own server unless asked.

**Serving** (`api/`, `notifications/`, `web/`): `api/main.py::create_app` exposes FastAPI endpoints for skeleton and video prediction, events, and feedback. It persists to SQLite (`api/store.py`, `runtime/fallguard.db`), sends optional webhooks (`api/webhook.py`), and sends Telegram alerts with annotated snapshots on `CONFIRMED_FALL` (`notifications/telegram.py`). The dashboard in `web/` is vanilla JS with no build step.

## Configuration

- `config.py::load_config` resolves the config in this order: explicit `--config`, then the `FALLGUARD_CONFIG` env var, then `configs/mvp.yaml`, then pydantic defaults. `.env` at the repo root is auto-loaded, and existing env vars take precedence.
- The API has no authentication, and `.claude/settings.local.json` is tracked by git. `pytest` and `ruff` are in the `dev` extra and may be missing from `.venv` until you sync it.
- The inference config's `data.window_size`/`stride` and `features.*` must match the config the checkpoint was trained with. The CLI builds the buffer and adapter from the YAML, not from the checkpoint. Matching pairs:
  - `artifacts/urfd_preview_gru` ↔ `configs/mvp.yaml` (or `urfd_demo.yaml` for short URFD clips)
  - `artifacts/urfd_activity_v1` ↔ `configs/activity_v1.yaml`
  - `artifacts/urfd_early_w10` ↔ `configs/early_w10.yaml`
- `configs/risk_v1.yaml` pairs with `artifacts/urfd_activity_v1` and adds `activity_aware`, `escalation` and `live` sections (all default off/neutral in the other configs).
- `cli.py::_default_checkpoint()` prefers `artifacts/urfd_activity_v1/best.pt` and falls back to `artifacts/urfd_preview_gru/best.pt`.
- `.env` contains real Telegram credentials. Never print, commit, or copy them; `.env.example` lists only the variable names.

## FallGuard AI 2.0 phased work

The roadmap is in `docs/fallguard_ai_2/02_implementation_roadmap.md`:
1. Activity head: done, commit `999eb39`.
2. Early detection: in progress. It covers `min_frames_for_prediction` + `CausalSequenceBuffer.padded_window()`, w=10/w=20 configs, and `timing_analysis.py`.
3. XAI.
4. Uncertainty- and pose-quality-aware inference.
5. Multi-person.

Rules the roadmap sets for every phase:
- **Backward compatibility.** Old checkpoints and configs must still load and behave the same. New options default to the old behavior, e.g. `num_activity_classes: 0` and `min_frames_for_prediction: 0`.
- **Causal only.** Inference never uses future frames. Padding repeats the earliest available frame.
- **No invented metrics.** Every reported number must come from a real run's JSON in `artifacts/`.
- **Tests + Vietnamese doc.** Each phase ships tests (e.g. `tests/test_phase2_early_detection.py`) and a Vietnamese explanation doc in `docs/fallguard_ai_2/`.
