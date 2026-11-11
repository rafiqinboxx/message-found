"""Owner's normal product on loopback. Construction never dispatches research."""
import argparse,json,sqlite3
from pathlib import Path
from decimal import Decimal
from http.server import ThreadingHTTPServer
from audience_intelligence.app.private_product import ProductService,profile
from audience_intelligence.app.service import ResearchService
from audience_intelligence.app.web import make_handler,WebConfig
from audience_intelligence.environment import load_env_file
from audience_intelligence.app.counted_transports import CountedProviderTransports
ROOT=Path(__file__).resolve().parents[3];R=Path(__file__).resolve().parent

def build(db,*,credentials=None,opener=None):
    if not any(part.startswith('full_product') for part in db.parts):raise ValueError('Full product requires its separate database copy')
    template=json.loads((ROOT/'artifacts/live_validation/founder_company_market_20260913/journey.active.approved.json').read_text())
    with sqlite3.connect(db) as c:
        c.row_factory=sqlite3.Row
        user=dict(c.execute("SELECT * FROM users WHERE email='owner@example.invalid'").fetchone())
        c.execute('CREATE TABLE IF NOT EXISTS product_journeys (project_id TEXT PRIMARY KEY,path TEXT NOT NULL)')
        # The experiment is historical in this separate copy, never executable.
        legacy='prj_213cdb46abdf46b09538'
        old=c.execute('SELECT status FROM research_projects WHERE id=?',(legacy,)).fetchone()
        if old and old['status'] in {'QUEUED','RUNNING','SYNTHESIZING','CANCEL_REQUESTED','RESUMABLE'}:
            from audience_intelligence.app.database import utc_now
            c.execute("UPDATE research_projects SET status='CANCELLED' WHERE id=?",(legacy,))
            c.execute('INSERT INTO execution_ledger(project_id,source_job_id,event_type,payload_json,created_at) VALUES (?,NULL,?,?,?)',(legacy,'HISTORICAL_EXPERIMENT_RETIRED',json.dumps({'previous_status':old['status'],'reason':'Founder retired experimental launcher; original database and accounting preserved'}),utc_now()))
    cfg=profile(template,db,user,1000,Decimal('100'))
    path=db.parent/'product.json';path.write_text(json.dumps(cfg,indent=2))
    deps=CountedProviderTransports(cfg,credentials,opener=opener) if credentials else CountedProviderTransports.real_from_environment(cfg,ROOT/'.env')
    base=ResearchService.from_config(path,db,live_dependencies=deps)
    return ProductService(base,template,db.parent/'journeys',credentials,opener)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--database',type=Path,required=True);parser.add_argument('--port',type=int,default=8126)
    # Behind HTTPS the session cookie must carry Secure; on a plain-HTTP loopback it must not, or the browser
    # never sends it back and login cannot work. The deployment passes the flag; local use keeps the default.
    parser.add_argument('--secure-cookies',action='store_true');args=parser.parse_args()
    load_env_file(ROOT/'.env')
    service=build(args.database.resolve())
    print(f'Full product http://127.0.0.1:{args.port}/research/new — $100 default journey budget; no startup dispatch',flush=True)
    ThreadingHTTPServer(('127.0.0.1',args.port),make_handler(service,WebConfig(args.secure_cookies))).serve_forever()
