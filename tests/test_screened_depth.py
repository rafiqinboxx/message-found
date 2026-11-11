"""Synthetic offline screened-depth and source-date contracts; no capacity claim."""
import copy,json,sqlite3,unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch
from audience_intelligence.depth import VERSION,allocation
from audience_intelligence.qualification import preflight
from audience_intelligence.app.live_safety import OfflineTransports,SafetyError
from audience_intelligence.app.service import ResearchService
from audience_intelligence.app.domain import SourceAllocation
from audience_intelligence.app.workspace_views import _progress_payload,_progress_view,_evidence_export_rows,_evidence_library
from audience_intelligence.production.recency import decision
from tests import test_qualified_experience as qualified_tests
from tests.test_qualified_experience import QualifiedFake,POLICY
from tests.test_phase2c_live_wiring_offline import Phase2CTree,armed_config

class ScreenedFake(QualifiedFake):
    def youtube(self,resource,params):
        raw=super().youtube(resource,params)
        if resource=='search':
            for item in raw['items']: item['snippet']={'publishedAt':'2026-06-01T00:00:00Z'}
        return raw

class ScreenedWiringTests(unittest.TestCase):
    def setUp(self):
        c=armed_config('smoke',qualification=POLICY,source_topup_limits={'YOUTUBE':25,'X':25})
        a=c['allocation'];c['depth_contract']={'version':VERSION,'source_weights':a}
        self.tree=Phase2CTree(c);self.fake=ScreenedFake()
        self.service=ResearchService.from_config(self.tree.config_path,self.tree.database,
            live_dependencies=OfflineTransports(self.fake.sol,self.fake.youtube,self.fake.x))
        self.repo=self.service.repository
        self.service.initialize_admin('screen@example.test','QA','synthetic test password only','QA')
        self.user=self.repo.user_by_email('screen@example.test')
        self.pid=self.service.create_research(self.user,company_name='QA',topic='Financial Freedom',target_market='India',depth=150,start=False)
        self.rt=self.service.live_runtime
    tearDown=qualified_tests.QualifiedWiringTests.tearDown
    run_source=qualified_tests.QualifiedWiringTests.run_source
    def test_both_adapters_count_rejections_and_resume_once(self):
        for platform in ('YOUTUBE','X'):
            result,job=self.run_source(platform,2)
            self.assertEqual(result.actual_depth,2,platform)
            self.repo.complete_job(job['id'],status=result.status)
        m=self.repo.qualification_measures(self.pid)
        self.assertEqual(m['screened_records'],4)
        self.assertLess(m['qualified_experiences'],4)
        self.assertEqual(self.repo.project(self.pid)['conversations_analyzed'],4)
        calls=len(self.fake.calls)
        for platform in ('YOUTUBE','X'): self.run_source(platform,2)
        self.assertEqual(len(self.fake.calls),calls)
        self.assertEqual(self.repo.qualification_measures(self.pid),m)
        first,_=self.run_source('YOUTUBE',4)
        self.assertEqual(first.actual_depth,4)
        self.assertEqual(self.repo.depth_count(self.pid),6)
    def test_recency_requires_retained_metadata_and_refuses_bad_resume(self):
        self.run_source('YOUTUBE',2)
        from audience_intelligence.app.live_integration import GuardedYouTube
        from audience_intelligence.production.models import VideoMetadata
        gateway=GuardedYouTube(self.rt,self.pid)
        prepared=json.loads((Path(self.rt.run_info(self.pid)['output_dir'])/'youtube/checkpoints/prepared.json').read_text())
        video=VideoMetadata.from_mapping(prepared['videos'][0])
        self.assertTrue(gateway.eligible_video(video))
        self.assertFalse(gateway.eligible_video(replace(video,publish_date='2021-02-13T11:34:02Z')))
        self.assertFalse(gateway.eligible_video(replace(video,video_id='missing-metadata')))
        before=len(self.fake.calls)
        with self.assertRaises(SafetyError): gateway.fetch_comment_page(replace(video,publish_date=''),None,10,'relevance')
        self.assertEqual(len(self.fake.calls),before)
        self.assertIn('publishedAfter',gateway._recency_search_params())
        reference=self.repo.depth_contract(self.pid)['reference_time']
        self.assertEqual(GuardedYouTube(self.rt,self.pid).recency_reference,reference)
    def test_all_request_depths_refuse_capacity_before_creation_or_dispatch(self):
        before=len(self.repo.projects(self.user['workspace_id']))
        for depth in (1000,2000,3000):
            self.service.config['allocation']={'YOUTUBE':depth*2//3,'X':depth-depth*2//3}
            self.service.config['research_context']={'topic':'Financial Freedom','market':'India'}
            with self.assertRaisesRegex(SafetyError,'before collection'):
                self.service.create_research(self.user,company_name='QA',topic='Financial Freedom',target_market='India',depth=depth,start=False)
        self.assertEqual(len(self.repo.projects(self.user['workspace_id'])),before)
        self.assertEqual(self.fake.calls,[])
        self.assertIsNotNone(self.repo.workspace_summary(self.user['workspace_id']))

    def test_all_depths_persist_unique_screening_stop_and_keep_quality_gate(self):
        for depth in (1000,2000,3000):
            with self.subTest(depth=depth):
                config={'depth_contract':{'version':VERSION,'source_weights':{'YOUTUBE':40,'X':60}},'allocation':{'YOUTUBE':60,'X':90}}
                targets=allocation(config,depth)
                pid,jobs=self.repo.create_project_with_plan(user=self.user,topic='SYNTHETIC OFFLINE FIXTURE',target_market='India',depth=depth,
                    interpretation={},allocator_label='Synthetic screened test',allocations=[SourceAllocation(platform=k,assigned_depth=v,reason='synthetic',maximum_topup=depth//10) for k,v in targets.items()])
                self.rt.register(pid) # fake identity only; never dispatch
                with self.repo.database.transaction() as c:
                    c.execute("INSERT INTO live_attempts(id,project_id,operation_key,kind,request_hash,exposure_json,status,response_json,held_microusd) VALUES (?,?,?,?,?,?,?,?,?)",('fixture-'+pid,pid,'synthetic:classification','SOL','synthetic','{}','SUCCEEDED_RECONCILED','{}',0))
                    for platform,target in targets.items():
                        for i in range(target-(10 if platform=='X' else 0)):
                            c.execute('INSERT INTO screened_experiences VALUES (?,?,?,?,?,?,?,?,?)',(pid,f'SYNTHETIC-{platform}-{i}',jobs[platform],platform,json.dumps({'evidence_id':f'SYNTHETIC-{platform}-{i}','platform':platform,'verbatim_text':f'Entirely synthetic {platform} record {i}','source_timestamp':'2026-09-12T00:00:00Z','source_url':'https://example.invalid/synthetic','classification':'LOW'}),'{}',0,'fixture-'+pid,'2026-09-12T00:00:00Z'))
                    # Same record is a retry, never another unit.
                    c.execute('INSERT OR IGNORE INTO screened_experiences SELECT * FROM screened_experiences WHERE project_id=?',(pid,))
                self.repo.complete_job(jobs['YOUTUBE'],status='COMPLETED')
                self.repo.complete_job(jobs['X'],status='EXHAUSTED_PARTIAL',reason='synthetic bounded retrieval stop')
                self.assertEqual(self.repo.depth_count(pid),depth-10)
                # Exercise the same bounded redistribution used by the coordinator.
                with self.repo.database.transaction() as c:
                    c.execute("UPDATE source_plan_entries SET config_snapshot_json=? WHERE id=(SELECT plan_entry_id FROM source_jobs WHERE id=?)",(json.dumps({'supports_coordinator_topup':True}),jobs['YOUTUBE']))
                with patch.object(self.service.coordinator,'_run_job') as rerun:
                    self.service.coordinator._bounded_reallocation(pid)
                    self.assertEqual(rerun.call_count,1)
                targets['YOUTUBE']+=10; targets['X']-=10
                self.assertEqual(sum(j['assigned_depth'] for j in self.repo.jobs(pid)),depth)
                with self.repo.database.transaction() as c:
                    for i in range(10):
                        # The saved row carries the shape the pipeline writes (evidence_id, platform, verbatim_text, source fields).
                        c.execute('INSERT INTO screened_experiences VALUES (?,?,?,?,?,?,?,?,?)',(pid,f'SYNTHETIC-TOPUP-{i}',jobs['YOUTUBE'],'YOUTUBE',json.dumps({'evidence_id':f'SYNTHETIC-TOPUP-{i}','platform':'YOUTUBE','verbatim_text':f'Additional synthetic record {i}','source_timestamp':'2026-09-12T00:00:00Z','source_url':'https://www.youtube.com/watch?v=synthetic','classification':'LOW'}),'{}',0,'fixture-'+pid,'2026-09-12T00:00:00Z'))
                for platform,job in jobs.items():
                    self.repo.update_job_progress(job,stage_seq=3,checkpoint={'synthetic':True},elapsed_seconds=1)
                    self.repo.complete_job(job,status='COMPLETED')
                    self.assertEqual(self.repo.job(job)['actual_depth'],targets[platform])
                self.assertEqual(self.repo.project(pid)['requested_depth'],depth)
                self.assertEqual(self.repo.project(pid)['conversations_analyzed'],depth)
                self.assertEqual(self.repo.depth_count(pid),depth)
                with self.assertRaises(sqlite3.IntegrityError):
                    with self.repo.database.transaction() as c:c.execute('INSERT INTO screened_experiences SELECT project_id, evidence_id||\'-extra\',source_job_id,platform,row_json,dimensions_json,qualified,attempt_id,created_at FROM screened_experiences WHERE project_id=? LIMIT 1',(pid,))
                detail=self.service.project_detail(pid,self.user)
                self.assertEqual(_progress_payload(detail)['analyzed'],depth)
                self.assertIn('Conversations screened',_progress_view(detail,'csrf'))
                self.assertEqual(_evidence_export_rows(detail,'all'),[])
                self.assertEqual(_evidence_export_rows(detail,'used'),[])
                self.assertIn('Qualified experiences · 0',_evidence_library(detail,{}))   # label since 2026-09-15
                self.assertIn('All screened conversations · ',_evidence_library(detail,{}))
                # Restarted accounting reads only committed judgments.
                self.repo.update_job_progress(jobs['X'],stage_seq=3,checkpoint={},elapsed_seconds=2)
                self.assertEqual(self.repo.depth_count(pid),depth)
                before=len(self.fake.calls)
                for dimension in ('microusd','input_tokens','output_tokens','posts','users','quota'):
                    exposure=self.rt.exposure(**{dimension:self.rt.config['limits'][dimension]+1})
                    with self.rt.ledger(pid).owner():
                        with self.assertRaises(SafetyError):
                            self.rt.ledger(pid).execute('x:synthetic-cap-'+dimension,'X',{},exposure,
                                lambda: self.fail('provider dispatched'),lambda _: {},lambda _:None)
                self.repo.cancel_project(pid)
                self.service.coordinator._run_sources_and_join(pid)
                self.assertEqual(self.repo.project(pid)['status'],'CANCELLED')
                # Isolated fixture reset for the independent full-count failure case.
                with self.repo.database.transaction() as c:c.execute("UPDATE research_projects SET status='RUNNING' WHERE id=?",(pid,))
                self.repo.complete_job(jobs['X'],status='FAILED',error='synthetic operational failure')
                self.service.coordinator._run_sources_and_join(pid)
                self.assertEqual(self.repo.project(pid)['status'],'FAILED')
                with self.repo.database.transaction() as c:c.execute("UPDATE research_projects SET status='RUNNING' WHERE id=?",(pid,))
                self.repo.complete_job(jobs['X'],status='COMPLETED')
                self.service.coordinator._run_sources_and_join(pid)
                self.assertEqual(self.repo.project(pid)['status'],'FAILED')
                # Capacity refusal remains ahead of any provider work at every depth.
                with self.assertRaisesRegex(SafetyError,'before collection'):preflight(self.rt.config,depth)
                self.assertEqual(len(self.fake.calls),before)

class RecencyTests(unittest.TestCase):
    def test_boundaries_and_explicit_invalid_cases(self):
        ref='2026-09-12T00:00:00Z'
        for value,want in [('2026-03-01T00:00:00Z','RECENT'),('2025-09-12T00:00:00Z','RECENT'),('2024-09-12T00:00:00Z','BACKFILL'),('2024-09-11T23:59:59Z','OUTSIDE_TWO_YEARS'),('2021-02-13T11:34:02Z','OUTSIDE_TWO_YEARS'),('2023-03-03T15:51:42Z','OUTSIDE_TWO_YEARS'),('2027-01-01T00:00:00Z','FUTURE')]:self.assertEqual(decision(value,ref),want)
        for value in ('','invalid','2026-01-01'):
            self.assertNotIn(decision(value,ref),('RECENT','BACKFILL'))
        self.assertEqual(decision('2026-01-01T00:00:00Z',ref,['2025-01-01T00:00:00Z']),'CONTRADICTORY')
