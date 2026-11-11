from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import asdict, dataclass
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple


GATE_VERSION = "experiment-02b-deterministic-v1"

DIRECT_TOPIC_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("weight_loss", r"\bweight\s*[- ]?\s*loss\b|\bweightloss\b"),
    ("lose_weight", r"\b(?:lose|losing|lost|reduce|reducing|reduced)\s+(?:the\s+)?weight\b"),
    ("fat_loss", r"\bfat\s*[- ]?\s*loss\b"),
    ("obesity", r"\b(?:obesity|obese|overweight)\b"),
    ("weight_management", r"\bweight\s+(?:management|reduction|control)\b"),
    ("weight_struggle", r"\b(?:struggl\w+\s+(?:to\s+lose|with)\s+weight|weight\s+struggl\w*)\b"),
    ("not_losing_weight", r"\b(?:not|isn['’]?t|aren['’]?t|can['’]?t|cannot)\s+(?:be\s+)?(?:losing|lose|reducing|reduce)\s+weight\b"),
    ("belly_fat_reduction", r"\b(?:lose|losing|reduce|reducing|burn|melt|remove|get rid of)\s+(?:the\s+)?belly\s+fat\b|\bbelly\s+fat\s+(?:loss|reduction)\b"),
    ("fat_to_fit", r"\bfat\s+to\s+fit\b"),
    ("midlife_weight_gain", r"\b(?:weight\s+gain|gain(?:s|ed|ing)?\s+weight)\b.{0,24}\bafter\s+40\b|\bafter\s+40\b.{0,24}\b(?:weight\s+gain|gain(?:s|ed|ing)?\s+weight)\b"),
    ("approved_condition_weight_gain", r"\b(?:pcos|pcod|thyroid|hypothyroid\w*|menopause|perimenopause|postpartum|post[ -]?pregnancy)\b.{0,80}\b(?:weight\s+gain|gain(?:s|ed|ing)?\s+weight)\b|\b(?:weight\s+gain|gain(?:s|ed|ing)?\s+weight)\b.{0,80}\b(?:pcos|pcod|thyroid|hypothyroid\w*|menopause|perimenopause|postpartum|post[ -]?pregnancy)\b"),
    ("hindi_weight_loss", r"(?:वजन|वज़न|वज़न|वेट)\s*(?:कम|घटा|घटाय|घटाए|घटाना|लॉस)|(?:कम|घटा|घटाय|घटाए)\w*\s*(?:वजन|वज़न|वज़न)"),
    ("hindi_obesity", r"\bmotapa\b|मोटापा|मोटापे"),
    ("romanized_weight_loss", r"\b(?:wazan|vajan|wajan|weight)\s+(?:kam|ghata\w*|ghat\w*)\b"),
    ("punjabi_weight_loss", r"(?:ਵੇਟ|weight|ਵਜ਼ਨ|ਵਜਨ).{0,18}(?:ਘਟ|ਘਟਾਉ)"),
    ("malayalam_weight_loss", r"(?:വണ്ണം|ഭാരം).{0,18}(?:കുറ|കുറയ്ക്ക|കുറച്ചു)"),
    ("tamil_weight_loss", r"(?:உடல்\s*)?(?:எடை|கொழுப்பு).{0,18}(?:குறை|குறைத்த|குறைக்க)"),
    ("telugu_weight_loss", r"(?:బరువు|కేజీలు).{0,18}(?:తగ్గ|తగ్గా)"),
)

REGAIN_OR_MAINTENANCE_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("weight_regain", r"\bweight\s+regain\w*\b|\bregain(?:ed|ing)?\s+(?:the\s+)?weight\b"),
    ("gained_weight_back", r"\b(?:gain|gained|gaining|put)\s+(?:the\s+)?weight\s+back\b|\bweight\s+came\s+back\b"),
    ("maintaining_loss", r"\bmaintain(?:ed|ing)?\s+(?:the\s+)?weight\s+loss\b|\bkeep(?:ing)?\s+(?:the\s+)?weight\s+off\b"),
    ("yo_yo_weight", r"\byo[ -]?yo\s+(?:diet|weight|weighting)\b"),
)

