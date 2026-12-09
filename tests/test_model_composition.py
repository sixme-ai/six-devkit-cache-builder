import importlib.util
import json
import pathlib
import shutil
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_composer():
    path = ROOT / 'scripts' / 'compose_models.py'
    spec = importlib.util.spec_from_file_location('compose_models', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CompositionTest(unittest.TestCase):
    def setUp(self):
        self.composer = load_composer()

    def test_only_explicit_references_are_expanded(self):
        catalog = {'common': {'x': '1'}, 'security': {'x': '2'}}
        self.assertEqual(self.composer.expand('@{common.x}', catalog), '1')
        catalog['security']['x'] = '3'
        self.assertEqual(self.composer.expand('@{common.x}', catalog), '1')
        catalog['common']['x'] = '4'
        self.assertEqual(self.composer.expand('@{common.x}', catalog), '4')

    def test_nested_reference_and_cycle(self):
        catalog = {'common': {'x': '@{ci-common.x}'}, 'ci-common': {'x': '1'}}
        self.assertEqual(self.composer.expand('@{common.x}', catalog), '1')
        catalog['ci-common']['x'] = '@{common.x}'
        with self.assertRaisesRegex(ValueError, 'cycle'):
            self.composer.expand('@{common.x}', catalog)

    def test_missing_reference_fails(self):
        with self.assertRaisesRegex(ValueError, 'unknown'):
            self.composer.expand('@{common.missing}', {'common': {}})

    def test_unreferenced_base_is_not_rendered(self):
        with tempfile.TemporaryDirectory() as path:
            base = pathlib.Path(path)
            (base / 'common.json').write_text(json.dumps({'x': '1'}))
            (base / 'security.json').write_text(json.dumps({'x': '2'}))
            catalog = self.composer.load_catalog(base)
            self.assertEqual(self.composer.expand('@{common.x}', catalog), '1')

class RepositoryModelsTest(unittest.TestCase):
    def setUp(self):
        self.composer = load_composer()
        self.catalog = self.composer.load_catalog(ROOT / 'bases')

    def project_text(self, project, catalog):
        spec = self.composer.project_sources(ROOT, project)
        return {relative: self.composer.expand(
            (ROOT / 'models' / spec.get('imports', {}).get(relative, f'{project}/{relative}.in'))
            .read_text(), catalog) for relative in spec['files']}

    def test_shared_security_update_does_not_add_dependencies(self):
        before = {p: self.project_text(p, self.catalog)
                  for p in self.composer.load_projects(ROOT)}
        self.catalog['security']['commons-codec'] = '999.0.0'
        after = {p: self.project_text(p, self.catalog) for p in before}
        self.assertEqual({p for p in before if before[p] != after[p]}, {'github', 'security'})
        for p in ('github', 'security'):
            self.assertTrue(any('999.0.0' in value for value in after[p].values()))

    def test_common_update_keeps_historical_version_and_unrelated_projects(self):
        before = {p: self.project_text(p, self.catalog)
                  for p in self.composer.load_projects(ROOT)}
        self.catalog['common']['mcp-sdk'] = '999.0.0'
        after = {p: self.project_text(p, self.catalog) for p in before}
        self.assertEqual({p for p in before if before[p] != after[p]},
                         {'common'})
        for p in ('github', 'security'):
            historical = f'pom-{p}-historical.xml'
            self.assertEqual(before[p][historical], after[p][historical])

    def test_security_uses_its_own_canonical_mcp_version(self):
        before = self.project_text('security', self.catalog)
        self.catalog['common']['mcp-sdk'] = '999.0.0'
        self.assertEqual(before, self.project_text('security', self.catalog))
        self.catalog['security']['mcp-sdk'] = '999.0.1'
        after = self.project_text('security', self.catalog)
        self.assertIn('999.0.1', after['pom-six-security.xml'])
        self.assertEqual(before['pom-security-historical.xml'],
                         after['pom-security-historical.xml'])
        self.assertNotIn('999.0.1', self.project_text('common', self.catalog)['mcp/pom.xml'])

    def test_rejects_indirect_reference_to_uninherited_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            for folder in ('bases', 'contracts', 'models'):
                shutil.copytree(ROOT / folder, root / folder)
            catalog_path = root / 'bases/spring-stack.json'
            catalog = json.loads(catalog_path.read_text())
            catalog['mcp-sdk'] = '@{common.mcp-sdk}'
            catalog_path.write_text(json.dumps(catalog))
            with self.assertRaisesRegex(ValueError, 'undeclared shared base reference'):
                self.composer.materialize(root, 'security', root / 'out')

    def test_base_graph_cycle_even_with_distinct_keys(self):
        catalog = {'a': {'x': '@{b.y}', 'z': '2'}, 'b': {'y': '1', 'w': '@{a.z}'}}
        with self.assertRaisesRegex(ValueError, 'base dependency cycle'):
            self.composer.validate_catalog(catalog)

    def test_all_models_materialize_and_are_public(self):
        for project in self.composer.load_projects(ROOT):
            with self.subTest(project=project), tempfile.TemporaryDirectory() as temp:
                dest = pathlib.Path(temp)
                self.composer.materialize(ROOT, project, dest)
                self.assertTrue((dest / 'model-provenance.json').is_file())
                for path in dest.rglob('*.xml'):
                    self.composer.validate_public_pom(path.read_text())


if __name__ == '__main__':
    unittest.main()
