"""Measure the context-aware verification and risk score on real data.

Two experiments, both comparing the baseline event settings (``activity_v1.yaml``)
with the context-aware settings (``risk_v1.yaml``) on the same checkpoint:

1. *Offline replay*: predictions for the stored URFD windows of each split are
   fed to the state machine per sequence (no raw pose, so inactivity and pose
   quality are not exercised). ``train`` sequences were seen by the model and are
   reported separately as optimistic.
2. *Demo videos*: the nine bundled videos run through the real MediaPipe pipeline.

Usage (from the repository root)::

    .venv\\Scripts\\python scripts\\evaluate_features.py
"""

from __future__ import annotations

import argparse
import dataclasses
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from fallguard.config import AppConfig, load_config
from fallguard.domain import SystemState
from fallguard.inference.state_machine import FallStateMachine
from fallguard.models.predictor import TemporalPredictor

ROOT = Path(__file__).resolve().parents[1]


def sequence_kind(sequence_id: str) -> str:
    return "fall" if sequence_id.startswith("fall") else "adl"


def replay(predictions: list[Any], config: AppConfig) -> dict[str, Any]:
    machine = FallStateMachine(config.event_detection)
    confirmed_ms: int | None = None
    peak_risk = 0.0
    first_candidate_ms: int | None = None
    for prediction in predictions:
        update = machine.update(prediction, None)
        peak_risk = max(peak_risk, float(update.metadata["risk_score"]))
        if first_candidate_ms is None and update.state is not SystemState.NORMAL:
            first_candidate_ms = prediction.timestamp_ms
        if confirmed_ms is None and update.state is SystemState.CONFIRMED_FALL:
            confirmed_ms = prediction.timestamp_ms
    return {
        "confirmed": confirmed_ms is not None,
        "confirmed_ms": confirmed_ms,
        "first_candidate_ms": first_candidate_ms,
        "peak_risk": round(peak_risk, 1),
    }


def auc(positive: list[float], negative: list[float]) -> float | None:
    if not positive or not negative:
        return None
    wins = sum(
        1.0 if p > n else 0.5 if p == n else 0.0 for p in positive for n in negative
    )
    return round(wins / (len(positive) * len(negative)), 3)


def summarise(rows: dict[str, dict[str, Any]]) -> dict[str, Any]:
    falls = {k: v for k, v in rows.items() if sequence_kind(k) == "fall"}
    adls = {k: v for k, v in rows.items() if sequence_kind(k) == "adl"}
    detected = sum(v["confirmed"] for v in falls.values())
    false_alarms = sum(v["confirmed"] for v in adls.values())
    return {
        "fall_sequences": len(falls),
        "adl_sequences": len(adls),
        "falls_confirmed": detected,
        "adl_false_alarms": false_alarms,
        "recall": round(detected / len(falls), 3) if falls else None,
        "false_alarms_per_adl_sequence": round(false_alarms / len(adls), 3) if adls else None,
        "peak_risk_auc_fall_vs_adl": auc(
            [v["peak_risk"] for v in falls.values()],
            [v["peak_risk"] for v in adls.values()],
        ),
        "mean_peak_risk_fall": round(float(np.mean([v["peak_risk"] for v in falls.values()])), 1)
        if falls
        else None,
        "mean_peak_risk_adl": round(float(np.mean([v["peak_risk"] for v in adls.values()])), 1)
        if adls
        else None,
    }


def offline_replay(checkpoint: Path, data_dir: Path, baseline: AppConfig, aware: AppConfig):
    predictor = TemporalPredictor.from_checkpoint(checkpoint, device="cpu")
    report: dict[str, Any] = {}
    for split in ("train", "validation", "test"):
        archive = np.load(data_dir / f"windows_{split}.npz", allow_pickle=True)
        by_sequence: dict[str, list[int]] = defaultdict(list)
        for index, sequence_id in enumerate(archive["sequence_ids"].tolist()):
            by_sequence[str(sequence_id)].append(index)
        results: dict[str, dict[str, dict[str, Any]]] = {"baseline": {}, "context_aware": {}}
        for sequence_id, indices in by_sequence.items():
            indices.sort(key=lambda i: int(archive["timestamps_ms"][i]))
            predictions = [
                dataclasses.replace(
                    predictor.predict(archive["features"][i]),
                    timestamp_ms=int(archive["timestamps_ms"][i]),
                )
                for i in indices
            ]
            results["baseline"][sequence_id] = replay(predictions, baseline)
            results["context_aware"][sequence_id] = replay(predictions, aware)
        delays = [
            results["context_aware"][s]["confirmed_ms"] - results["baseline"][s]["confirmed_ms"]
            for s in by_sequence
            if sequence_kind(s) == "fall"
            and results["baseline"][s]["confirmed"]
            and results["context_aware"][s]["confirmed"]
        ]
        report[split] = {
            "baseline": summarise(results["baseline"]),
            "context_aware": summarise(results["context_aware"]),
            "confirmation_delay_ms_mean": round(float(np.mean(delays)), 1) if delays else None,
            "sequences_whose_outcome_changed": sorted(
                s
                for s in by_sequence
                if results["baseline"][s]["confirmed"] != results["context_aware"][s]["confirmed"]
            ),
            "per_sequence": results,
        }
    return report


