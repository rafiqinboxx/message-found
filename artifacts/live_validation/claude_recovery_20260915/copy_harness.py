"""Copy-only harness: founder DB + one project's accounting sidecar, rebound so the copy is its own run (the real
files are only read). Same rebinding as claude_recovery_20260914/verify_brief_recovery_prj_6b0e.make_copy."""
import json, shutil, sqlite3, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]
from audience_intelligence.app.accounting_shadow import digest, encoded
FOUNDER = ROOT / 'var/live_validation/phase2c_20260908/full_product_founder'


def make_copy(pid, rebind_counts=True):
    sidecar = ROOT / 'var/live_validation/phase2c_20260908/runs' / pid / 'accounting-v1.shadow.sqlite3'
    with sqlite3.connect((FOUNDER / 'founder.sqlite3').as_uri() + '?mode=ro', uri=True) as c:
        journey_real = Path(c.execute('SELECT path FROM product_journeys WHERE project_id=?', (pid,)).fetchone()[0])
    base = Path(tempfile.mkdtemp(prefix='full_product_claude_qa_copy_', dir=ROOT / 'var/live_validation/phase2c_20260908'))
    db = base / 'founder.sqlite3'
    with sqlite3.connect((FOUNDER / 'founder.sqlite3').as_uri() + '?mode=ro', uri=True) as a, sqlite3.connect(db) as b:
        a.backup(b)
    run_dir = base / 'runs' / pid; run_dir.mkdir(parents=True)
    shutil.copyfile(sidecar, run_dir / 'accounting-v1.shadow.sqlite3')
    cfg = json.loads(journey_real.read_text())
    for block in (cfg['owner_authorization'], cfg['prospective_execution']['run_authorization']):
        block['database_path'] = str(db.resolve())
    journey = base / 'journey.json'; journey.write_text(encoded(cfg))
    with sqlite3.connect(db) as c:
        identity = json.loads(c.execute('SELECT identity_json FROM live_runs WHERE project_id=?', (pid,)).fetchone()[0])
        old_hash = digest(identity); identity['config'] = json.loads(encoded(cfg)); new_hash = digest(identity)
        guards = dict(c.execute("SELECT name, sql FROM sqlite_master WHERE name IN ('live_run_immutable','owner_submission_immutable')").fetchall())
        for name in guards: c.execute('DROP TRIGGER ' + name)
        c.execute('UPDATE live_runs SET identity_json=?, identity_hash=?, output_dir=? WHERE project_id=?', (encoded(identity), new_hash, str(run_dir), pid))
        c.execute('UPDATE owner_submissions SET config_hash=? WHERE project_id=?', (digest(cfg), pid))
        for sql in guards.values(): c.execute(sql)
        c.execute('INSERT OR REPLACE INTO product_journeys VALUES (?,?)', (pid, str(journey)))
    with sqlite3.connect(run_dir / 'accounting-v1.shadow.sqlite3') as s:
        contract = json.loads(s.execute('SELECT contract FROM counted_run').fetchone()[0])
        assert contract['run'] == old_hash + ':' + pid
        contract['run'] = new_hash + ':' + pid; contract['candidate'] = cfg['prospective_execution']
        s.execute('DELETE FROM counted_run'); s.execute('INSERT INTO counted_run VALUES (?,?)', (contract['run'], encoded(contract)))
        if rebind_counts:
            for key, identity_json in s.execute('SELECT key, identity FROM counted_counts').fetchall():
                ident = json.loads(identity_json)
                if ident.get('run_id') == old_hash + ':' + pid:
                    ident['run_id'] = new_hash + ':' + pid; new_key = digest(ident)
                    s.execute('UPDATE counted_counts SET key=?, identity=? WHERE key=?', (new_key, encoded(ident), key))
                    s.execute('UPDATE counted_http_metadata SET key=? WHERE key=?', (new_key, key))
    return dict(db=db, journey=journey, run_dir=run_dir, sidecar=sidecar, journey_real=journey_real)
