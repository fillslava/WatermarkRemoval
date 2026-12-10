import http.client
import json
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
from test_cleaner import fixture, unpack


class RevisionApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = app.Server(('127.0.0.1', 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True); cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join()

    def call(self, method, path, payload=None, raw=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        connection.request(method, path, body=raw if raw is not None else json.dumps(payload) if payload is not None else None,
                           headers={'X-Watermark-Token':app.TOKEN})
        response = connection.getresponse(); body = response.read(); status = response.status
        is_doc = response.getheader('Content-Type', '').startswith('application/vnd.')
        connection.close()
        return status, body if is_doc else json.loads(body)

    def upload(self):
        status, job = self.call('POST', '/api/inspect?name=sample.docx', raw=fixture())
        self.assertEqual(status, 200)
        return job

    def start(self, job, **changes):
        payload = {'id':job['id'], 'provider':'codex', 'model':'', 'allow_cloud':True, 'paragraphs':['p-2'], 'terms':['ChatGPT']}
        payload.update(changes)
        return self.call('POST', '/api/revise', payload)

    def finish(self, job, task):
        for _ in range(100):
            status, result = self.call('GET', f"/api/revision-status/{job['id']}/{task['revision_id']}")
            self.assertEqual(status, 200)
            if result['status'] != 'running':
                return result
            time.sleep(.01)
        self.fail('Revision did not finish')

    def test_review_and_export_only_accepted_text(self):
        job = self.upload()
        response = {'paragraphs':[{'id':'p-2', 'text':'This prose discusses ChatGPT and Claude. Keep it.'}]}
        with patch.object(app.providers, 'executable', return_value='codex'), patch.object(app.providers, 'generate', return_value=response):
            status, task = self.start(job)
            self.assertEqual(status, 202)
            result = self.finish(job, task)
        self.assertEqual(result['status'], 'done')
        text = result['results'][0]['proposed']
        payload = {'id':job['id'], 'revision_id':task['revision_id'], 'edits':{'p-2':text}, 'selected':[], 'reviewed':False}
        self.assertEqual(self.call('POST','/api/export-revision',payload)[0], 400)
        review = dict(id=job['id'], revision_id=task['revision_id'], paragraph_id='p-2', text=text)
        self.assertEqual(self.call('POST','/api/review-paragraph',review)[1]['issues'], [])
        payload['reviewed'] = True
        status, output = self.call('POST','/api/export-revision',payload)
        self.assertEqual(status, 200)
        parts = unpack(output)
        self.assertIn(text.encode(), parts['word/document.xml'])
        self.assertIn(b'Research report', parts['word/document.xml'])
        self.assertIn(b'PowerPlusWaterMarkObject', parts['word/header1.xml'])
        payload['edits'] = {'p-1':'Unreviewed paragraph'}
        self.assertEqual(self.call('POST','/api/export-revision',payload)[0], 400)
        payload['edits'] = {'p-2':text.replace('ChatGPT','Another tool')}
        self.assertEqual(self.call('POST','/api/export-revision',payload)[0], 400)

    def test_cloud_consent_enforced_before_provider_call(self):
        job = self.upload()
        with patch.object(app.providers, 'generate') as generate:
            status, _ = self.start(job, allow_cloud=False)
        self.assertEqual(status, 400); generate.assert_not_called()

    def test_malformed_model_reply_never_becomes_exportable(self):
        job = self.upload()
        with patch.object(app.providers, 'executable', return_value='codex'), patch.object(app.providers, 'generate', return_value='broken JSON'):
            status, task = self.start(job)
            result = self.finish(job, task)
        self.assertEqual(result['status'], 'error')
        self.assertEqual(result['results'], [])

    def test_cancel_stops_revision_and_duplicate_start_rejected(self):
        job = self.upload()
        def generate(provider, model, prompt, control, route):
            control.event.wait(3)
            control.check()
            return {'paragraphs':[]}
        with patch.object(app.providers, 'executable', return_value='codex'), patch.object(app.providers, 'generate', side_effect=generate):
            _, task = self.start(job)
            self.assertEqual(self.start(job)[0], 400)
            self.assertEqual(self.call('POST','/api/cancel-revision',{'id':job['id'],'revision_id':task['revision_id']})[0], 200)
            result = self.finish(job, task)
        self.assertEqual(result['status'], 'cancelled')

    def test_expired_document_cancels_inflight_provider(self):
        job = self.upload()
        stopped = threading.Event()
        def generate(provider, model, prompt, control, route):
            control.event.wait(3)
            if control.event.is_set():
                stopped.set()
            control.check()
            return {'paragraphs':[]}
        with patch.object(app.providers, 'executable', return_value='codex'), patch.object(app.providers, 'generate', side_effect=generate):
            _, task = self.start(job)
            with app.JOB_LOCK:
                app.JOBS[job['id']]['touched'] -= app.TTL + 1
            status, _ = self.call('GET', f"/api/revision-status/{job['id']}/{task['revision_id']}")
            self.assertEqual(status, 400)
            self.assertTrue(stopped.wait(1), 'An expired document left its provider running')


if __name__ == '__main__':
    unittest.main()
