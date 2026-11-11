"""Existing video window, anchored once per prospective run; no comment-age gate."""
from datetime import datetime, timezone

def parse(value):
    if not isinstance(value,str) or not value.strip(): raise ValueError('missing publication date')
    try: point=datetime.fromisoformat(value.replace('Z','+00:00'))
    except ValueError: raise ValueError('invalid publication date') from None
    if point.tzinfo is None: raise ValueError('publication date needs timezone')
    return point.astimezone(timezone.utc)

def years_before(point, years):
    try: return point.replace(year=point.year-years)
    except ValueError: return point.replace(year=point.year-years,day=28)

def decision(value, reference, observations=()):
    try:
        point,ref=parse(value),parse(reference)
        if any(parse(other)!=point for other in observations): return 'CONTRADICTORY'
    except ValueError as error: return str(error).upper().replace(' ','_')
    if point>ref: return 'FUTURE'
    if point<years_before(ref,2): return 'OUTSIDE_TWO_YEARS'
    return 'RECENT' if point>=years_before(ref,1) else 'BACKFILL'

def allowed(value,reference,observations=()):
    return decision(value,reference,observations) in {'RECENT','BACKFILL'}
