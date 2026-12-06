"""外部来源故障必须区分，且不自动重试。使用虚构令牌与模拟响应。"""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from anli.external_sources import ExternalSources

class ExternalFailuresTest(unittest.TestCase):
    def run_source(self,error=None,payload=None,token=True):
        calls=[]
        class Response:
            headers={'Content-Type':'application/json'}
            def __enter__(self): return self
            def __exit__(self,*a): pass
            def read(self,size): return json.dumps(payload).encode()
        def opener(req,timeout):
            calls.append(req)
            if error: raise error
            return Response()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{'ANLI_TEST_EXTERNAL':'fictional-token' if token else ''}):
            root=Path(directory)
            (root/'external_sources.json').write_text(json.dumps([{'name':'虚构来源','kind':'api','enabled':True,'endpoint':'https://example.invalid/search','token_env':'ANLI_TEST_EXTERNAL'}]))
            rows=ExternalSources(root,opener=opener).search('虚构退款争点')
        self.assertNotIn('fictional-token',json.dumps(rows))
        return rows[0],len(calls)

    def test_quota_authorization_and_http_are_distinct_and_not_retried(self):
        for code,expected in ((429,'quota_or_rate_limit'),(401,'authorization_failed'),(403,'authorization_failed'),(503,'provider_http_error')):
            with self.subTest(code=code):
                row,calls=self.run_source(HTTPError('https://example.invalid',code,'error',{},io.BytesIO(b'secret response')))
                self.assertEqual(row['reason'],expected); self.assertEqual(calls,1)

    def test_timeout_and_network_failure_are_distinct(self):
        for error,expected in ((TimeoutError(),'timeout'),(URLError('private address'),'network_error')):
            row,calls=self.run_source(error)
            self.assertEqual(row['reason'],expected); self.assertEqual(calls,1)

    def test_missing_credentials_do_not_issue_a_request(self):
        row,calls=self.run_source(token=False)
        self.assertEqual(row['reason'],'credentials_missing'); self.assertEqual(calls,0)

    def test_empty_result_is_not_failed_or_fabricated(self):
        row,calls=self.run_source(payload={'results':[]})
        self.assertEqual(row['status'],'no_results'); self.assertFalse(row['verified']); self.assertEqual(calls,1)

    def test_invalid_response_is_not_mistaken_for_no_results(self):
        row,calls=self.run_source(payload={'not_results':'secret payload'})
        self.assertEqual(row['reason'],'invalid_configuration_or_response'); self.assertEqual(calls,1)
