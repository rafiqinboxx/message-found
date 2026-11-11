from __future__ import annotations

import csv
import hashlib
import json
import math
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Sequence

from .environment import load_env_file, require_credentials
from .experiment3_youtube import Experiment3YouTubeClient
from .experiment6_openai import (
    EVALUATION_INSTRUCTIONS, EVALUATION_SCHEMA, PAIN_SIGNAL_TYPES,
    QUALIFICATION_INSTRUCTIONS, QUALIFICATION_SCHEMA,
    STRATEGY_INSTRUCTIONS, STRATEGY_SCHEMA, Experiment6StructuredClient,
)
from .experiment6_youtube import Experiment6YouTubeClient
from .output import write_csv, write_json


MATCH_COLUMNS = ["family_id", "family_name", "research_angle", "why_this_angle_may_surface_relevant_lived_experience", "youtube_query", "rank_within_search", "video_id", "result_title", "result_channel_id", "result_channel_title", "result_published_at", "fetch_timestamp"]
CANDIDATE_COLUMNS = ["video_id", "video_url", "title", "description", "channel_id", "channel_title", "published_at", "tags", "default_language", "default_audio_language", "duration_iso8601", "view_count", "comment_count", "channel_country", "subscriber_count", "hidden_subscriber_count", "channel_view_count", "channel_video_count", "family_ids", "family_names", "research_angles", "youtube_queries", "search_match_count", "best_search_rank", "metadata_fetch_timestamp", "prior_60_shortlist_overlap"]
EVALUATION_COLUMNS = CANDIDATE_COLUMNS + ["objective_video_relevance", "india_source_relevance", "predicted_signal_potential", "content_type", "evaluation_reason_short"]
SELECTED_COLUMNS = ["probe_selection_rank", "probe_group", "selection_reason"] + EVALUATION_COLUMNS
RAW_COMMENT_COLUMNS = ["evidence_id", "comment_id", "thread_id", "comment_text", "comment_text_source_field", "video_id", "video_url", "video_title", "video_channel", "comment_published_at", "comment_updated_at", "like_count", "is_top_level", "parent_comment_id", "thread_total_reply_count", "api_order", "retrieval_page", "position_in_page", "retrieval_order_within_video", "retrieval_timestamp", "probe_group", "probe_selection_rank", "objective_video_relevance", "india_source_relevance", "predicted_signal_potential", "content_type", "evaluation_reason_short"]
CLASSIFIED_COLUMNS = RAW_COMMENT_COLUMNS + ["objective_relevance", "relevance_basis", "creative_signal_class", "pain_signal_types", "qualification_reason_short"]
VIDEO_RESULT_COLUMNS = ["yield_rank", "video_id", "video_url", "video_title", "video_channel", "probe_group", "probe_selection_rank", "predicted_signal_potential", "india_source_relevance", "content_type", "comments_classified", "primary_pain_signal_count", "primary_pain_signal_rate", "secondary_journey_outcome_count", "low_value_count", "direct_primary_count", "context_supported_primary_count", "primary_evidence_ids", "recommended_for_experiment_07"]

