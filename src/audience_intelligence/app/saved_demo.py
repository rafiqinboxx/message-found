"""Explicit saved demo replay; no provider or accounting operations."""
import re
from html import escape

def designated(database,pid):
    with database.connect() as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='saved_demo_projects'").fetchone():return False
        return bool(c.execute('SELECT 1 FROM saved_demo_projects WHERE project_id=?',(pid,)).fetchone())

def lock_inputs(body):
    # Keep the approved controls; disable only editing and client-side generation.
    body=body.replace('data-downstream-generate','').replace('data-gap-add','').replace('data-gap-remove','')
    body=re.sub(r'<input\b(?![^>]*type="hidden")', '<input readonly',body)
    body=body.replace('<textarea','<textarea readonly')
    def select(m):
        block=m.group(0);name=re.search(r'name="([^"]+)"',block).group(1)
        opts=re.findall(r'<option value="([^"]*)"([^>]*)>',block)
        val=next((v for v,attrs in opts if 'selected' in attrs),opts[0][0] if opts else '')
        return block.replace('<select','<select disabled',1)+f'<input type="hidden" name="{name}" value="{escape(val,quote=True)}">'
    body=re.sub(r'<select\b.*?</select>',select,body,flags=re.S)
    body=re.sub(r'<button([^>]*type="button"[^>]*)>',r'<button disabled\1>',body)
    # Checkbox readonly has no browser effect, so keep its submitted value hidden.
    def checkbox(m):
        tag=m.group(0);name=re.search(r'name="([^"]+)"',tag)
        hidden=f'<input type="hidden" name="{name.group(1)}" value="on">' if name and 'checked' in tag else ''
        return tag.replace('<input','<input disabled',1)+hidden
    return re.sub(r'<input\b[^>]*type="checkbox"[^>]*>',checkbox,body)

def verify_submission(detail,kind,submission):
    rows=detail['downstream_outputs'].get(kind,[])
    saved=next((r for r in reversed(rows) if r['status']=='SUCCEEDED'),None)
    if not saved:raise ValueError('No saved final output is available for this feature.')
    prior=saved['inputs'];submitted=submission or {}
    keys={'LANGUAGE_GAP':['messages','website','response'],'HOOK':['source','count','include','avoid'],'MARKETING_BRIEF':['purpose','audience','metrics','use_gap']}[kind]
    for key in keys:
        expected=prior.get(key,'');actual=submitted.get(key,'')
        if key=='messages':
            expected=[{'text':str(r.get('text','')),'where':str(r.get('where',''))} for r in expected]
        elif key=='use_gap':expected=bool(expected);actual=str(actual).lower() in {'on','true','1'}
        else:expected=str(expected);actual=str(actual)
        if actual!=expected:raise ValueError('Saved demo inputs cannot be changed. Reopen the feature to replay its original result.')
    return {'saved_replay':True,'id':saved['id']}
