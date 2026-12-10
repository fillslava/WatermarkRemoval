import http.client
import json
from pathlib import Path
import sys
import threading
import unittest
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
from test_cleaner import fixture, unpack, PNG


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = app.Server(('127.0.0.1', 0), app.Handler)
        cls.port = cls.server.server_port
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        status, result, meta = response.status, response.read(), dict(response.getheaders())
        conn.close()
        return status, result, meta

    def upload(self, name='report.docx'):
        status, data, _ = self.request('POST', '/api/inspect?name=' + quote(name), fixture(), {'X-Watermark-Token': app.TOKEN})
        self.assertEqual(status, 200, data)
        return json.loads(data)

    def test_home_assets_and_session(self):
        for path in ['/', '/app.js', '/style.css', '/icon.svg', '/api/session']:
            status, body, meta = self.request('GET', path)
            self.assertEqual(status, 200)
            self.assertTrue(body)
            self.assertEqual(meta['Cache-Control'], 'no-store')
            self.assertIn("frame-ancestors 'none'", meta['Content-Security-Policy'])

    def test_end_to_end_clean_and_preview(self):
        job = self.upload('Пример report.docx')
        selected = [c['id'] for c in job['candidates'] if c['selected']]
        status, data, meta = self.request('POST', '/api/clean', json.dumps({'id': job['id'], 'selected': selected}), {'X-Watermark-Token': app.TOKEN})
        self.assertEqual(status, 200, data[:100])
        self.assertIn('cleaned.docx', meta['Content-Disposition'])
        self.assertNotIn(b'PowerPlusWaterMarkObject', unpack(data)['word/header1.xml'])
        logo = next(c for c in job['candidates'] if c['has_image'])
        status, image, _ = self.request('GET', f"/api/image/{job['id']}/{logo['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(image, PNG)

    def test_token_origin_host_checks(self):
        body = fixture()
        for headers in [{}, {'X-Watermark-Token': 'invalid'}, {'X-Watermark-Token': app.TOKEN, 'Origin': 'https://external.example'}, {'X-Watermark-Token': app.TOKEN, 'Host': f'evil.example:{self.port}'}]:
            status, _, _ = self.request('POST', '/api/inspect?name=x.docx', body, headers)
            self.assertEqual(status, 403)

    def test_no_filesystem_route(self):
        for path in ['/../cleaner.py', '/app.py', '/static/../../app.py']:
            self.assertEqual(self.request('GET', path)[0], 404)

    def test_forget_expires_document(self):
        job = self.upload()
        payload = json.dumps({'id': job['id'], 'selected': []})
        headers = {'X-Watermark-Token': app.TOKEN}
        self.assertEqual(self.request('POST', '/api/forget', payload, headers)[0], 200)
        self.assertEqual(self.request('POST', '/api/clean', payload, headers)[0], 400)

    def test_session_age_limit(self):
        job = self.upload()
        with app.JOB_LOCK:
            app.JOBS[job['id']]['touched'] -= app.TTL + 1
        self.assertEqual(self.request('POST', '/api/clean', json.dumps({'id': job['id'], 'selected': []}), {'X-Watermark-Token': app.TOKEN})[0], 400)

    def test_unsupported_file_and_bad_payload(self):
        headers = {'X-Watermark-Token': app.TOKEN}
        for path, data in [('/api/inspect?name=x.pdf', b'pdf'), ('/api/inspect?name=x.docx', b'not a zip'), ('/api/clean', b'[]'), ('/api/clean', b'not-json')]:
            with self.subTest(path=path, data=data):
                self.assertEqual(self.request('POST', path, data, headers)[0], 400)


if __name__ == '__main__':
    unittest.main()