ANCHORS = [
    ("A01", "I eat very less but still weight is same what to do", "Weight loss struggles India", "RELEVANT", "DIRECT", "PRIMARY_PAIN_SIGNAL", ["effort_result_contradiction"]),
    ("A02", "Ghar ka khana khati hu phir bhi weight kam nahi hota", "Weight loss struggles India", "RELEVANT", "DIRECT", "PRIMARY_PAIN_SIGNAL", ["effort_result_contradiction"]),
    ("A03", "Agar main kuch nahi khaun toh mujhe raat ko neend nahi aati", "Fasting/liquid dieting for weight loss", "RELEVANT", "CONTEXT_SUPPORTED", "PRIMARY_PAIN_SIGNAL", ["physical_or_health_barrier"]),
    ("A04", "Hostel mess food is bad and I can't afford outside food every day. It is difficult to maintain diet or exercise", "Weight-loss video", "RELEVANT", "CONTEXT_SUPPORTED", "PRIMARY_PAIN_SIGNAL", ["behavioral_barrier"]),
    ("A05", "I tried every diet and every time normal life starts again the weight comes back", "Weight loss and regain", "RELEVANT", "DIRECT", "PRIMARY_PAIN_SIGNAL", ["failed_attempt", "regain"]),
    ("A06", "I lost 15 kg through walking and diet", "Weight loss journey", "RELEVANT", "DIRECT", "SECONDARY_JOURNEY_OUTCOME", []),
    ("A07", "I eat a lot but my weight does not increase", "Weight management discussion", "DIFFERENT_PROBLEM", "NOT_APPLICABLE", "LOW_VALUE", []),
    ("A08", "Great video sir", "Weight loss journey", "INSUFFICIENT_EVIDENCE", "NOT_APPLICABLE", "LOW_VALUE", []),
    ("A09", "Best diet for weight loss?", "Indian weight loss advice", "INSUFFICIENT_EVIDENCE", "NOT_APPLICABLE", "LOW_VALUE", []),
    ("A10", "I don't feel like going out or even getting ready anymore", "How being called fat and living with obesity affects confidence", "RELEVANT", "CONTEXT_SUPPORTED", "PRIMARY_PAIN_SIGNAL", ["identity_or_body_distress", "emotional_consequence"]),
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def read_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def read_csv(path: Path) -> List[Dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stable_evidence_id(comment_id: str) -> str:
    return "E6-" + hashlib.sha256(comment_id.encode("utf-8")).hexdigest()[:20].upper()


def api_config(config: Mapping[str, Any], *, batch_size: int, max_output: int, spend_limit: float) -> Dict[str, Any]:
    source = config["openai"]
    return {
        "model": source["model"], "reasoning_effort": source["reasoning_effort"],
        "text_verbosity": source["text_verbosity"], "batch_size": batch_size,
        "maximum_retries": source["maximum_retries"],
        "request_timeout_seconds": source["request_timeout_seconds"],
        "maximum_output_tokens": max_output, "spend_limit_usd": spend_limit,
        "pricing_per_million_tokens_usd": source["pricing_per_million_tokens_usd"],
    }


def source_hashes(config_path: Path, historical_path: Path) -> Dict[str, str]:
    hashes = {str(config_path): sha256(config_path)}
    if historical_path.is_file():
        hashes[str(historical_path)] = sha256(historical_path)
    return hashes


def generate_strategy(config: Mapping[str, Any], api_key: str, output_dir: Path) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    c = api_config(config, batch_size=1, max_output=int(config["openai"]["strategy_maximum_output_tokens"]), spend_limit=float(config["openai"]["total_spend_limit_usd"]))
    client = Experiment6StructuredClient(api_key, c, instructions=STRATEGY_INSTRUCTIONS,
        schema=STRATEGY_SCHEMA, schema_name="experiment6_search_strategy", input_key="research_brief",
        input_fields=["item_id", "brand", "topic", "objective", "market", "language_policy", "exclusion"])
    brief = config["research"]
    result = client.request_items([{"item_id": "STRATEGY", "brand": brief["brand"], "topic": brief["topic"],
        "objective": brief["objective"], "market": brief["market"],
        "language_policy": " | ".join(brief["accepted_language_forms"]), "exclusion": brief["excluded_problem"]}])[0]
    families = list(result["search_families"])
    expected = [f"F{i:02d}" for i in range(1, 19)]
    ids = [str(row["family_id"]) for row in families]
    if ids != expected or len({row["youtube_query"].strip().casefold() for row in families}) != 18:
        raise ValueError("Terra strategy did not return ordered F01-F18 with 18 unique executable queries")
    payload = {
        "experiment_id": "experiment_06", "created_at": utc_now(),
        "model": config["openai"]["model"], "reasoning_effort": config["openai"]["reasoning_effort"],
        "responses_api": "https://api.openai.com/v1/responses", "strict_structured_output": True,
        "prompt_exact": STRATEGY_INSTRUCTIONS, "structured_output_schema": STRATEGY_SCHEMA,
        "raw_structured_output": result, "search_families": families, "usage": client.usage.to_dict(),
    }
    write_json(output_dir / "search_strategy.json", payload)
    return families, client.usage.to_dict()


def discover(config: Mapping[str, Any], youtube_key: str, families: Sequence[Mapping[str, str]], historical_ids: set[str]) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any], Experiment6YouTubeClient]:
    yc = config["youtube"]
    client = Experiment6YouTubeClient(youtube_key, yc["region_code"], yc["order"], yc["safe_search"], int(yc["max_results_per_search"]), int(yc["maximum_retries"]))
    matches = client.execute_families(families)
    videos = client.fetch_video_details([row["video_id"] for row in matches])
    channels = client.fetch_channel_details([row.get("channel_id", "") for row in videos.values()])
    origins: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for row in matches:
        origins[row["video_id"]].append(row)
    candidates: List[Dict[str, Any]] = []
    for video_id in sorted(videos):
        item = videos[video_id]
        channel = channels.get(item.get("channel_id", ""), {})
        found = sorted(origins[video_id], key=lambda r: (int(r["rank_within_search"]), r["family_id"]))
        candidates.append({
            **item, "video_url": f"https://www.youtube.com/watch?v={video_id}",
            "tags": " | ".join(item.get("tags", [])),
            "channel_country": channel.get("channel_country", ""),
            "subscriber_count": channel.get("subscriber_count"),
            "hidden_subscriber_count": channel.get("hidden_subscriber_count", False),
            "channel_view_count": channel.get("channel_view_count"), "channel_video_count": channel.get("channel_video_count"),
            "family_ids": " | ".join(dict.fromkeys(str(r["family_id"]) for r in found)),
            "family_names": " | ".join(dict.fromkeys(str(r["family_name"]) for r in found)),
            "research_angles": " | ".join(dict.fromkeys(str(r["research_angle"]) for r in found)),
            "youtube_queries": " | ".join(dict.fromkeys(str(r["youtube_query"]) for r in found)),
            "search_match_count": len(found), "best_search_rank": min(int(r["rank_within_search"]) for r in found),
            "prior_60_shortlist_overlap": video_id in historical_ids,
        })
    channel_rows = [channels[key] for key in sorted(channels)]
    return matches, candidates, channel_rows, client


