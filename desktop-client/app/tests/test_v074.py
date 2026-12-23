import unittest
import metrics

class CacheTests(unittest.TestCase):
    def test_provider_formats(self):
        cases=[
            ({'prompt_tokens':100,'completion_tokens':20,'prompt_tokens_details':{'cached_tokens':60}},(100,20,120,60)),
            ({'input_tokens':100,'output_tokens':20,'input_tokens_details':{'cached_tokens':40}},(100,20,120,40)),
            ({'prompt_cache_hit_tokens':35,'prompt_cache_miss_tokens':65,'completion_tokens':5},(100,5,105,35)),
            ({'input_tokens':10,'cache_read_input_tokens':80,'cache_creation_input_tokens':10,'output_tokens':5},(100,5,105,80)),
            ({'promptTokenCount':100,'candidatesTokenCount':20,'totalTokenCount':130,'cachedContentTokenCount':50},(100,20,130,50)),
            ({'prompt_tokens':100,'cache_creation_input_tokens':50},(100,None,None,None)),
        ]
        for u,expected in cases:
            with self.subTest(u=u):self.assertEqual(metrics.usage_fields(u),expected)
    def test_zero_unknown_and_bad(self):
        for u,status,rate in [
            ({'prompt_tokens':10,'prompt_tokens_details':{'cached_tokens':0}},'miss',0),
            ({'prompt_tokens':10},'unreported',None),
            ({'prompt_tokens':10,'cached_tokens':False},'unreported',None),
            ({'prompt_tokens':10,'cached_tokens':11},'unreported',None),
            ({'prompt_tokens':0,'cached_tokens':0},'zero_input',None),
        ]:
            m=metrics.turn_metrics(u);self.assertEqual(m['cache_status'],status);self.assertEqual(m['cache_hit_rate'],rate)
    def test_weighted_known_only(self):
        rows=[{'kind':'chat.completed','request_id':str(i),'details':{'usage':u}} for i,u in enumerate([
            {'prompt_tokens':100,'cached_tokens':50},{'prompt_tokens':300,'cached_tokens':0},{'prompt_tokens':500}])]
        m=metrics.summarise(rows,3)
        self.assertEqual((m['cached_tokens'],m['cache_input_tokens'],m['cache_covered'],m['cache_hit_rate']),(50,400,2,12.5))
