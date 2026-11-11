"""Offline contract and many-to-many regressions; no model accuracy claim."""
import copy
import csv
import json
from io import BytesIO, StringIO
from pathlib import Path
import unittest
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import replace
from unittest.mock import patch
from audience_intelligence.qualification import VERSION_V2, VERSION_V3, MARKET_POLICY_V3, qualifies, schema_for, instructions_for
from audience_intelligence.app.market_metadata import clear_target, enabled as metadata_enabled
from audience_intelligence.app.live_safety import validate_live_config, PHASE2C_AUTHORIZATION
from audience_intelligence.app.workspace_views import _approved_evidence, _evidence_library, _evidence_export_rows, _evidence_csv, _evidence_xlsx
from tests.test_market_refinement import dims, signal
from tests.test_presentation_and_export_repair import PresentationRepairTests
ROOT=Path(__file__).resolve().parents[1]

class ProspectiveExperienceTests(unittest.TestCase):
    def check(self,text,basis='SPEAKER_EXPERIENCE',relationship='',**changes):
        d=dims(text,experience_basis=basis,relationship_quote=relationship,**changes)
        return qualifies(d,'PRIMARY',text,version=VERSION_V3,metadata=[signal()],record_id='r1',author_id='a1')
    def test_calibration_biography_is_not_personal_even_if_other_dimensions_pass(self):
        text=('He was an obese 11 year old, 80kg, teased and nicknamed "Sarpanch" by his village. '
              'His own family sent him to a stadium specifically to lose weight. '
              'His first lessons came from a local coach, Jaiveer, at a stadium in Panipat.')
        self.assertFalse(self.check(text,'THIRD_PARTY_ACCOUNT'))
        self.assertFalse(self.check('I read that '+text,'THIRD_PARTY_ACCOUNT'))
        self.assertFalse(self.check(text,'UNCERTAIN'))
    def test_established_observation_not_pronoun_rule(self):
        text='My mother struggled with her diet; I cooked separate meals for her.'
        self.assertTrue(self.check(text,'PERSONAL_OBSERVATION','I cooked separate meals for her'))
        self.assertFalse(self.check(text,'PERSONAL_OBSERVATION',''))
        self.assertFalse(self.check(text,'PERSONAL_OBSERVATION','I coached this athlete'))
        self.assertTrue(self.check('During meals together, a close friend repeatedly struggled to keep to the diet.',
                                   'PERSONAL_OBSERVATION','During meals together, a close friend'))
        self.assertFalse(self.check('My mother reads news about an athlete losing weight.','THIRD_PARTY_ACCOUNT'))
    def test_independent_dimensions_and_short_concrete_account(self):
        self.assertTrue(self.check('I stopped my diet because separate meals cost too much.'))
        for k,v in [('topic_match','EXCLUDED'),('lived_experience','NONE'),('promotion','SOLICITATION'),
                    ('promotion','SUSPECTED'),('experience_market','OUTSIDE'),('experience_market','UNCERTAIN')]:
            self.assertFalse(self.check('I tried this.',**{k:v}))
        self.assertFalse(self.check('I read the news.','SPEAKER_EXPERIENCE',topic_match='EXCLUDED'))
    def test_version_is_explicit_and_historical_v2_stays_compatible(self):
        self.assertNotIn('experience_basis',schema_for(VERSION_V2)['properties'])
        self.assertIn('experience_basis',schema_for(VERSION_V3)['required'])
        self.assertIn('relationship_quote',schema_for(VERSION_V3)['required'])
        self.assertIn('THIRD_PARTY_ACCOUNT',instructions_for(VERSION_V3))
        self.assertNotIn('THIRD_PARTY_ACCOUNT',instructions_for(VERSION_V2))
        text='My diet is hard.'
        self.assertTrue(qualifies(dims(text),'PRIMARY',text,version=VERSION_V2,metadata=[signal()],record_id='r1',author_id='a1'))
        with self.assertRaises(ValueError):
            qualifies(dims(text),'PRIMARY',text,version=VERSION_V3,metadata=[signal()],record_id='r1',author_id='a1')
    def test_normalization_is_small_versioned_and_conflicts_stay_unresolved(self):
        field='includes.users[].location'
        for text in ['Maharashtra, India','Pandharpur/Pune, India','India, Gurgaon']:
            self.assertFalse(clear_target(text,field,'India'))
            self.assertTrue(clear_target(text,field,'India',version='public-location-v2'))
        for text in [None,'','Maharashtra','New Delhi','BLR','India / UK','Maharashtra, India / UK',
                     'Not India','Outside India','I love India','Indian','Indiana','Mars, India',
                     'Visiting Maharashtra, India','India, Gurgaon, Canada','India?','127.0.0.1']:
            self.assertFalse(clear_target(text,field,'India',version='public-location-v2'),text)
        self.assertTrue(clear_target('  MAHARASHTRA, INDIA  ',field,'India',version='public-location-v2'))
        self.assertFalse(clear_target('Maharashtra, India','post.place','India',version='public-location-v2'))
    def test_new_candidate_closed_and_existing_contract_preserved(self):
        candidate=json.loads((ROOT/'config/qualified_experience_calibration_v3.json').read_text())
        old=json.loads((ROOT/'config/qualified_experience_calibration.json').read_text())
        self.assertEqual(old['qualification']['version'],VERSION_V2)
        self.assertEqual(candidate['qualification']['market_policy'],MARKET_POLICY_V3)
        self.assertTrue(metadata_enabled(candidate));self.assertTrue(metadata_enabled(old))
        for c in (old,candidate):
            self.assertEqual((c['authorization'],c['live_execution_enabled'],c['active_run']),('DISABLED',False,None))
        armed=copy.deepcopy(candidate);armed.update(authorization=PHASE2C_AUTHORIZATION,live_execution_enabled=True,active_run='smoke')
        validate_live_config(armed) # validate data only; no service or transport instantiated
        self.assertEqual(candidate['limits'],old['limits'])