def compact_candidate(row: Mapping[str, Any]) -> Dict[str, str]:
    return {
        "item_id": str(row["video_id"]), "title": str(row["title"]),
        "description_preview": str(row.get("description", ""))[:700], "tags": str(row.get("tags", ""))[:450],
        "channel_title": str(row.get("channel_title", "")), "channel_country": str(row.get("channel_country", "")),
        "published_at": str(row.get("published_at", "")), "duration": str(row.get("duration_iso8601", "")),
        "view_count": str(row.get("view_count", "")), "comment_count": str(row.get("comment_count", "")),
        "subscriber_count": str(row.get("subscriber_count", "")), "search_families": str(row.get("family_names", "")),
        "research_angles": str(row.get("research_angles", "")), "queries": str(row.get("youtube_queries", "")),
    }


def evaluate_candidates(config: Mapping[str, Any], api_key: str, candidates: Sequence[Mapping[str, Any]], prior_cost: float) -> tuple[List[Dict[str, Any]], Dict[str, Any], Dict[str, Any]]:
    remaining = float(config["openai"]["total_spend_limit_usd"]) - prior_cost
    c = api_config(config, batch_size=int(config["openai"]["evaluation_batch_size"]), max_output=int(config["openai"]["evaluation_maximum_output_tokens"]), spend_limit=remaining)
    client = Experiment6StructuredClient(api_key, c, instructions=EVALUATION_INSTRUCTIONS, schema=EVALUATION_SCHEMA,
        schema_name="experiment6_candidate_evaluation", input_key="candidate_videos",
        input_fields=["item_id", "title", "description_preview", "tags", "channel_title", "channel_country", "published_at", "duration", "view_count", "comment_count", "subscriber_count", "search_families", "research_angles", "queries"])
    items = [compact_candidate(row) for row in candidates]
    pilot_n = min(10, len(items))
    pilot = client.request_items(items[:pilot_n])
    pilot_cost = float(client.usage.estimated_cost_usd)
    projected_stage = pilot_cost * len(items) / max(1, pilot_n)
    projection = {"basis": "Observed 10-candidate pilot cost per item scaled to the complete fresh candidate universe; full batches may use input caching.", "pilot_candidates": pilot_n, "pilot_cost_usd": round(pilot_cost, 8), "candidate_count": len(items), "projected_candidate_evaluation_cost_usd": round(projected_stage, 8), "projected_experiment_total_after_evaluation_usd": round(prior_cost + projected_stage, 8)}
    if prior_cost + projected_stage > float(config["openai"]["total_spend_limit_usd"]):
        raise RuntimeError("Projected OpenAI cost exceeds the Experiment 6 $1.50 ceiling before full candidate evaluation")
    rest = client.classify(items[pilot_n:])
    by_id = {row["item_id"]: row for row in pilot + rest}
    output = []
    for candidate in candidates:
        result = by_id[str(candidate["video_id"])]
        output.append({**dict(candidate), **{k: result[k] for k in ("objective_video_relevance", "india_source_relevance", "predicted_signal_potential", "content_type")}, "evaluation_reason_short": result["reason_short"]})
    return output, client.usage.to_dict(), projection


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def select_probe_videos(config: Mapping[str, Any], evaluated: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    eligible = [dict(r) for r in evaluated if r["objective_video_relevance"] == "PASS" and str(r.get("prior_60_shortlist_overlap", "")).lower() not in {"true", "1"}]
    india_rank = {"STRONG": 0, "MODERATE": 1, "UNKNOWN": 2, "WEAK": 3}
    potential_rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    def order(row: Mapping[str, Any]) -> tuple[Any, ...]:
        return (india_rank[row["india_source_relevance"]], 0 if _int(row.get("comment_count")) > 0 else 1,
            potential_rank[row["predicted_signal_potential"]], -_int(row.get("comment_count")), int(row.get("best_search_rank") or 999), row["video_id"])
    high_pool = sorted([r for r in eligible if r["predicted_signal_potential"] in {"HIGH", "MEDIUM"}], key=order)
    low_pool = sorted([r for r in eligible if r["predicted_signal_potential"] == "LOW"], key=order)
    max_channel = int(config["selection"]["maximum_per_channel"])
    channel_counts: Counter[str] = Counter()
    selected: List[Dict[str, Any]] = []
    def take(pool: List[Dict[str, Any]], count: int, group: str) -> None:
        remaining = list(pool)
        types = ["personal_journey_transformation", "struggle_failure_regain", "condition_specific", "podcast_interview_conversation", "educational_how_to", "other"]
        while remaining and sum(r["probe_group"] == group for r in selected) < count:
            made_progress = False
            for content_type in types:
                for index, row in enumerate(remaining):
                    channel = str(row.get("channel_id") or row.get("channel_title"))
                    if row["content_type"] == content_type and channel_counts[channel] < max_channel:
                        remaining.pop(index); channel_counts[channel] += 1
                        selected.append({**row, "probe_group": group,
                            "selection_reason": f"PASS gate; {row['predicted_signal_potential']} predicted potential; India={row['india_source_relevance']}; comments={_int(row.get('comment_count'))}; diversity rotation={content_type}; channel cap={channel_counts[channel]}/{max_channel}."})
                        made_progress = True; break
                if sum(r["probe_group"] == group for r in selected) >= count:
                    break
            if not made_progress:
                break
    take(high_pool, int(config["selection"]["high_potential_target"]), "AI_HIGH_POTENTIAL")
    take(low_pool, int(config["selection"]["low_potential_control_target"]), "AI_LOW_POTENTIAL_CONTROL")
    for rank, row in enumerate(selected, 1):
        row["probe_selection_rank"] = rank
    return selected


def collect_comments(config: Mapping[str, Any], youtube_key: str, selected: Sequence[Mapping[str, Any]]) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]], Experiment3YouTubeClient]:
    yc = config["youtube"]
    client = Experiment3YouTubeClient(youtube_key, yc["comment_order"], yc["comment_text_format"], int(yc["comments_per_video"]), int(yc["comments_per_video"]), 30, int(yc["maximum_retries"]))
    rows: List[Dict[str, Any]] = []
    per_video: List[Dict[str, Any]] = []
    for video in selected:
        comments, audit = client.collect_video_comments(video)
        per_video.append(audit)
        for comment in comments:
            rows.append({**comment, "evidence_id": stable_evidence_id(str(comment["comment_id"])),
                "probe_group": video["probe_group"], "probe_selection_rank": video["probe_selection_rank"],
                "objective_video_relevance": video["objective_video_relevance"],
                "india_source_relevance": video["india_source_relevance"],
                "predicted_signal_potential": video["predicted_signal_potential"], "content_type": video["content_type"],
                "evaluation_reason_short": video["evaluation_reason_short"]})
    if len({r["evidence_id"] for r in rows}) != len(rows):
        raise ValueError("Stable Experiment 6 evidence IDs are not unique")
    return rows, per_video, client


