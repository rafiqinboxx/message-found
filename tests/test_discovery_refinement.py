"""Offline discovery contract checks; fake outputs do not establish retrieval yield."""
import copy
import socket
import unittest
from unittest.mock import patch
from audience_intelligence.app.live_integration import LiveRuntime, SHARED_PROMPT, validate_base_query
from audience_intelligence.production.provider_common import StructuredResponse
from audience_intelligence.production.provider_openai import OpenAIProductionProvider
from audience_intelligence.production.provider_contract import PLAN_INSTRUCTIONS, SEARCH_FAMILY_TAXONOMY
from audience_intelligence.production.models import ResearchRequest, TopicInterpretation
from audience_intelligence.x_diagnostic.query_plan import compile_x_query


class DiscoveryTests(unittest.TestCase):
    def test_fictional_and_illustrative_queries_keep_valid_grammar(self):
        saved = {
            "interpreted_topic": "Learning French after work",
            "concepts": [{"concept_id": "study", "base_query":
                          '("learning French" OR "practising French") ("after work" OR "during lunch")'}],
        }
        original = copy.deepcopy(saved)
        self.assertEqual(LiveRuntime._shared_contract_rejection(saved), '')
        queries = [c['base_query'] for c in saved['concepts']] + [
            '(diet OR "eating less" OR "portion control") ("lost weight" OR "weight came back" OR "stopped following")',
            '(diet OR "ghar ka khana") (cravings OR hunger OR "night shift")',
            '("learning French" OR "practising French") ("after work" OR "stopped practising" OR "finally understood")',
        ]
        for q in queries:
            self.assertEqual(validate_base_query('offline',q), q)
            for operators in ['-is:retweet','is:reply -is:retweet','is:quote -is:retweet']:
                result=compile_x_query(q,operators)
                self.assertTrue(result.endswith(operators))
        self.assertEqual(saved, original)
        with self.assertRaises(Exception): validate_base_query('bad','diet AND results')

    def test_real_youtube_planner_request_preserves_inputs_and_twelve_families(self):
        class Fake:
            def __init__(self, families): self.families=families; self.calls=[]
            def request(self, request):
                self.calls.append(request)
                return StructuredResponse([dict(item_id='plan',families=self.families)],'gpt-5.6-sol')
        with patch.object(socket.socket,'connect',side_effect=AssertionError('network forbidden')):
            for topic,company,market in [('can diet help me lose weight?','Example Wellness','India'),
                                          ('learning French after work','North Learning','Canada')]:
                families=[dict(family_id=str(i),concept=role,query=topic+' '+name,source_format_intent='peer discussion')
                              for i,(name,role) in enumerate(SEARCH_FAMILY_TAXONOMY)]
                fake=Fake(families)
                provider=OpenAIProductionProvider('offline-unused','gpt-5.6-sol',transport=fake,operating_profile={'profile_id':'offline','parameters':{'reasoning_effort':'high'}},maximum_retries=0)
                result=provider.plan_searches(ResearchRequest(topic,market,150,company_name=company),TopicInterpretation('PROCEED',topic),12)
                self.assertEqual(len(result),12);self.assertEqual(len(fake.calls),1)
                request=fake.calls[0]
                self.assertEqual(request.items[0]['keyword'],topic)
                self.assertEqual(request.items[0]['target_market'],market)
                self.assertEqual(request.items[0]['company_name'],company)
                self.assertEqual(request.instructions,PLAN_INSTRUCTIONS)
                self.assertEqual(request.maximum_retries,0)
                self.assertIn('experience-discovery-v2',request.instructions)
                self.assertIn('never prove author location',request.instructions)
                self.assertNotIn('Amura',request.instructions)
        self.assertIn('never proof of author location',SHARED_PROMPT)