INTENTIONAL_GAIN_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("gain_weight_advice", r"\bhow\s+to\s+gain\s+weight\b|\bgain(?:ing)?\s+weight\s+(?:fast|quickly|naturally|easily)\b"),
    ("weight_gain_diet", r"\bweight\s+gain(?:ing)?\s+(?:diet|meal|food|foods|shake|shakes|plan|tips|series|journey|workout)\b"),
    ("weight_gain_food_or_advice", r"\b(?:foods?|tips?|diet|meal|shakes?|plan|workout)\s+(?:plan\s+)?(?:for\s+)?(?:rapid\s+|healthy\s+)?weight\s+gain\b"),
    ("healthy_or_natural_weight_gain", r"\b(?:healthy|rapid)\s+weight\s+gain\b|\bweight\s+gain\s*\(?naturally\)?\b"),
    ("skinny_weight_gain", r"\bskinny\w*.{0,30}\bweight\s+gain\b|\bweight\s+gain.{0,30}\bskinny\w*\b"),
    ("lean_pcos_weight_gain", r"\bgain\s+weight\s+in\s+lean\s+pcos\b"),
    ("muscle_gain", r"\b(?:muscle|mass)\s+(?:gain|gaining|building|growth)\b"),
    ("bulking", r"\b(?:bulk\s+up|bulking|lean\s+bulk)\b"),
    ("calorie_surplus", r"\bcalori(?:e|c)\s+surplus\b"),
    ("gain_kilograms", r"\bgain\s+\d+(?:\.\d+)?\s*(?:kg|kgs|kilograms?|kilos?|lb|lbs|pounds?)\b"),
    ("hindi_gain_weight", r"(?:वजन|वज़न|वज़न)\s*(?:बढ़|बढ़)|\b(?:wazan|vajan|wajan)\s+(?:badha|badh|badhao)\w*\b"),
)

APPROVED_CONTEXT_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("pcos_or_pcod", r"\bpcos\b|\bpcod\b|polycystic"),
    ("thyroid", r"\bthyroid\b|\bhypothyroid\w*\b"),
    ("menopause", r"\bmenopause\b|\bperimenopause\b|\bpostmenopaus\w*\b"),
    ("postpartum", r"\bpostpartum\b|\bpost[ -]?pregnancy\b|\bafter\s+pregnancy\b|\bc[ -]?section\b"),
    ("plateau", r"\bplateau\b|\bstuck\s+(?:in|on|with)\b"),
    ("failed_diet", r"\b(?:diet|diets|dieting)\s+(?:fail|fails|failed|failure|fades)\b|\bfailed\s+(?:diet|weight)\b"),
    ("cravings_or_emotional_eating", r"\bfood\s+cravings?\b|\bemotional\s+eating\b|\bfood\s+guilt\b"),
    ("body_image_or_stigma", r"\bbody\s+(?:image|shaming|positivity)\b|\bfat\s+(?:acceptance|stigma|shaming)\b|\bcalling\s+me\s+fat\b|\bcalled\s+me\s+fat\b"),
    ("personal_change", r"\b(?:my|real|personal)\s+(?:weight|fitness|body|health)?\s*(?:loss\s+)?(?:journey|transformation|story|experience)\b|\btransformation\s+story\b"),
    ("diet_failure_discussion", r"\bwhy\s+(?:most\s+)?diets?\s+(?:don['’]?t\s+work|fail)\b"),
    ("weight_gain_symptom", r"\bweight\s+gain\b|\bgain(?:s|ed|ing)?\s+weight\b"),
    ("overeating", r"\bover(?:eating|eat)\b|\beating\s+too\s+much\b"),
    ("metabolic_health", r"\bmetabolic\s+(?:health|crisis|disease)\b"),
    ("fasting_method", r"\b(?:omad|one\s+meal\s+a\s+day|intermittent\s+fasting)\b"),
    ("body_fat", r"\bbody\s+fat\b|\bvisceral\s+fat\b"),
)

MEDICATION_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("weight_management_medication", r"\b(?:ozempic|wegovy|mounjaro|zepbound|semaglutide|tirzepatide|retatrutide|glp[ -]?1|skinny\s+jabs?)\b"),
)


def _clean(value: Any) -> str:
    normalized = unicodedata.normalize("NFKC", html.unescape(str(value or "")))
    return " ".join(normalized.split()).casefold()


def _matches(text: str, patterns: Sequence[Tuple[str, str]]) -> List[str]:
    return [name for name, pattern in patterns if re.search(pattern, text, re.IGNORECASE)]