def run_anchor_gate(config: Mapping[str, Any], api_key: str, remaining_spend: float) -> tuple[Experiment6StructuredClient, List[Dict[str, Any]], Dict[str, Any]]:
    c = api_config(config, batch_size=int(config["openai"]["qualification_batch_size"]), max_output=int(config["openai"]["qualification_maximum_output_tokens"]), spend_limit=remaining_spend)
    client = Experiment6StructuredClient(api_key, c, instructions=QUALIFICATION_INSTRUCTIONS, schema=QUALIFICATION_SCHEMA,
        schema_name="experiment6_comment_qualification", input_key="comments",
        input_fields=["item_id", "research_objective", "comment_text", "video_title"])
    items = [{"item_id": a[0], "research_objective": config["research"]["objective"], "comment_text": a[1], "video_title": a[2]} for a in ANCHORS]
    results = client.request_items(items)
    by_id = {row["item_id"]: row for row in results}
    checks = []
    passed = True
    for aid, text, title, relevance, basis, creative, pains in ANCHORS:
        actual = by_id[aid]
        type_ok = (set(pains).issubset(set(actual["pain_signal_types"])) if aid == "A10" else set(pains) == set(actual["pain_signal_types"]))
        ok = actual["objective_relevance"] == relevance and actual["relevance_basis"] == basis and actual["creative_signal_class"] == creative and type_ok
        passed &= ok
        checks.append({"anchor_id": aid, "passed": ok, "expected": {"objective_relevance": relevance, "relevance_basis": basis, "creative_signal_class": creative, "pain_signal_types": pains}, "actual": actual})
    gate = {"completed_at": utc_now(), "passed": passed, "all_10_required": True, "cases": checks, "usage": client.usage.to_dict()}
    return client, results, gate