class CompleteFindingLinksTests(unittest.TestCase):
    def project(self):
        p=PresentationRepairTests().project()
        p['findings'][0]['evidence'].append(p['evidence'][1])
        p['findings'][0]['evidence'].append(p['evidence'][1]) # duplicate cannot duplicate badge
        p['evidence'].append(dict(p['evidence'][0],evidence_id='AI-UNCITED',source_url='https://youtube.com/watch?v=uncited'))
        return p
    def test_every_association_and_exact_used_union(self):
        p=self.project();rows=_approved_evidence(p);shared=rows[1]
        self.assertEqual(shared['findings'],['Finding 01','Finding 05'])
        self.assertEqual(shared['finding'],'Finding 01; Finding 05')
        self.assertEqual(rows[2]['findings'],[])
        union={e['evidence_id'] for f in p['findings'] for e in f['evidence']}
        self.assertEqual({r['evidence_id'] for r in _evidence_export_rows(p,'used')},union)
        self.assertEqual(len(_evidence_export_rows(p,'used')),len(union))
        self.assertEqual(_evidence_export_rows(p,'all')[2]['linked_finding'],'')
    def test_filter_uses_membership_and_displays_each_badge(self):
        p=self.project();h=_evidence_library(p,{'finding':['Finding 01'],'scope':['all']})
        self.assertIn(p['evidence'][1]['verbatim_text'],h)
        self.assertNotIn('AI-UNCITED',h)
        self.assertIn('<span class="ev-tag link">Finding 01</span>',h)
        self.assertIn('<span class="ev-tag link">Finding 05</span>',h)
        reverse=_evidence_library(p,{'finding':['Finding 05'],'scope':['used']})
        self.assertIn(p['evidence'][1]['verbatim_text'],reverse)
        self.assertNotIn(p['evidence'][0]['evidence_id'],reverse)
    def test_csv_and_native_xlsx_keep_all_links_ids_and_urls(self):
        p=self.project();csvrows=list(csv.DictReader(StringIO(_evidence_csv(p,'all'))))
        self.assertEqual(csvrows[1]['linked_finding'],'Finding 01; Finding 05')
        with zipfile.ZipFile(BytesIO(_evidence_xlsx(p,'all'))) as z:
            root=ET.fromstring(z.read('xl/worksheets/sheet1.xml'));ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
            values={cell.attrib['r']:''.join(cell.itertext()) for cell in root.findall('.//s:c',ns)}
            self.assertEqual(values['E3'],'Finding 01; Finding 05');self.assertEqual(values['E4'],'')
            self.assertEqual(values['A3'],p['evidence'][1]['evidence_id'])
            self.assertEqual(values['G3'],p['evidence'][1]['source_url'])
        self.assertEqual(_approved_evidence(dict(p,findings=list(reversed(p['findings'])))),_approved_evidence(p))

class V3ClassifierWiringTests(unittest.TestCase):
    def test_both_source_contracts_store_explicit_experience_basis(self):
        from tests.test_market_refinement import MetadataWiringTests
        c=json.loads((ROOT/'config/qualified_experience_calibration_v3.json').read_text())
        c.update(authorization=PHASE2C_AUTHORIZATION,live_execution_enabled=True,active_run='smoke')
        fixture=MetadataWiringTests()
        with patch('tests.test_market_refinement.config',return_value=c): fixture.setUp()
        seen=[]
        def fake_sol(payload):
            raw=fixture.fake.sol(payload)
            if payload['text']['format']['name'] in {'production_comment_analysis','x_diagnostic_evidence_classification'}:
                seen.append(payload['text']['format']['name'])
                self.assertIn('THIRD_PARTY_ACCOUNT',payload['instructions'])
                schema=payload['text']['format']['schema']['properties']['classifications']['items']['properties']['qualification']
                self.assertIn('experience_basis',schema['required'])
                body=json.loads(raw['output_text'])
                for row in body['classifications']:
                    row['qualification'].update(experience_basis='SPEAKER_EXPERIENCE',relationship_quote='')
                raw['output_text']=json.dumps(body)
            return raw
        fixture.rt.dependencies=replace(fixture.rt.dependencies,sol=fake_sol)
        try:
            fixture.test_both_classifiers_persist_attribution_and_count_qualified()
            with fixture.service.database.connect() as db:
                for row in db.execute('SELECT dimensions_json FROM screened_experiences WHERE qualified=1'):
                    self.assertEqual(json.loads(row[0])['experience_basis'],'SPEAKER_EXPERIENCE')
            self.assertEqual(set(seen),{'production_comment_analysis','x_diagnostic_evidence_classification'})
        finally: fixture.tearDown()
