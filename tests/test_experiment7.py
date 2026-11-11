from __future__ import annotations

import csv
import json
from pathlib import Path

from audience_intelligence.experiment7_pipeline import assess_productivity, select_sources, stable_evidence_id


def config():
    return json.loads(Path("config/experiment_07.json").read_text(encoding="utf-8"))


def test_selection_is_exact_and_all_india_strong(tmp_path):
    source = config()
    source["selected_video_ids"] = [f"video-{i}" for i in range(7)]
    with (tmp_path / "selected_probe_videos.csv").open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["video_id", "channel_title"])
        writer.writerows((key, "Fictional channel") for key in reversed(source["selected_video_ids"]))
    with (tmp_path / "video_probe_yield_results.csv").open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow("video_id india_source_relevance video_url video_title video_channel content_type "
                        "predicted_signal_potential comments_classified primary_pain_signal_count "
                        "primary_pain_signal_rate".split())
        for key in source["selected_video_ids"]:
            writer.writerow([key, "STRONG", f"https://example.invalid/{key}", "Sample",
                             "Fictional channel", "discussion", "HIGH", 10, 2, .2])
    rows = select_sources(source, tmp_path)
    assert [row["video_id"] for row in rows] == source["selected_video_ids"]
    assert all(row["india_source_relevance"] == "STRONG" for row in rows)


def test_evidence_id_is_stable_and_experiment_scoped():
    assert stable_evidence_id("comment-1") == stable_evidence_id("comment-1")
    assert stable_evidence_id("comment-1").startswith("E7-")


def test_productivity_thresholds_are_deterministic():
    source = config()
    assert assess_productivity(5, 0.10, source)[0] == "REMAINED_STRONGLY_PRODUCTIVE"
    assert assess_productivity(2, 0.05, source)[0] == "REMAINED_MODERATELY_PRODUCTIVE"
    assert assess_productivity(1, 0.20, source)[0] == "COLLAPSED_AFTER_SHALLOW_PROBE"
