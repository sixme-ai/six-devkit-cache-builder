import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from bundle_inventory import inventory_digest
from cache_recipe import capture, materialize, read_plan, runtime_identity, validate_plan
from central_cache import CacheHandler, CentralCache, digest_file
from shared_contracts import required_paths, selected_contracts


class ResolutionPlanTest(unittest.TestCase):
    project = 'common'

    def setUp(self):
        self.commit = 'a' * 40
        self.runtime = runtime_identity()
        self.paths = sorted(required_paths(selected_contracts(ROOT, self.project)))
        # Byte fixtures exercise the actual plan parser and actual cache transport.
        # They are not Maven artifacts or proof of Maven graph resolution.
        self.payloads = {p: p.encode('utf-8') for p in self.paths}
        self.inventory = {p: hashlib.sha256(data).hexdigest()
                          for p, data in self.payloads.items()}
        self.plan = {'schema': 1, 'project': self.project, 'source_commit': self.commit,
                     'runtime': self.runtime, 'inventory_sha256': inventory_digest(self.inventory),
                     'files': {p: {'sha256': digest} for p, digest in self.inventory.items()}}

    def test_source_and_project_bound(self):
        self.assertEqual(set(validate_plan(self.plan, self.project, self.commit, self.runtime)), set(self.paths))
        with self.assertRaises(ValueError):
            validate_plan(self.plan, self.project, 'b' * 40, self.runtime)
        with self.assertRaises(ValueError):
            validate_plan(self.plan, 'security' if self.project == 'common' else 'common',
                          self.commit, self.runtime)
        with self.assertRaises(ValueError):
            validate_plan(self.plan, 'github', self.commit, self.runtime)
        with self.assertRaises(ValueError):
            validate_plan(self.plan, self.project, self.commit, {**self.runtime, 'java': 'different'})

    def test_missing_canonical_dependency_rejected(self):
        self.plan['files'].pop(self.paths[0])
        self.inventory.pop(self.paths[0])
        self.plan['inventory_sha256'] = inventory_digest(self.inventory)
        with self.assertRaisesRegex(ValueError, 'canonical required artifact'):
            validate_plan(self.plan, self.project, self.commit, self.runtime)

    def test_invalid_paths_and_metadata_rejected(self):
        for path in ('../escape', 'org/example/x/maven-metadata-central.xml',
                     'ai/sixme/private/1/private-1.jar'):
            with self.subTest(path=path):
                self.plan['files'][path] = {'sha256': 'b' * 64, 'data': 'Yg=='}
                with self.assertRaises((ValueError, PermissionError)):
                    validate_plan(self.plan, self.project, self.commit, self.runtime)
                self.plan['files'].pop(path)

    def test_invalid_digest_rejected(self):
        self.plan['files'][self.paths[0]]['sha256'] = 'b' * 64
        with self.assertRaisesRegex(ValueError, 'inventory digest mismatch'):
            validate_plan(self.plan, self.project, self.commit, self.runtime)

    def test_duplicate_json_keys_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'plan.json'
            path.write_text('{"schema":1,"schema":2}', encoding='utf-8')
            with self.assertRaises(ValueError):
                read_plan(path, self.project, self.commit)

    def test_capture_and_reject_mutable_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / 'bundle.tar.gz'
            aux = str(Path(self.paths[0]).parent / '_remote.repositories')
            aux_data = b'# repository fixture\n'
            with tarfile.open(archive, 'w:gz') as bundle:
                for path, data in {**self.payloads, aux: aux_data}.items():
                    item = tarfile.TarInfo('maven-repository/' + path)
                    item.size = len(data)
                    bundle.addfile(item, io.BytesIO(data))
            manifest = root / 'manifest.txt'
            def write_manifest(metadata_requests):
                metrics = {'served_artifacts': self.inventory,
                           'completed_artifact_responses': len(self.inventory),
                           'upstream_metadata_requests': metadata_requests}
                fields = ['bundle_project=' + self.project, 'source_commit=' + self.commit,
                          'resolution_inventory_sha256=' + inventory_digest(self.inventory),
                          'resolution_transport=' + json.dumps(metrics)]
                fields += [f'artifact_sha256={digest} {path}'
                           for path, digest in self.inventory.items()]
                manifest.write_text('\n'.join(fields) + '\n', encoding='utf-8')
            path = root / 'plans' / 'plan.json'
            write_manifest(1)
            self.assertFalse(capture(path, archive, self.project, self.commit))
            self.assertFalse(path.exists())
            write_manifest(0)
            self.assertTrue(capture(path, archive, self.project, self.commit))
            files = read_plan(path, self.project, self.commit)
            self.assertEqual(set(files), set(self.paths) | {aux})
            self.assertEqual(files[aux][1], aux_data)
            self.assertTrue(all(files[p][1] is None for p in self.paths))

    def test_actual_loopback_transfers_and_corrupt_plan_digest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cache = CentralCache(root / 'cache')
            for path, data in self.payloads.items():
                entry = cache.entry_path(path)
                entry.mkdir()
                (entry / 'data').write_bytes(data)
                meta = {'path': path, **digest_file(entry / 'data'),
                        'upstream_sha1': hashlib.sha1(data).hexdigest()}
                (entry / 'metadata.json').write_text(json.dumps(meta), encoding='utf-8')
            server = ThreadingHTTPServer(('127.0.0.1', 0), CacheHandler)
            server.cache = cache
            server.daemon_threads = False
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                url = f'http://127.0.0.1:{server.server_port}/maven2'
                repo = root / 'repo'
                repo.mkdir()
                files = validate_plan(self.plan, self.project, self.commit, self.runtime)
                materialize(files, repo, url)
                self.assertEqual({p: (repo / p).read_bytes() for p in self.paths}, self.payloads)
                with self.assertRaisesRegex(ValueError, 'fresh repository'):
                    materialize(files, repo, url)
                bad_repo = root / 'bad'
                bad_repo.mkdir()
                files[self.paths[0]] = ('b' * 64, None)
                with self.assertRaisesRegex(ValueError, 'digest mismatch'):
                    materialize(files, bad_repo, url)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
            metrics = cache.snapshot()
            self.assertEqual(metrics['served_artifacts'], self.inventory)
            self.assertEqual(metrics['artifact_hits'], 2 * len(self.paths))
            self.assertEqual(metrics['upstream_artifact_bytes'], 0)


class SecurityResolutionPlanTest(ResolutionPlanTest):
    project = 'security'


class CICommonResolutionPlanTest(ResolutionPlanTest):
    project = 'ci-common'


if __name__ == '__main__':
    unittest.main()