def demo_videos(checkpoint: Path, baseline: AppConfig, aware: AppConfig) -> dict[str, Any]:
    from functools import partial

    from fallguard.inference.pipeline import InferencePipeline, pose_window_to_features
    from fallguard.inference.pose import MediaPipePoseEstimator

    predictor = TemporalPredictor.from_checkpoint(checkpoint, device="cpu")
    adapter = partial(
        pose_window_to_features,
        max_interpolation_gap=baseline.data.max_interpolation_gap,
        include_xyz=baseline.features.include_xyz,
        include_visibility=baseline.features.include_visibility,
        include_velocity=baseline.features.include_velocity,
        include_geometry=baseline.features.include_geometry,
    )
    pose = MediaPipePoseEstimator(
        ROOT / "data/models/pose_landmarker_full.task",
        min_visibility=baseline.data.min_pose_visibility,
    )
    report: dict[str, Any] = {}
    try:
        for video in sorted((ROOT / "demo_videos").glob("0*.mp4")):
            row: dict[str, Any] = {}
            for name, config in (("baseline", baseline), ("context_aware", aware)):
                pipeline = InferencePipeline(
                    classifier=predictor,
                    pose_estimator=pose,
                    state_machine=FallStateMachine(config.event_detection),
                    window_size=config.data.window_size,
                    stride=config.data.stride,
                    window_adapter=adapter,
                )
                result = pipeline.run_video(video, target_fps=config.data.target_fps, crop_right_half=True)
                states = [p["event"]["state"] for p in result.timeline]
                confirmed = [
                    p["timestamp_ms"]
                    for p in result.timeline
                    if p["event"]["metadata"].get("just_confirmed")
                ]
                row[name] = {
                    "final_state": states[-1] if states else "WARMING_UP",
                    "confirmed": bool(confirmed),
                    "confirmed_ms": confirmed[0] if confirmed else None,
                    "peak_risk": max(
                        (p["event"]["metadata"]["risk_score"] for p in result.timeline), default=0.0
                    ),
                }
            report[video.name] = row
    finally:
        pose.close()
    return report


def markdown(report: dict[str, Any]) -> str:
    lines = ["### Replay offline trên window đã lưu", ""]
    lines.append("| Split | Cấu hình | Chuỗi ngã | Ngã được xác nhận | ADL báo giả | Peak risk TB (ngã / ADL) | AUC peak risk |")
    lines.append("| --- | --- | ---: | ---: | ---: | ---: | ---: |")
    for split, data in report["offline"].items():
        for name in ("baseline", "context_aware"):
            s = data[name]
            lines.append(
                f"| {split} | {name} | {s['fall_sequences']} | {s['falls_confirmed']} | "
                f"{s['adl_false_alarms']}/{s['adl_sequences']} | "
                f"{s['mean_peak_risk_fall']} / {s['mean_peak_risk_adl']} | {s['peak_risk_auc_fall_vs_adl']} |"
            )
    lines += ["", "### 9 video demo (pipeline MediaPipe thật)", ""]
    lines.append("| Video | Baseline | Context-aware | Peak risk (baseline → aware) |")
    lines.append("| --- | --- | --- | ---: |")
    for name, row in report["demo_videos"].items():
        def cell(r: dict[str, Any]) -> str:
            at = f" @{r['confirmed_ms']} ms" if r["confirmed"] else ""
            return f"{r['final_state']}{at}"

        lines.append(
            f"| {name} | {cell(row['baseline'])} | {cell(row['context_aware'])} | "
            f"{row['baseline']['peak_risk']} → {row['context_aware']['peak_risk']} |"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, default=ROOT / "artifacts/urfd_activity_v1/best.pt")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/processed/urfd_preview")
    parser.add_argument("--baseline", type=Path, default=ROOT / "configs/activity_v1.yaml")
    parser.add_argument("--aware", type=Path, default=ROOT / "configs/risk_v1.yaml")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/feature_eval/results.json")
    parser.add_argument("--skip-videos", action="store_true")
    args = parser.parse_args()

    baseline, aware = load_config(args.baseline), load_config(args.aware)
    report: dict[str, Any] = {
        "checkpoint": str(args.checkpoint.relative_to(ROOT)),
        "baseline_config": args.baseline.name,
        "context_aware_config": args.aware.name,
        "offline": offline_replay(args.checkpoint, args.data_dir, baseline, aware),
    }
    if not args.skip_videos:
        report["demo_videos"] = demo_videos(args.checkpoint, baseline, aware)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if not args.skip_videos:
        print(markdown(report))
    else:
        for split, data in report["offline"].items():
            print(split, data["baseline"], data["context_aware"])
    print(f"\nSaved {args.output}")


if __name__ == "__main__":
    main()