def qualify_comments(config: Mapping[str, Any], client: Experiment6StructuredClient, comments: Sequence[Mapping[str, Any]], prior_cost: float) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    anchor_cost = float(client.usage.estimated_cost_usd)
    projected = anchor_cost * len(comments) / len(ANCHORS)
    projection = {"basis": "Observed first completed 10-anchor qualification cost per item scaled to all probe comments; larger batches may benefit from input caching.", "anchor_cost_usd": round(anchor_cost, 8), "comments_to_classify": len(comments), "projected_additional_qualification_cost_usd": round(projected, 8), "projected_experiment_total_usd": round(prior_cost + anchor_cost + projected, 8)}
    if prior_cost + anchor_cost + projected > float(config["openai"]["total_spend_limit_usd"]):
        raise RuntimeError("Projected OpenAI cost exceeds the Experiment 6 $1.50 ceiling before full comment qualification")
    items = [{"item_id": str(row["evidence_id"]), "research_objective": config["research"]["objective"], "comment_text": str(row["comment_text"]), "video_title": str(row["video_title"])} for row in comments]
    results = client.classify(items)
    by_id = {row["item_id"]: row for row in results}
    output = []
    for comment in comments:
        result = by_id[str(comment["evidence_id"])]
        output.append({**dict(comment), "objective_relevance": result["objective_relevance"], "relevance_basis": result["relevance_basis"], "creative_signal_class": result["creative_signal_class"], "pain_signal_types": " | ".join(result["pain_signal_types"]), "qualification_reason_short": result["reason_short"]})
    return output, projection


def rankdata(values: Sequence[float]) -> List[float]:
    indexed = sorted(enumerate(values), key=lambda x: x[1]); ranks = [0.0] * len(values); i = 0
    while i < len(indexed):
        j = i + 1
        while j < len(indexed) and indexed[j][1] == indexed[i][1]: j += 1
        rank = (i + 1 + j) / 2
        for k in range(i, j): ranks[indexed[k][0]] = rank
        i = j
    return ranks


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    if len(xs) < 3 or len(set(xs)) < 2 or len(set(ys)) < 2: return None
    rx, ry = rankdata(xs), rankdata(ys); mx, my = statistics.mean(rx), statistics.mean(ry)
    numerator = sum((a-mx)*(b-my) for a,b in zip(rx,ry)); denominator = math.sqrt(sum((a-mx)**2 for a in rx)*sum((b-my)**2 for b in ry))
    return None if denominator == 0 else numerator/denominator


