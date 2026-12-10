"""Adversarial file and receipt fixtures; not a successful Maven resolution."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from bundle_inventory import artifact_inventory, inventory_digest, verify_transfers
from compose_models import materialize, project_sources
from shared_contracts import required_paths, selected_contracts
from validate_bundle import verify_manifest, validate_reuse, validate_transport
from verify_cache_reuse import record_restored_reuse, record_two_generations

ARTIFACT = 'org/example/probe/1.0/probe-1.0.jar'
PREFIX = 'maven-repository/'
DATA = b'synthetic inventory test bytes'
DIGEST = hashlib.sha256(DATA).hexdigest()
COMMIT = 'a' * 40


def entry(name, data=DATA, kind=tarfile.REGTYPE, linkname=''):
    item = tarfile.TarInfo(name)
    item.type = kind
    item.linkname = linkname
    item.size = len(data) if kind == tarfile.REGTYPE else 0
    return item, data


def archive_with(path, entries):
    with tarfile.open(path, 'w:gz') as bundle:
        for item, data in entries:
            bundle.addfile(item, io.BytesIO(data) if item.isreg() else None)


def transport_receipt(artifacts, warm=False):
    count = len(artifacts)
    return {'served_artifacts': dict(artifacts), 'completed_artifact_responses': count,
            'artifact_hits': count if warm else 0, 'artifact_misses': 0 if warm else count,
            'unique_artifacts_downloaded': 0 if warm else count,
            'upstream_artifact_bytes': 0 if warm else count * len(DATA), 'corrupt_entries': 0,
            'repeated_completed_artifact_downloads': 0,
            'max_completed_downloads_per_artifact': 0 if warm else 1}


class ArchiveValidationTest(unittest.TestCase):
    def test_valid_archive_and_checksum_sidecars(self):
        for suffix in ('sha1', 'sha256', 'sha512', 'md5'):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as temp:
                p = Path(temp) / 'bundle.tar.gz'
                sidecar = (hashlib.new(suffix, DATA).hexdigest() + '\n').encode()
                archive_with(p, [entry(PREFIX, b'', tarfile.DIRTYPE), entry(PREFIX + ARTIFACT),
                                 entry(PREFIX + ARTIFACT + '.' + suffix, sidecar)])
                self.assertEqual(artifact_inventory(p), {ARTIFACT: DIGEST,
                    ARTIFACT + '.' + suffix: hashlib.sha256(sidecar).hexdigest()})
                verify_transfers(artifact_inventory(p), transport_receipt({ARTIFACT: DIGEST}))

    def test_rejects_adversarial_archive_members(self):
        base = entry(PREFIX + ARTIFACT)
        cases = {
            'empty': [entry(PREFIX + ARTIFACT, b'')],
            'snapshot': [entry(PREFIX + ARTIFACT.replace('1.0', '1.0-SNAPSHOT'))],
            'absolute': [base, entry('/' + PREFIX + ARTIFACT)],
            'parent': [base, entry(PREFIX + 'org/../' + ARTIFACT)],
            'dot': [base, entry(PREFIX + './' + ARTIFACT)],
            'double slash': [base, entry(PREFIX + '/' + ARTIFACT)],
            'backslash': [base, entry(PREFIX + ARTIFACT.replace('/', '\\'))],
            'encoded traversal': [base, entry(PREFIX + '%2e%2e/' + ARTIFACT)],
            'outside': [base, entry('other/' + ARTIFACT)],
            'invalid coordinate': [base, entry(PREFIX + ARTIFACT.replace('probe-1.0.jar', 'probe-1.0evil.jar'))],
            'private': [base, entry(PREFIX + 'ai/sixme/probe/1/probe-1.jar')],
            'synthetic': [base, entry(PREFIX + 'dev/offline/cache/probe/1/probe-1.jar')],
            'duplicate': [base, base],
            'duplicate directory': [base, entry(PREFIX + 'org', b'', tarfile.DIRTYPE),
                                    entry(PREFIX + 'org', b'', tarfile.DIRTYPE)],
            'symlink': [base, entry(PREFIX + ARTIFACT + '.sha1', b'', tarfile.SYMTYPE, '/etc/passwd')],
            'hardlink': [base, entry(PREFIX + ARTIFACT + '.sha1', b'', tarfile.LNKTYPE, PREFIX + ARTIFACT)],
            'special': [base, entry(PREFIX + ARTIFACT + '.sha1', b'', tarfile.FIFOTYPE)],
            'file as directory': [base, entry(PREFIX + ARTIFACT + '/a', b'', tarfile.DIRTYPE)],
            'failed resolution': [base, entry(PREFIX + ARTIFACT + '.lastUpdated')],
            'bad checksum': [base, entry(PREFIX + ARTIFACT + '.sha1', b'0' * 40)],
            'bad checksum syntax': [base, entry(PREFIX + ARTIFACT + '.sha256', b'not-a-digest')],
            'orphan checksum': [base, entry(PREFIX + ARTIFACT.replace('.jar', '.pom.sha1'), b'0' * 40)],
            'fake metadata': [base, entry(PREFIX + 'org/example/maven-metadata.xml.exe')],
        }
        for label, entries in cases.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as temp:
                p = Path(temp) / 'bundle.tar.gz'
                archive_with(p, entries)
                with self.assertRaises((ValueError, PermissionError)):
                    artifact_inventory(p)

    def test_mutable_metadata_is_checked_but_not_in_immutable_inventory(self):
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp) / 'bundle.tar.gz'
            meta = 'org/example/probe/maven-metadata-central.xml'
            archive_with(p, [entry(PREFIX + ARTIFACT), entry(PREFIX + meta),
                             entry(PREFIX + meta + '.sha1', hashlib.sha1(DATA).hexdigest().encode())])
            self.assertEqual(artifact_inventory(p), {ARTIFACT: DIGEST})
            archive_with(p, [entry(PREFIX + ARTIFACT), entry(PREFIX + meta),
                             entry(PREFIX + meta + '.sha1', b'0' * 40)])
            with self.assertRaises(ValueError):
                artifact_inventory(p)

    def test_transfer_receipt_exact_equality(self):
        artifacts = {ARTIFACT: DIGEST}
        valid = transport_receipt(artifacts)
        validate_transport(artifacts, valid)
        for key, value in [('served_artifacts', {}), ('served_artifacts', {ARTIFACT: '0' * 64}),
                           ('served_artifacts', {**artifacts, ARTIFACT + '.pom': DIGEST}),
                           ('completed_artifact_responses', 0), ('conflicting_artifact_responses', 1),
                           ('unique_artifacts_downloaded', 0), ('repeated_completed_artifact_downloads', 1)]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                validate_transport(artifacts, {**valid, key: value})
        for key in ('artifact_hits', 'artifact_misses', 'upstream_artifact_bytes'):
            missing = dict(valid)
            del missing[key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_transport(artifacts, missing)
        warm = transport_receipt(artifacts, warm=True)
        validate_transport(artifacts, warm)
        validate_reuse(valid, warm)
        for key in ('artifact_misses', 'upstream_artifact_bytes', 'corrupt_entries',
                    'repeated_completed_artifact_downloads', 'unique_artifacts_downloaded'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_reuse(valid, {**warm, key: 1})


class ManifestValidationTest(unittest.TestCase):
    project = 'common'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        contracts = selected_contracts(ROOT, self.project)
        artifacts = {path: DIGEST for path in required_paths(contracts)}
        self.archive = self.folder / project_sources(ROOT, self.project)['archive']
        archive_with(self.archive, [entry(PREFIX + path) for path in sorted(artifacts)])
        self.digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.checksum = self.archive.with_name(self.archive.name + '.sha256')
        self.checksum.write_text(f'{self.digest}  {self.archive.name}\n')
        self.manifest = self.folder / 'manifest.txt'
        materialize(ROOT, self.project, self.folder / 'model')
        self.fields = {'source_commit': COMMIT, 'bundle_project': self.project,
                       'bundle_archive_sha256': self.digest, 'generation_elapsed_seconds': '5',
                       'offline_extracted_bundle_verification': 'PASS',
                       'resolution_inventory_sha256': inventory_digest(artifacts),
                       'resolution_artifact_files': str(len(artifacts)),
                       'canonical_contract': json.dumps({'bases': {name: {'source': oracle['source'],
                           'oracle_sha256': hashlib.sha256((ROOT / 'contracts' / name / 'requirements.json').read_bytes()).hexdigest()}
                           for name, (_, oracle) in contracts.items()}, 'required_artifact_files': len(artifacts),
                           'canonical_projection_verified': True, 'extracted_repository_offline_verified': True,
                           'source_scope': 'pinned_export_not_live_private_checkout'}),
                       'model_provenance': (self.folder / 'model/model-provenance.json').read_text(),
                       'resolution_transport': json.dumps(transport_receipt(artifacts, warm=True))}
        self.fields['model_provenance'] = json.dumps(json.loads(self.fields['model_provenance']))
        self.artifacts = artifacts

    def write_manifest(self, fields, artifacts=None):
        artifacts = self.artifacts if artifacts is None else artifacts
        self.manifest.write_text(''.join(f'{key}={value}\n' for key, value in fields.items()) +
                                 ''.join(f'artifact_sha256={digest} {path}\n' for path, digest in artifacts.items()))

    def verify(self, reuse=False):
        return verify_manifest(ROOT, self.project, self.archive, COMMIT, reuse)

    def test_valid_and_invalid_manifest_bindings(self):
        self.write_manifest(self.fields)
        self.verify()
        for key, value in [('source_commit', '0' * 40), ('bundle_project', 'security' if self.project == 'common' else 'common'),
                           ('bundle_archive_sha256', '0' * 64), ('resolution_artifact_files', '0'),
                           ('resolution_inventory_sha256', '0' * 64), ('generation_elapsed_seconds', '-1'),
                           ('model_provenance', '{}'), ('canonical_contract', '{}'),
                           ('resolution_transport', '{}')]:
            with self.subTest(key=key):
                self.write_manifest({**self.fields, key: value})
                with self.assertRaises((ValueError, KeyError)):
                    self.verify()
        self.write_manifest(self.fields, {})
        with self.assertRaises(ValueError):
            self.verify()
        self.write_manifest(self.fields)
        with self.manifest.open('a') as stream:
            stream.write(f'source_commit={COMMIT}\n')
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            self.verify()
        self.write_manifest(self.fields)
        name, digest = next(iter(self.artifacts.items()))
        with self.manifest.open('a') as stream:
            stream.write(f'artifact_sha256={digest} {name}\n')
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            self.verify()

    def test_resolution_recipe_modes(self):
        full = {**self.fields, 'resolution_generation_mode': 'full-resolution'}
        restored = {**self.fields, 'resolution_generation_mode': 'restored-closure'}
        self.write_manifest(full)
        self.verify()
        self.write_manifest({**full, 'resolution_recipe_written': 'true'})
        self.verify()
        self.write_manifest(restored)
        self.verify()
        self.write_manifest({**restored, 'resolution_recipe_written': 'true'})
        with self.assertRaisesRegex(ValueError, 'invalid resolution plan creation receipt'):
            self.verify()

    def test_consumer_offline_receipt_is_mandatory(self):
        for status in (None, 'FAIL', 'NOT_RUN'):
            with self.subTest(status=status):
                fields = dict(self.fields)
                if status is None:
                    fields.pop('offline_extracted_bundle_verification')
                else:
                    fields['offline_extracted_bundle_verification'] = status
                self.write_manifest(fields)
                with self.assertRaisesRegex(ValueError, 'consumer offline verification'):
                    self.verify()

    def test_archive_checksum_and_required_reuse(self):
        self.write_manifest(self.fields)
        with self.assertRaises(ValueError):
            self.verify(reuse=True)
        self.checksum.write_text(f'{self.digest}  other.tar.gz\n')
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            self.verify()
        self.checksum.write_text(f'{self.digest}  {self.archive.name}\n')
        valid = {**self.fields, 'cache_reuse_verification': 'PASS',
                 'cache_reuse_mode': 'two-generations', 'first_generation_elapsed_seconds': '10',
                 'first_generation_transport': json.dumps(transport_receipt(self.artifacts))}
        self.write_manifest(valid)
        self.verify(reuse=True)
        self.write_manifest({k: v for k, v in valid.items() if k != 'first_generation_transport'})
        with self.assertRaises((KeyError, ValueError)):
            self.verify(reuse=True)
        bad = json.loads(valid['first_generation_transport'])
        bad['served_artifacts'] = {}
        self.write_manifest({**valid, 'first_generation_transport': json.dumps(bad)})
        with self.assertRaises(ValueError):
            self.verify(reuse=True)


    def test_restored_cache_proof_and_gate(self):
        key = 'public-central-v1-Linux-X64-123-1'
        fields = {**self.fields, 'cache_restore_uncompressed_bytes': '100'}
        self.write_manifest(fields)
        self.assertTrue(record_restored_reuse(self.manifest, key))
        result = self.verify(reuse=True)
        self.assertEqual(result['cache_reuse_mode'], 'restored-cache')
        self.assertEqual(result['cache_restored_key'], key)
        self.assertNotIn('first_generation_transport', result)
        with self.assertRaises(ValueError):
            record_restored_reuse(self.manifest, key)

        valid = {**fields, 'cache_reuse_mode': 'restored-cache',
                 'cache_restored_key': key, 'cache_reuse_verification': 'PASS'}
        for field, value in [('cache_restored_key', ''), ('cache_restored_key', 'other-cache'),
                             ('cache_restore_uncompressed_bytes', '0'),
                             ('cache_reuse_mode', 'unknown'),
                             ('first_generation_elapsed_seconds', '10'),
                             ('cache_reuse_verification', 'FAIL')]:
            with self.subTest(field=field, value=value):
                self.write_manifest({**valid, field: value})
                with self.assertRaises(ValueError):
                    self.verify(reuse=True)

    def test_partial_or_unrestored_cache_requires_second_generation(self):
        key = 'public-central-v1-Linux-X64-123-1'
        fields = {**self.fields, 'cache_restore_uncompressed_bytes': '100'}
        cold = {**fields, 'resolution_transport': json.dumps(transport_receipt(self.artifacts))}
        self.write_manifest(fields)
        self.assertFalse(record_restored_reuse(self.manifest, ''))
        self.assertNotIn('cache_reuse_verification', self.manifest.read_text())
        self.write_manifest(cold)
        self.assertFalse(record_restored_reuse(self.manifest, key))
        self.assertNotIn('cache_reuse_verification', self.manifest.read_text())
        for counter in ('artifact_misses', 'upstream_artifact_bytes', 'corrupt_entries',
                        'unique_artifacts_downloaded', 'repeated_completed_artifact_downloads'):
            with self.subTest(counter=counter):
                metrics = transport_receipt(self.artifacts, warm=True)
                metrics[counter] = 1
                self.write_manifest({**fields, 'resolution_transport': json.dumps(metrics),
                                     'cache_reuse_mode': 'restored-cache', 'cache_restored_key': key,
                                     'cache_reuse_verification': 'PASS'})
                with self.assertRaises(ValueError):
                    self.verify(reuse=True)

        self.write_manifest(cold)
        first = self.folder / 'first-manifest.txt'
        first.write_bytes(self.manifest.read_bytes())
        self.write_manifest(fields)
        record_two_generations(first, self.manifest)
        result = self.verify(reuse=True)
        self.assertEqual(result['cache_reuse_mode'], 'two-generations')


class SecurityManifestValidationTest(ManifestValidationTest):
    project = 'security'


class CICommonManifestValidationTest(ManifestValidationTest):
    project = 'ci-common'


if __name__ == '__main__':
    unittest.main()
