import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from bundle_inventory import artifact_inventory
from shared_contracts import (aliases_from_projection, declared_plugin_ids, load_contract,
                              registry, reject_unrelated_managed_plugins, required_paths,
                              resolution_variants,
                              selected_bases, selected_contracts, verify_archive, verify_inventory, write_reactor)
from source_contract import export_models, read_source
from source_oracle import exact_artifacts, original_records


class CanonicalContractsTest(unittest.TestCase):
    def test_released_ci_common_is_authority(self):
        aliases = aliases_from_projection(ROOT)['ci-common']
        self.assertEqual(aliases['jacoco'], '0.8.15')
        self.assertEqual(aliases['checkstyle'], '14.3.0')
        source = registry(ROOT)['bases']['ci-common']
        self.assertEqual(source['commit'], '39400f22167001a1bfe475d3457909887d5daf94')
        self.assertEqual(source['status'], 'released-1.0.6')

    def test_every_consumer_inherits_all_registered_bases(self):
        doc = registry(ROOT)
        for project in ('chess', 'aquifer', 'github', 'agent-invoker', 'ci-quality'):
            self.assertEqual(set(selected_bases(doc, project)), set(doc['bases']))
        self.assertEqual(selected_bases(doc, 'ci-common'), ['ci-common'])
        self.assertEqual(selected_bases(doc, 'common'), ['ci-common', 'common'])
        self.assertEqual(selected_bases(doc, 'security'), ['ci-common', 'security'])

    def test_only_declared_and_lifecycle_plugin_ids_are_resolved(self):
        contracts = selected_contracts(ROOT, 'aquifer')
        ids = declared_plugin_ids(contracts)
        self.assertIn('jacoco-maven-plugin', ids)
        self.assertIn('build-helper-maven-plugin', ids)
        self.assertIn('maven-javadoc-plugin', ids)
        self.assertNotIn('kotlin-maven-plugin', ids)
        self.assertNotIn('hibernate-maven-plugin', ids)
        self.assertNotIn('flyway-maven-plugin', ids)
        kotlin = 'org/jetbrains/kotlin/kotlin-maven-plugin/2.4.21/kotlin-maven-plugin-2.4.21.jar'
        with self.assertRaisesRegex(ValueError, 'Unexpected unrelated managed plugin'):
            reject_unrelated_managed_plugins([kotlin], contracts)
        flyway = 'org/flywaydb/flyway-maven-plugin/13.13.0/flyway-maven-plugin-13.13.0.jar'
        reject_unrelated_managed_plugins([flyway], contracts, 'aquifer')
        with self.assertRaisesRegex(ValueError, 'Unexpected unrelated managed plugin'):
            reject_unrelated_managed_plugins([flyway], contracts, 'github')

    def test_ci_common_resolves_project_dependencies_only_once(self):
        contracts = selected_contracts(ROOT, 'ci-common')
        profiles = ['ci-coverage', 'ci-static']
        variants = resolution_variants('ci-common', contracts, profiles)
        self.assertEqual(variants, [([], True), (['ci-coverage'], False),
                                    (['ci-static'], False), (profiles, False)])
        self.assertTrue(all(resolve for _, resolve in
                            resolution_variants('common', contracts, profiles)))

    def test_profile_dependency_changes_keep_full_matrix(self):
        namespace = '{http://maven.apache.org/POM/4.0.0}'
        profiles = ['ci-coverage', 'ci-static']
        for field in ('dependencies', 'dependencyManagement', 'properties',
                      'activation', 'parent', 'resolver', 'extension'):
            with self.subTest(field=field):
                contracts = selected_contracts(ROOT, 'ci-common')
                models, _ = contracts['ci-common']
                model = next(m for m in models.values() if m.find(namespace + 'profiles') is not None)
                profile = model.find(namespace + 'profiles/' + namespace + 'profile')
                if field == 'parent':
                    ET.SubElement(model, namespace + 'parent')
                elif field in ('resolver', 'extension'):
                    plugin = profile.find(namespace + 'build/' + namespace + 'plugins/' + namespace + 'plugin')
                    if field == 'resolver':
                        plugin.find(namespace + 'artifactId').text = 'maven-dependency-plugin'
                    else:
                        ET.SubElement(plugin, namespace + 'extensions').text = 'true'
                else:
                    ET.SubElement(profile, namespace + field)
                variants = resolution_variants('ci-common', contracts, profiles)
                self.assertEqual(len(variants), 4)
                self.assertTrue(all(resolve for _, resolve in variants))

    def test_source_oracle_rejects_mutated_projection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT / 'contracts', root / 'contracts')
            for path in (root / 'contracts/ci-common/models').glob('*.xml'):
                content = path.read_text()
                if '0.8.15' in content:
                    path.write_text(content.replace('0.8.15', '0.8.16'))
                    break
            else:
                self.fail('canonical JaCoCo declaration not found')
            with self.assertRaisesRegex(ValueError, 'differ from canonical source oracle'):
                aliases_from_projection(root)

    def test_archive_gate_rejects_original_version_error(self):
        contracts = selected_contracts(ROOT, 'common')
        expected = required_paths(contracts)
        jacoco = 'org/jacoco/jacoco-maven-plugin/0.8.15/jacoco-maven-plugin-0.8.15.jar'
        self.assertIn(jacoco, expected)
        # Real tar parser and gate, synthetic byte fixture only. This is a
        # negative inventory test, not a valid Maven artifact or runtime test.
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / 'mutation.tar.gz'
            paths = (expected - {jacoco}) | {jacoco.replace('0.8.15', '0.8.16')}
            with tarfile.open(archive, 'w:gz') as tar:
                for path in sorted(paths):
                    data = b'inventory-fixture'
                    item = tarfile.TarInfo('maven-repository/' + path)
                    item.size = len(data)
                    tar.addfile(item, io.BytesIO(data))
            inventory = artifact_inventory(archive)
            with self.assertRaisesRegex(ValueError, 'jacoco-maven-plugin-0.8.15.jar'):
                verify_inventory(inventory, contracts)

    def test_common_final_archive_rejects_unrelated_managed_plugin(self):
        contracts = selected_contracts(ROOT, 'common')
        expected = required_paths(contracts)
        kotlin = 'org/jetbrains/kotlin/kotlin-maven-plugin/2.4.21/kotlin-maven-plugin-2.4.21.jar'
        # Inventory fixture exercises the final archive rejection before extraction.
        # It is not a successful Maven resolution or a substitute for the online run.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / 'polluted.tar.gz'
            with tarfile.open(archive, 'w:gz') as tar:
                for path in sorted(expected | {kotlin}):
                    data = b'inventory-fixture'
                    item = tarfile.TarInfo('maven-repository/' + path)
                    item.size = len(data)
                    tar.addfile(item, io.BytesIO(data))
            with self.assertRaisesRegex(ValueError, 'Unexpected unrelated managed plugin'):
                verify_archive(ROOT, 'common', archive, root / 'extract')
            self.assertFalse((root / 'extract').exists())

    def test_source_revision_mismatch_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT / 'contracts', root / 'contracts')
            spec = registry(root)['bases']['ci-common']
            spec['commit'] = '0' * 40
            with self.assertRaisesRegex(ValueError, 'source revision or registry mismatch'):
                load_contract(root, 'ci-common', spec)

    def test_registry_cycle_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'contracts').mkdir()
            doc = registry(ROOT)
            doc['bases']['ci-common']['requires'] = ['common']
            (root / 'contracts/registry.json').write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, 'shared base dependency cycle'):
                registry(root)

    def test_fourth_base_from_real_git_source_without_consumer_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT / 'contracts', root / 'contracts')
            source = root / 'source'
            source.mkdir()
            (source / 'pom.xml').write_text('''<project xmlns="http://maven.apache.org/POM/4.0.0">
              <modelVersion>4.0.0</modelVersion><groupId>dev.fixture</groupId>
              <artifactId>fourth</artifactId><version>1.0.0</version>
              <dependencies><dependency><groupId>org.apache.maven</groupId>
              <artifactId>maven-model</artifactId><version>3.10.2</version>
              </dependency></dependencies><build><plugins><plugin>
              <groupId>org.jetbrains.kotlin</groupId><artifactId>kotlin-maven-plugin</artifactId>
              <version>2.4.21</version></plugin></plugins></build></project>''')
            subprocess.run(['git', 'init', '-q', str(source)], check=True)
            subprocess.run(['git', '-C', str(source), 'add', 'pom.xml'], check=True)
            subprocess.run(['git', '-C', str(source), '-c', 'user.name=Fixture',
                            '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'fixture'], check=True)
            sha = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
            doc = registry(root)
            spec = {'repository': 'local/fixture', 'commit': sha, 'status': 'test-fixture', 'requires': []}
            doc['bases']['fourth'] = spec
            (root / 'contracts/registry.json').write_text(json.dumps(doc))
            inputs = read_source(source, spec)
            models = export_models('fourth', inputs)
            records, count = original_records('fourth', inputs, spec, doc)
            dest = root / 'contracts/fourth/models'
            dest.mkdir(parents=True)
            for ident, model in models.items():
                ET.ElementTree(model).write(dest / (ident + '.xml'), encoding='utf-8')
            (dest.parent / 'requirements.json').write_text(json.dumps({
                'schema': 1, 'source': spec, 'models': records, 'omitted_private_links': count,
                'exact_artifacts': exact_artifacts(records)}))
            for project in ('chess', 'aquifer', 'github', 'agent-invoker', 'ci-quality'):
                contracts = selected_contracts(root, project)
                self.assertIn('fourth', contracts)
                self.assertIn('org/apache/maven/maven-model/3.10.2/maven-model-3.10.2.jar',
                              required_paths(contracts))
            for project in ('ci-common', 'common', 'security'):
                self.assertNotIn('fourth', selected_contracts(root, project))
            contracts = selected_contracts(root, 'chess')
            self.assertIn('kotlin-maven-plugin', declared_plugin_ids(contracts))
            kotlin = 'org/jetbrains/kotlin/kotlin-maven-plugin/2.4.21/kotlin-maven-plugin-2.4.21.jar'
            reject_unrelated_managed_plugins([kotlin], contracts)
            with self.assertRaisesRegex(ValueError, 'Unexpected unrelated managed plugin'):
                reject_unrelated_managed_plugins([kotlin.replace('2.4.21', '2.4.20')], contracts)
            write_reactor(root / 'reactor', contracts)
            self.assertEqual(len(list((root / 'reactor/fourth').glob('*/pom.xml'))), 1)


if __name__ == '__main__':
    unittest.main()