def analyze(classified: Sequence[Mapping[str, Any]], selected: Sequence[Mapping[str, Any]]) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    by_video: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for row in classified: by_video[str(row["video_id"])].append(row)
    videos = []
    selected_by_id = {str(r["video_id"]): r for r in selected}
    for video_id, meta in selected_by_id.items():
        rows = by_video.get(video_id, []); primary = [r for r in rows if r["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL"]
        videos.append({"video_id": video_id, "video_url": meta["video_url"], "video_title": meta["title"], "video_channel": meta["channel_title"], "probe_group": meta["probe_group"], "probe_selection_rank": meta["probe_selection_rank"], "predicted_signal_potential": meta["predicted_signal_potential"], "india_source_relevance": meta["india_source_relevance"], "content_type": meta["content_type"], "comments_classified": len(rows), "primary_pain_signal_count": len(primary), "primary_pain_signal_rate": len(primary)/len(rows) if rows else 0, "secondary_journey_outcome_count": sum(r["creative_signal_class"] == "SECONDARY_JOURNEY_OUTCOME" for r in rows), "low_value_count": sum(r["creative_signal_class"] == "LOW_VALUE" for r in rows), "direct_primary_count": sum(r["relevance_basis"] == "DIRECT" for r in primary), "context_supported_primary_count": sum(r["relevance_basis"] == "CONTEXT_SUPPORTED" for r in primary), "primary_evidence_ids": " | ".join(str(r["evidence_id"]) for r in primary)})
    videos.sort(key=lambda r: (-int(r["primary_pain_signal_count"]), -float(r["primary_pain_signal_rate"]), int(r["probe_selection_rank"])))
    for rank, row in enumerate(videos, 1): row["yield_rank"] = rank; row["recommended_for_experiment_07"] = rank <= 10
    def group_stats(group: str) -> Dict[str, Any]:
        vr = [v for v in videos if v["probe_group"] == group]; cr = [r for r in classified if r["probe_group"] == group]
        counts = [int(v["primary_pain_signal_count"]) for v in vr]; rates = [float(v["primary_pain_signal_rate"]) for v in vr]
        primary_total = sum(counts)
        secondary_total = sum(r["creative_signal_class"] == "SECONDARY_JOURNEY_OUTCOME" for r in cr)
        low_total = sum(r["creative_signal_class"] == "LOW_VALUE" for r in cr)
        direct_primary = sum(r["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL" and r["relevance_basis"] == "DIRECT" for r in cr)
        context_primary = sum(r["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL" and r["relevance_basis"] == "CONTEXT_SUPPORTED" for r in cr)
        return {"videos": len(vr), "total_comments": len(cr),
            "primary_count": primary_total, "primary_rate": primary_total/len(cr) if cr else 0,
            "secondary_count": secondary_total, "secondary_rate": secondary_total/len(cr) if cr else 0,
            "low_value_count": low_total, "low_value_rate": low_total/len(cr) if cr else 0,
            "median_primary_count_per_video": statistics.median(counts) if counts else None,
            "median_primary_rate_per_video": statistics.median(rates) if rates else None,
            "videos_at_least_1_primary": sum(c >= 1 for c in counts), "percentage_videos_at_least_1_primary": sum(c >= 1 for c in counts)/len(vr) if vr else 0,
            "videos_at_least_2_primary": sum(c >= 2 for c in counts), "percentage_videos_at_least_2_primary": sum(c >= 2 for c in counts)/len(vr) if vr else 0,
            "videos_at_least_3_primary": sum(c >= 3 for c in counts), "percentage_videos_at_least_3_primary": sum(c >= 3 for c in counts)/len(vr) if vr else 0,
            "videos_at_least_5_primary": sum(c >= 5 for c in counts), "percentage_videos_at_least_5_primary": sum(c >= 5 for c in counts)/len(vr) if vr else 0,
            "direct_primary_count": direct_primary, "context_supported_primary_count": context_primary}
    classes = Counter(str(r["creative_signal_class"]) for r in classified); pain = Counter()
    for row in classified:
        if row["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL": pain.update(x for x in str(row["pain_signal_types"]).split(" | ") if x)
    score = {"LOW": 1.0, "MEDIUM": 2.0, "HIGH": 3.0}
    correlation = spearman([score[v["predicted_signal_potential"]] for v in videos], [float(v["primary_pain_signal_rate"]) for v in videos])
    direct_total = sum(r["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL" and r["relevance_basis"] == "DIRECT" for r in classified)
    context_total = sum(r["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL" and r["relevance_basis"] == "CONTEXT_SUPPORTED" for r in classified)
    summary = {"classification_distribution": {k: {"count": classes[k], "percentage": classes[k]/len(classified) if classified else 0} for k in ["PRIMARY_PAIN_SIGNAL", "SECONDARY_JOURNEY_OUTCOME", "LOW_VALUE"]}, "primary_relevance_basis": {"DIRECT": direct_total, "CONTEXT_SUPPORTED": context_total}, "primary_pain_signal_type_distribution": {k: pain[k] for k in PAIN_SIGNAL_TYPES}, "group_comparison": {"AI_HIGH_POTENTIAL": group_stats("AI_HIGH_POTENTIAL"), "AI_LOW_POTENTIAL_CONTROL": group_stats("AI_LOW_POTENTIAL_CONTROL")}, "directional_spearman_predicted_potential_vs_primary_rate": correlation, "top_10_sources_for_experiment_07": [{k: row[k] for k in ("yield_rank", "video_id", "video_url", "video_title", "video_channel", "probe_group", "content_type", "comments_classified", "primary_pain_signal_count", "primary_pain_signal_rate")} for row in videos[:10]]}
    return videos, summary


def run_experiment(config_path: Path, env_path: Path = Path(".env")) -> Dict[str, Any]:
    started = utc_now(); config = read_json(config_path); output_dir = Path(config["output_directory"]); output_dir.mkdir(parents=True, exist_ok=True)
    log: Dict[str, Any] = {"experiment_id": "experiment_06", "status": "running", "started_at": started, "model": config["openai"]["model"], "reasoning_effort": config["openai"]["reasoning_effort"], "openai_spend_ceiling_usd": config["openai"]["total_spend_limit_usd"], "openai_stages": {}, "youtube": {}, "cost_projections": {}, "methodological_deviations": [], "errors": []}
    write_json(output_dir / "research_config.json", {"experiment_id": "experiment_06", "created_at": started, **config["research"], "fresh_discovery_rule": "The legacy 18 static angles and prior 60-video shortlist are not used as the Experiment 6 source pool.", "historical_use_only": True})
    try:
        load_env_file(env_path); credentials = require_credentials(["OPENAI_API_KEY", "YOUTUBE_API_KEY"])
        historical_path = Path(config["historical_shortlist"]); historical_ids = {r["video_id"] for r in read_csv(historical_path)} if historical_path.is_file() else set()
        log["input_hashes_before"] = source_hashes(config_path, historical_path)
        families, strategy_usage = generate_strategy(config, credentials["OPENAI_API_KEY"], output_dir); log["openai_stages"]["search_strategy"] = strategy_usage
        matches, candidates, channels, youtube_client = discover(config, credentials["YOUTUBE_API_KEY"], families, historical_ids)
        write_csv(output_dir / "search_video_matches.csv", matches, MATCH_COLUMNS); write_csv(output_dir / "fresh_candidate_videos.csv", candidates, CANDIDATE_COLUMNS)
        log["youtube"]["discovery"] = {**youtube_client.quota_summary(), "raw_search_results": len(matches), "unique_videos": len(candidates), "unique_channels": len(channels), "api_errors": youtube_client.failures, "retries": youtube_client.retry_count}
        prior_cost = float(strategy_usage["estimated_cost_usd"])
        evaluated, eval_usage, eval_projection = evaluate_candidates(config, credentials["OPENAI_API_KEY"], candidates, prior_cost); log["openai_stages"]["candidate_evaluation"] = eval_usage; log["cost_projections"]["candidate_evaluation"] = eval_projection
        write_csv(output_dir / "ai_candidate_evaluation.csv", evaluated, EVALUATION_COLUMNS)
        selected = select_probe_videos(config, evaluated); write_csv(output_dir / "selected_probe_videos.csv", selected, SELECTED_COLUMNS)
        raw_comments, per_video, comment_client = collect_comments(config, credentials["YOUTUBE_API_KEY"], selected); write_csv(output_dir / "probe_comments_raw.csv", raw_comments, RAW_COMMENT_COLUMNS)
        log["youtube"]["comments"] = {"commentThreads_list_requests": comment_client.request_count, "estimated_quota_units": comment_client.request_count, "retries": comment_client.retry_count, "api_errors": comment_client.failures, "quota_issues": comment_client.quota_issues, "per_video": per_video}
        prior_cost += float(eval_usage["estimated_cost_usd"]); remaining = float(config["openai"]["total_spend_limit_usd"]) - prior_cost
        q_client, anchor_results, gate = run_anchor_gate(config, credentials["OPENAI_API_KEY"], remaining)
        snapshot = {"experiment_id": "experiment_06", "created_at": utc_now(), "model": config["openai"]["model"], "reasoning_effort": config["openai"]["reasoning_effort"], "responses_api_endpoint": "https://api.openai.com/v1/responses", "store": False, "qualification_prompt_exact": QUALIFICATION_INSTRUCTIONS, "qualification_schema": QUALIFICATION_SCHEMA, "candidate_evaluation_prompt_exact": EVALUATION_INSTRUCTIONS, "candidate_evaluation_schema": EVALUATION_SCHEMA, "pain_signal_types": PAIN_SIGNAL_TYPES, "anchors": [{"anchor_id": a[0], "comment_text": a[1], "video_title": a[2], "expected_objective_relevance": a[3], "expected_relevance_basis": a[4], "expected_creative_signal_class": a[5], "expected_pain_signal_types": a[6]} for a in ANCHORS], "first_completed_anchor_run": gate, "pricing_per_million_tokens_usd": config["openai"]["pricing_per_million_tokens_usd"], "spend_limit_usd": config["openai"]["total_spend_limit_usd"]}
        write_json(output_dir / "classifier_config_snapshot.json", snapshot); log["anchor_gate"] = gate
        if not gate["passed"]:
            log["status"] = "stopped_anchor_gate_failed"; log["completed_at"] = utc_now(); write_json(output_dir / "run_log.json", log); return log
        classified, qualification_projection = qualify_comments(config, q_client, raw_comments, prior_cost); log["cost_projections"]["comment_qualification"] = qualification_projection; log["openai_stages"]["comment_qualification_including_anchors"] = q_client.usage.to_dict()
        write_csv(output_dir / "probe_comments_classified.csv", classified, CLASSIFIED_COLUMNS)
        primary = [r for r in classified if r["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL"]; write_csv(output_dir / "primary_pain_comments.csv", primary, CLASSIFIED_COLUMNS)
        video_results, result_summary = analyze(classified, selected); write_csv(output_dir / "video_probe_yield_results.csv", video_results, VIDEO_RESULT_COLUMNS)
        historical = read_json(Path(config["historical_experiment5_log"])) if Path(config["historical_experiment5_log"]).is_file() else {}
        total_cost = float(strategy_usage["estimated_cost_usd"]) + float(eval_usage["estimated_cost_usd"]) + float(q_client.usage.estimated_cost_usd)
        total_quota = youtube_client.quota_summary(comment_client.request_count)
        summary = {"experiment_id": "experiment_06", "completed_at": utc_now(), "discovery": {"search_families": 18, "searches_executed": youtube_client.searches_executed, "raw_search_results": len(matches), "unique_videos": len(candidates), "unique_channels": len({r["channel_id"] for r in candidates}), "prior_60_shortlist_overlaps_observed_but_excluded_from_selection": sum(str(r["prior_60_shortlist_overlap"]).lower() == "true" for r in candidates), "video_relevance_gate": dict(Counter(r["objective_video_relevance"] for r in evaluated)), "india_source_relevance": dict(Counter(r["india_source_relevance"] for r in evaluated)), "predicted_signal_potential": dict(Counter(r["predicted_signal_potential"] for r in evaluated)), "content_types": dict(Counter(r["content_type"] for r in evaluated))}, "probe": {"videos_selected": len(selected), "high_potential_videos": sum(r["probe_group"] == "AI_HIGH_POTENTIAL" for r in selected), "low_potential_control_videos": sum(r["probe_group"] == "AI_LOW_POTENTIAL_CONTROL" for r in selected), "unique_channels": len({r["channel_id"] for r in selected}), "comments_retrieved": len(raw_comments), "comments_per_video": {r["video_id"]: r["comments_retrieved"] for r in per_video}}, "results": result_summary, "historical_experiment5_orientation_only": {"source": config["historical_experiment5_log"], "classification_distribution": historical.get("results", {}).get("classification_distribution"), "caveat": "Experiment 5 is historical orientation only. Its source pool and exact phrase-oriented discovery history differ, so rates are not a controlled causal benchmark."}, "api_and_cost": {"openai_total_estimated_cost_usd": round(total_cost, 8), "openai_spend_ceiling_usd": config["openai"]["total_spend_limit_usd"], "openai_stages": log["openai_stages"], "youtube_requests_and_quota": total_quota, "youtube_api_errors": youtube_client.failures + comment_client.failures, "youtube_retries": youtube_client.retry_count + comment_client.retry_count, "youtube_quota_issues": comment_client.quota_issues}, "methodological_deviations": log["methodological_deviations"]}
        write_json(output_dir / "experiment_06_summary.json", summary)
        log.update({"status": "completed", "completed_at": utc_now(), "results": summary, "outputs": [str(output_dir / p) for p in ["research_config.json", "search_strategy.json", "search_video_matches.csv", "fresh_candidate_videos.csv", "ai_candidate_evaluation.csv", "selected_probe_videos.csv", "probe_comments_raw.csv", "probe_comments_classified.csv", "video_probe_yield_results.csv", "primary_pain_comments.csv", "classifier_config_snapshot.json", "experiment_06_summary.json", "run_log.json"]], "input_hashes_after": source_hashes(config_path, historical_path)})
        write_json(output_dir / "run_log.json", log); return log
    except Exception as exc:
        log["status"] = "failed"; log["completed_at"] = utc_now(); log["errors"].append({"type": type(exc).__name__, "message": str(exc)[:1000]}); write_json(output_dir / "run_log.json", log); raise