def _downward_weight_change(text: str) -> str | None:
    for pattern in (
        r"\b(\d{2,3}(?:\.\d+)?)\s*(?:kg|kgs|kilograms?|kilos?)\s+(?:to|se)\s+(\d{2,3}(?:\.\d+)?)\s*(?:kg|kgs|kilograms?|kilos?)\b",
        r"\bfrom\s+(\d{2,3}(?:\.\d+)?)\s*(?:kg|kgs|kilograms?|kilos?)\s+to\s+(\d{2,3}(?:\.\d+)?)\s*(?:kg|kgs|kilograms?|kilos?)\b",
    ):
        match = re.search(pattern, text, re.IGNORECASE)
        if match and float(match.group(1)) > float(match.group(2)):
            return f"downward_weight_change={match.group(1)}kg_to_{match.group(2)}kg"
    lost = re.search(r"\b(?:lost|lose|losing|dropped|shed|reduced)\s+(\d+(?:\.\d+)?)\s*(?:kg|kgs|kilograms?|kilos?|lb|lbs|pounds?)\b", text, re.IGNORECASE)
    return f"explicit_amount_lost={lost.group(1)}" if lost else None


def _pipe_values(value: Any) -> List[str]:
    return [part.strip() for part in str(value or "").split("|") if part.strip()]


def _evidence(field: str, names: Iterable[str]) -> List[str]:
    return [f"{field}:{name}" for name in names]


@dataclass(frozen=True)
class GateResult:
    passed: bool
    rule: str
    reason: str
    positive_evidence: str
    negative_evidence: str
    evidence_fields: str

    def as_columns(self) -> Dict[str, Any]:
        return {
            "relevance_gate_pass": self.passed,
            "relevance_rule": self.rule,
            "relevance_reason": self.reason,
            "relevance_positive_evidence": self.positive_evidence,
            "relevance_negative_evidence": self.negative_evidence,
            "relevance_evidence_fields": self.evidence_fields,
        }


