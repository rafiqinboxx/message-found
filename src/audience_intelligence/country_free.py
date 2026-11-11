"""Country-free wording for NEW research (qualified-experience-v5, v6 and v7; v7 sends the v6 wording). Historical constants stay frozen.

Earlier prompts carried India-specific examples, Indian-language lists and target-market eligibility
wording. They remain byte-identical because historical run identities hash them. V5 runs select these
derived variants instead; each replacement must match its source exactly once, so any drift in the
frozen originals fails loudly rather than silently leaving old wording in place.
"""
from audience_intelligence.qualification import VERSION_V5, VERSION_V6, V6_CONTRACT_VERSIONS, COUNTRY_FREE_VERSIONS


def _derive(base, replacements, label):
    text = base
    for old, new in replacements:
        if text.count(old) != 1:
            raise ValueError(f'{label}: expected wording not found exactly once: {old[:60]!r}')
        text = text.replace(old, new)
    return text


def comment_instructions(base, version):
    if version not in COUNTRY_FREE_VERSIONS:
        return base
    return _derive(base, [
        ('"Being Indian I\'m scared because of family history and cultural eating\nhabits" is MEDIUM.',
         '"I\'m scared because of my family history and the way my family eats" is MEDIUM.'),
        ('Assess Hindi, Hinglish, Tamil, Marathi, other Indian languages, romanized language, and code-mixed\ncomments by the same criteria.',
         'Assess comments in any language, romanized language or code-mixed language by the same criteria.'),
        *([('- CONTEXT_SUPPORTED only when the comment already contains substantive evidence and the video\n  title/topic resolves real ambiguity. Context must not manufacture an experience.',
            '- CONTEXT_SUPPORTED only when the comment itself states the experience and the video title/topic only\n  resolves what it refers to. Context must not supply an experience the comment does not state.')]
          if version in V6_CONTRACT_VERSIONS else []),
    ], 'comment instructions')


def plan_instructions(base, version):
    if version not in COUNTRY_FREE_VERSIONS:
        return base
    return _derive(base, [
        ("10. India / local / code-mixed expressions — regional, vernacular and code-mixed phrasing in the target market's own languages; for India, Hinglish and Indian-language wording",
         "10. Local / vernacular / code-mixed expressions — everyday, regional and code-mixed phrasing people actually use, in whatever language the topic is discussed"),
    ], 'planning instructions')


def x_instructions(base, version):
    if version not in COUNTRY_FREE_VERSIONS:
        return base
    return _derive(base, [
        ('Topic defines the experience being researched and target_market defines Region.',
         'Topic defines the experience being researched. This research is not country-specific; target_market is not an eligibility criterion.'),
        ('Assess Hindi, Hinglish and all Indian/code-mixed languages by\nthe same criteria',
         'Assess any language, romanized or code-mixed text by\nthe same criteria'),
    ], 'X classification instructions')


def shared_prompt(base, version):
    if version not in COUNTRY_FREE_VERSIONS:
        return base
    return _derive(base, [
        ('Topic and market define eligibility.', 'Topic defines eligibility; this research is not country-specific.'),
        ('suited to the target market;', 'suited to the topic;'),
        ('Geographic/cultural terms are optional discovery aids, never proof of author location. Avoid\nrequiring a country-name group in every query; people in a market need not name it in each post.',
         'A geographic phrase in the topic may guide discovery, but no query or judgment may require a\ncountry, and no place name verifies where a speaker lives.'),
    ], 'shared interpretation prompt')
