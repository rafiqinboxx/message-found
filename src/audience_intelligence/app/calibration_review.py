"""Offline review selection/scoring. Human judgments, not a second model pass."""
import hashlib
from collections import defaultdict

DEFECTS = {'UNRELATED_NEWS', 'THIRD_PARTY_INSULT', 'EXPLICIT_SOLICITATION', 'UNSUPPORTED_MARKET'}


def review_sample(records, per_source=30):
    """All admissions plus deterministic, reason-stratified screened rejections.

    records: evidence_id, platform, admitted, rejection_reason, origin_id, author_id.
    The rejection sample is purposive; its error fraction is not population recall.
    """
    result = [r['evidence_id'] for r in records if r['admitted']]
    for platform in ('YOUTUBE', 'X'):
        groups = defaultdict(list)
        for r in records:
            if r['platform'] == platform and not r['admitted']:
                groups[r.get('rejection_reason', 'UNSPECIFIED')].append(r['evidence_id'])
        for group in groups.values():
            group.sort(key=lambda k: hashlib.sha256(('market-calibration-v2|'+k).encode()).hexdigest())
        chosen=[]
        while len(chosen) < per_source and any(groups.values()):
            for key in sorted(groups):
                if groups[key] and len(chosen) < per_source: chosen.append(groups[key].pop(0))
        result.extend(chosen)
    return result


def assess(records, judgments, *, held_microusd, accounting_complete, synthesis_valid):
    """judgments keyed by ID: qualified bool, defects list, optional reason.

    Targets do not determine acceptance. Missing reviews/capability/synthesis make
    this INCONCLUSIVE. Obvious admitted defects cannot hide in average precision.
    """
    ids=[r['evidence_id'] for r in records]
    if len(ids) != len(set(ids)): raise ValueError('duplicate review record')
    required=set(review_sample(records));missing=sorted(required-set(judgments))
    for key in required & set(judgments):
        if type(judgments[key].get('qualified')) is not bool or not isinstance(judgments[key].get('defects'), list):
            raise ValueError('incomplete review judgment')
    problems=[];inconclusive=[];metrics={}
    if missing: inconclusive.append('required reviews missing')
    if not accounting_complete: inconclusive.append('unresolved accounting/capability')
    if not synthesis_valid: inconclusive.append('no valid combined synthesis')
    if type(held_microusd) is not int or held_microusd < 0: raise ValueError('unknown monetary exposure')
    if held_microusd > 4000000: problems.append('total cap exceeded')
    for platform in ('YOUTUBE','X'):
        rows=[r for r in records if r['platform']==platform]
        admitted=[r for r in rows if r['admitted']]
        reviewed=[r for r in admitted if r['evidence_id'] in judgments]
        correct=[r for r in reviewed if judgments[r['evidence_id']]['qualified']]
        rejected=[r for r in rows if not r['admitted'] and r['evidence_id'] in required and r['evidence_id'] in judgments]
        false_exclusions=sum(judgments[r['evidence_id']]['qualified'] for r in rejected)
        precision=len(correct)/len(reviewed) if reviewed else None
        origins=len({r['origin_id'] for r in correct if r.get('origin_id')})
        authors=len({r['author_id'] for r in correct if r.get('author_id')})
        defects=[r['evidence_id'] for r in reviewed if DEFECTS & set(judgments[r['evidence_id']]['defects'])]
        if len(correct)<20 or origins<5 or authors<10: inconclusive.append(platform+' below evidence/diversity minimum')
        if precision is not None and precision<0.9: problems.append(platform+' precision below 90%')
        if defects: problems.append(platform+' obvious admitted defects require investigation')
        if rejected and false_exclusions/len(rejected)>0.2: problems.append(platform+' sampled false exclusions above 20%; investigate yield')
        metrics[platform]={'screened':len(rows),'admitted':len(admitted),'reviewed_admitted':len(reviewed),
            'adjudicated_qualified':len(correct),'precision':precision,'screened_qualified_yield':len(admitted)/len(rows) if rows else None,
            'reviewed_rejections':len(rejected),'sampled_false_exclusions':false_exclusions,
            'false_exclusion_fraction_in_stratified_sample':false_exclusions/len(rejected) if rejected else None,
            'independent_origins':origins,'distinct_authors':authors,'admitted_defect_ids':defects}
    correct_total=sum(m['adjudicated_qualified'] for m in metrics.values())
    return {'outcome':'INVESTIGATE' if problems else 'INCONCLUSIVE' if inconclusive else 'CALIBRATION_CRITERIA_MET',
        'problems':problems,'inconclusive_reasons':inconclusive,'missing_review_ids':missing,'sources':metrics,
        'held_microusd':held_microusd,'microusd_per_adjudicated_qualified':held_microusd/correct_total if correct_total else None,
        'limitation':'Small purposive calibration; does not establish universal accuracy or population recall.'}