def evaluate_relevance(row: Mapping[str, Any], description_lead_characters: int = 1600) -> GateResult:
    title = _clean(row.get("title"))
    description = _clean(row.get("description"))
    description_lead = description[:description_lead_characters]
    tags = _clean(row.get("tags"))
    family_ids = _pipe_values(row.get("family_ids"))
    query_groups = set(_pipe_values(row.get("query_groups")))

    title_regain = _matches(title, REGAIN_OR_MAINTENANCE_PATTERNS)
    title_gain = _matches(title, INTENTIONAL_GAIN_PATTERNS)
    if title_gain and not title_regain:
        return GateResult(False, "reject_intentional_weight_gain_or_bulking", "Rejected: title is about intentional weight gain, bulking, or muscle gain rather than losing or managing excess weight.", "", " | ".join(_evidence("title", title_gain)), "title")

    title_direct = _matches(title, DIRECT_TOPIC_PATTERNS)
    amount_change = _downward_weight_change(title)
    if title_direct or title_regain or amount_change:
        evidence = _evidence("title", title_direct + title_regain)
        if amount_change:
            evidence.append(f"title:{amount_change}")
        return GateResult(True, "pass_explicit_title_topic", "Eligible: title explicitly identifies weight loss, obesity, difficulty losing weight, loss maintenance/regain, or a downward weight change.", " | ".join(evidence), "", "title")

    title_context = _matches(title, APPROVED_CONTEXT_PATTERNS)
    title_medication = _matches(title, MEDICATION_PATTERNS)
    lead_direct = _matches(description_lead, DIRECT_TOPIC_PATTERNS)
    lead_regain = _matches(description_lead, REGAIN_OR_MAINTENANCE_PATTERNS)
    lead_amount = _downward_weight_change(description_lead)
    tag_direct = _matches(tags, DIRECT_TOPIC_PATTERNS)
    tag_regain = _matches(tags, REGAIN_OR_MAINTENANCE_PATTERNS)

    if title_medication and (lead_direct or lead_regain or tag_direct or tag_regain):
        evidence = _evidence("title", title_medication) + _evidence("description_lead", lead_direct + lead_regain) + _evidence("tags", tag_direct + tag_regain)
        return GateResult(True, "pass_weight_management_medication_with_context", "Eligible: title names a weight-management medication and existing description/tags explicitly connect it to weight loss or obesity.", " | ".join(evidence), "", "title | description_lead | tags")

    tag_only_generic_weight_gain = title_context == ["weight_gain_symptom"] and not (lead_direct or lead_regain or lead_amount)
    if title_context and not tag_only_generic_weight_gain and (lead_direct or lead_regain or lead_amount or tag_direct or tag_regain):
        evidence = _evidence("title", title_context) + _evidence("description_lead", lead_direct + lead_regain) + _evidence("tags", tag_direct + tag_regain)
        if lead_amount:
            evidence.append(f"description_lead:{lead_amount}")
        return GateResult(True, "pass_approved_context_with_explicit_weight_management_evidence", "Eligible: an approved lived-experience context in the title is explicitly tied to weight loss, obesity, maintenance, or regain in existing metadata.", " | ".join(evidence), "", "title | description_lead | tags")

    full_description_direct = _matches(description, DIRECT_TOPIC_PATTERNS)
    full_tags_direct = tag_direct + tag_regain
    condition_only = _matches(title, APPROVED_CONTEXT_PATTERNS[:4])
    broad_or_supplementary_only = "supplementary_long_form" in query_groups or any(family_id in {"angle-10", "angle-16"} for family_id in family_ids)
    if condition_only:
        return GateResult(False, "reject_related_condition_without_substantive_weight_management_context", "Rejected: title concerns an approved related condition, but title/description lead/tags do not make weight management a substantive topic.", "", " | ".join(_evidence("description_outside_lead", full_description_direct)), "title | description | tags")
    if tag_only_generic_weight_gain:
        return GateResult(False, "reject_weight_gain_without_loss_or_management_context", "Rejected: generic weight-gain wording and tags alone do not establish difficulty losing weight, obesity, regain, or another approved weight-management context.", "", " | ".join(_evidence("tags_only", full_tags_direct)), "title | description_lead | tags")
    if broad_or_supplementary_only:
        return GateResult(False, "reject_broad_or_supplementary_provenance_without_explicit_topic_context", "Rejected: broad-angle or supplementary search provenance is not eligibility evidence, and metadata lacks a substantive weight-loss/obesity connection.", "", " | ".join(_evidence("description_outside_lead", full_description_direct) + _evidence("tags_only", full_tags_direct)), "query_provenance | title | description | tags")
    return GateResult(False, "reject_no_substantive_weight_loss_or_obesity_evidence", "Rejected: existing title, description lead, and tags do not substantively establish weight-loss/obesity lived-experience relevance.", "", " | ".join(_evidence("description_outside_lead", full_description_direct) + _evidence("tags_only", full_tags_direct)), "title | description | tags | query_provenance")


def gate_definition() -> Dict[str, Any]:
    return {
        "gate_version": GATE_VERSION,
        "decision_order": [
            "Reject intentional weight gain, bulking, or muscle gain unless explicit regain/maintenance language is present.",
            "Pass explicit title evidence for weight loss, obesity, loss difficulty, maintenance/regain, or downward weight change.",
            "Pass weight-management medications only when description/tags explicitly connect them to weight loss or obesity.",
            "Pass approved related contexts only when description lead/tags explicitly connect them to weight management.",
            "Reject broad-angle or supplementary provenance when substantive topic evidence is absent.",
            "Reject all remaining candidates lacking substantive observable topic evidence.",
        ],
        "query_provenance_policy": "Provenance is preserved for audit and diversity sampling but cannot independently pass the relevance gate.",
        "description_policy": "Only the configured leading description characters can rescue an ambiguous title; later description matches are audit evidence only.",
        "pattern_groups": {
            "direct_topic": [{"name": name, "regex": regex} for name, regex in DIRECT_TOPIC_PATTERNS],
            "regain_or_maintenance": [{"name": name, "regex": regex} for name, regex in REGAIN_OR_MAINTENANCE_PATTERNS],
            "intentional_gain": [{"name": name, "regex": regex} for name, regex in INTENTIONAL_GAIN_PATTERNS],
            "approved_context": [{"name": name, "regex": regex} for name, regex in APPROVED_CONTEXT_PATTERNS],
            "medication": [{"name": name, "regex": regex} for name, regex in MEDICATION_PATTERNS],
        },
    }
