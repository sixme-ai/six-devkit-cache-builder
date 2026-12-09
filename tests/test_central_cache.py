from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import central_cache
from central_cache import CentralCache, CacheHandler, ThreadingHTTPServer, artifact_path, digest_file, retry_delay


class TransportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        version = subprocess.check_output(['mvn', '-version'], text=True)
        home = next(line.split(': ', 1)[1] for line in version.splitlines()
                    if line.startswith('Maven home:'))
        cls.jar = next(Path(home).glob('lib/maven-core-*.jar'))
        cls.version = cls.jar.name.removeprefix('maven-core-').removesuffix('.jar')
        cls.relative = f'org/apache/maven/maven-core/{cls.version}/{cls.jar.name}'

    def test_paths_reject_private_coordinates_and_snapshots(self):
        for value in ('/maven2/ai/sixme/plugin/1/plugin-1.jar',
                      '/maven2/dev/offline/cache/probe/1/probe-1.jar',
                      '/maven2/org/example/test/1-SNAPSHOT/test-1-SNAPSHOT.jar'):
            with self.assertRaises(PermissionError):
                artifact_path(value)
        for value in ('/maven2/../secret', '/maven2/%2e%2e/secret', 'https://other.invalid/a',
                      '/maven2/org/example/test/1/test-1.jar?url=other'):
            with self.assertRaises(ValueError):
                artifact_path(value)

    def test_retry_after_bounds(self):
        self.assertEqual(retry_delay(None, 0), 2)
        self.assertEqual(retry_delay('5', 0), 5)
        self.assertEqual(retry_delay('invalid', 1), 4)
        self.assertGreater(retry_delay('120', 0), central_cache.MAX_RETRY_DELAY)

    def test_real_loopback_rate_limit_recovery_and_permanent_error(self):
        requests = []

        class Upstream(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                if self.path == '/maven2/missing':
                    self.send_error(404)
                elif self.path == '/maven2/long-cooldown':
                    self.send_response(429)
                    self.send_header('Retry-After', '120')
                    self.end_headers()
                elif requests.count(self.path) == 1:
                    self.send_response(429)
                    self.send_header('Retry-After', '1')
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'recovered')

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        original = central_cache.CENTRAL
        central_cache.CENTRAL = f'http://127.0.0.1:{server.server_port}/maven2/'
        try:
            with tempfile.TemporaryDirectory() as temp:
                cache = CentralCache(Path(temp))
                with cache.upstream('recover') as response:
                    self.assertEqual(response.read(), b'recovered')
                self.assertEqual(requests.count('/maven2/recover'), 2)
                self.assertEqual(cache.snapshot()['upstream_retries'], 1)
                for path, status in (('missing', 404), ('long-cooldown', 429)):
                    with self.assertRaises(urllib.error.HTTPError) as error:
                        cache.upstream(path)
                    self.assertEqual(error.exception.code, status)
                    error.exception.close()
                    self.assertEqual(requests.count('/maven2/' + path), 1)
        finally:
            central_cache.CENTRAL = original
            server.shutdown()
            server.server_close()
            worker.join()

    def seed_real_artifact(self, cache):
        # Actual bytes from the verified installed Maven distribution. This exercises
        # local integrity/serving, not trust in or a download from Maven Central.
        path = cache.entry_path(self.relative)
        path.mkdir()
        shutil.copyfile(self.jar, path / 'data')
        actual = digest_file(path / 'data')
        (path / 'metadata.json').write_text(json.dumps({
            'path': self.relative, **actual, 'upstream_sha1': actual['sha1']}))
        return path

    def test_real_loopback_hits_and_corruption_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = CentralCache(Path(temp))
            path = self.seed_real_artifact(cache)
            server = ThreadingHTTPServer(('127.0.0.1', 0), CacheHandler)
            server.cache = cache
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = f'http://127.0.0.1:{server.server_port}/maven2/{self.relative}'
                def get_artifact(_):
                    with urllib.request.urlopen(url, timeout=5) as response:
                        return hashlib.sha256(response.read()).hexdigest()
                with ThreadPoolExecutor(max_workers=6) as consumers:
                    hashes = list(consumers.map(get_artifact, range(6)))
                self.assertEqual(hashes, [digest_file(self.jar)['sha256']] * 6)
                with urllib.request.urlopen(url + '.sha1', timeout=5) as response:
                    self.assertEqual(response.read().decode(), digest_file(self.jar)['sha1'])
                self.assertEqual(cache.snapshot().get('artifact_hits'), 6)
                self.assertEqual(cache.snapshot().get('upstream_requests', 0), 0)
                self.assertEqual(cache.snapshot()['repeated_completed_artifact_downloads'], 0)
                (path / 'data').write_bytes(b'corrupted')
                self.assertIsNone(cache.verified_entry(self.relative))
                self.assertFalse(path.exists())
                self.assertEqual(cache.snapshot()['corrupt_entries'], 1)
            finally:
                server.shutdown()
                server.server_close()
                worker.join()


if __name__ == '__main__':
    unittest.main()
