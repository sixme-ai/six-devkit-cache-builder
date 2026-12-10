#!/usr/bin/env python3
"""Compose registered bases and gate the exact outgoing repository.

The independent source oracle is exported from pinned private source bytes by
source_oracle.py. The runner has no private credentials and does not treat the
builder's catalogue or its generated POMs as the authority for expected GAVs.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import xml.etree.ElementTree as ET

from bundle_inventory import artifact_inventory
from source_oracle import N, exact_artifacts, field, sections

ROOT = Path(__file__).resolve().parents[1]
ID = re.compile(r'[a-z0-9-]+\Z')
COORD = re.compile(r'[A-Za-z0-9_.+()-]+\Z')
ET.register_namespace('', N[1:-1])


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def visit_base(name, bases, stack, ordered):
    if name in stack:
        raise ValueError('shared base dependency cycle: ' + ' -> '.join((*stack, name)))
    if name not in bases:
        raise ValueError(f'unknown shared base: {name}')
    if name in ordered:
        return
    for dependency in bases[name]['requires']:
        visit_base(dependency, bases, (*stack, name), ordered)
    ordered.append(name)


def registry(root):
    document = read_json(root / 'contracts/registry.json')
    bases = document['bases']
    if document['schema'] != 1 or not bases:
        raise ValueError('invalid shared base registry')
    for name, spec in bases.items():
        if not ID.fullmatch(name) or not re.fullmatch(r'[0-9a-f]{40}', spec['commit']):
            raise ValueError('invalid shared source identity')
        if not isinstance(spec['requires'], list) or len(set(spec['requires'])) != len(spec['requires']):
            raise ValueError('invalid shared base dependencies')
        visit_base(name, bases, (), [])
    return document


def selected_bases(document, project):
    bases = document['bases']
    ordered = []
    # Shared bases themselves inherit only their declared prerequisites. Other
    # consumers inherit every registered base, without a list in each consumer.
    selected = [project] if project in bases else sorted(bases)
    for name in selected:
        visit_base(name, bases, (), ordered)
    return ordered


def actual_parent(model):
    parent = model.find(N + 'parent')
    if parent is None:
        return None
    return {key: field(parent, key) for key in ('groupId', 'artifactId', 'version', 'relativePath')}


# An allowlist is independent of the exporter. In particular, no model can
# sneak in a repository, execution, private identifier or property override.
CHILDREN = {
    'project': {'modelVersion', 'parent', 'groupId', 'artifactId', 'version', 'packaging',
                'properties', 'dependencyManagement', 'dependencies', 'build', 'profiles'},
    'parent': {'groupId', 'artifactId', 'version', 'relativePath'},
    'dependencyManagement': {'dependencies'}, 'dependencies': {'dependency'},
    'dependency': {'groupId', 'artifactId', 'version', 'type', 'classifier', 'scope', 'optional', 'exclusions'},
    'exclusions': {'exclusion'}, 'exclusion': {'groupId', 'artifactId'},
    'build': {'pluginManagement', 'plugins'}, 'pluginManagement': {'plugins'},
    'plugins': {'plugin'}, 'plugin': {'groupId', 'artifactId', 'version', 'dependencies', 'inherited'},
    'profiles': {'profile'},
    'profile': {'id', 'properties', 'dependencyManagement', 'dependencies', 'build', 'profiles'},
}


def check_shape(node):
    tag = node.tag.removeprefix(N)
    if not node.tag.startswith(N) or node.attrib:
        raise ValueError('unexpected namespace or attribute in public model')
    children = list(node)
    if tag == 'properties':
        allowed = {c.tag.removeprefix(N) for c in children
                   if c.tag.endswith('.version') or c.tag == N + 'maven.compiler.release'}
    else:
        allowed = CHILDREN.get(tag, set())
    for child in children:
        if child.tag.removeprefix(N) not in allowed:
            raise ValueError('unexpected element in public model: ' + child.tag)
        check_shape(child)
    if tag not in ('dependencies', 'plugins', 'profiles', 'exclusions'):
        if len({c.tag for c in children}) != len(children):
            raise ValueError('duplicate scalar/container in public model')


def check_model(base, ident, model, expected):
    check_shape(model)
    for group in model.iter(N + 'groupId'):
        if (group.text or '').strip().startswith('ai.sixme'):
            raise ValueError('private coordinate in projected model')
    if any('SNAPSHOT' in (v.text or '').upper() for v in model.iter(N + 'version')):
        raise ValueError('snapshot coordinate in projected model')
    identity = [field(model, k) for k in ('modelVersion', 'groupId', 'artifactId', 'version')]
    if identity != ['4.0.0', 'dev.offline.cache', f'contract-{base}-{ident}', '1.0.0']:
        raise ValueError('invalid projected model identity')
    actual = {'parent': actual_parent(model), 'packaging': field(model, 'packaging'),
              'sections': sections(model)}
    required = {key: expected[key] for key in actual}
    if actual != required:
        raise ValueError(f'{base}/{ident}: projected declarations differ from canonical source oracle')
    return actual


def load_contract(root, base, spec):
    folder = root / 'contracts' / base
    oracle = read_json(folder / 'requirements.json')
    if oracle['schema'] != 1 or oracle['source'] != spec:
        raise ValueError(f'{base}: source revision or registry mismatch')
    expected = oracle['models']
    models = {p.stem: ET.parse(p).getroot() for p in sorted((folder / 'models').glob('*.xml'))}
    if not expected or set(models) != set(expected):
        raise ValueError(f'{base}: canonical model inventory differs')
    actual = {}
    for ident, model in models.items():
        if not re.fullmatch(r'm-[0-9a-f]{16}', ident):
            raise ValueError('invalid model identity')
        if not re.fullmatch(r'[0-9a-f]{64}', expected[ident]['source_sha256']):
            raise ValueError('missing source input hash')
        actual[ident] = check_model(base, ident, model, expected[ident])
    canonical = [list(x) for x in exact_artifacts(expected)]
    if canonical != oracle['exact_artifacts']:
        raise ValueError(f'{base}: oracle explicit artifact inventory is inconsistent')
    if [list(x) for x in exact_artifacts(actual)] != canonical:
        raise ValueError(f'{base}: projected exact artifact inventory differs from source')
    return models, oracle


def aliases_from_projection(root):
    document = registry(root)
    bindings = read_json(root / 'contracts/catalog-bindings.json')
    result = {}
    for base, mapping in bindings.items():
        models, _ = load_contract(root, base, document['bases'][base])
        records = {ident: {'parent': actual_parent(model), 'sections': sections(model)}
                   for ident, model in models.items()}
        artifacts = exact_artifacts(records)
        aliases = {}
        for alias, ga in mapping.items():
            versions = {v for g, a, v, _, _ in artifacts if [g, a] == ga}
            if len(versions) != 1:
                raise ValueError(f'{base}.{alias}: no unique canonical version')
            aliases[alias] = versions.pop()
        result[base] = aliases
    return result


def selected_contracts(root, project):
    doc = registry(root)
    return {name: load_contract(root, name, doc['bases'][name])
            for name in selected_bases(doc, project)}


def artifact_paths(coordinate):
    group, artifact, version, kind, classifier = coordinate
    if not all(COORD.fullmatch(p) for p in (group, artifact, version)):
        raise ValueError('nonliteral or unsafe public coordinate in source oracle')
    if group == 'ai.sixme' or group.startswith('ai.sixme.') or 'SNAPSHOT' in version.upper():
        raise ValueError('nonpublic or snapshot coordinate in source oracle')
    prefix = f'{group.replace(".", "/")}/{artifact}/{version}/{artifact}-{version}'
    paths = {prefix + '.pom'}
    if kind == 'pom':
        return paths
    if kind == 'test-jar':
        classifier = classifier or 'tests'
    elif kind not in ('jar', 'maven-plugin', 'bundle'):
        raise ValueError('unsupported Maven artifact type; extend the public contract explicitly')
    if classifier and not COORD.fullmatch(classifier):
        raise ValueError('invalid classifier')
    paths.add(prefix + (f'-{classifier}' if classifier else '') + '.jar')
    return paths


def required_paths(contracts):
    return {path for _, oracle in contracts.values()
            for artifact in oracle['exact_artifacts'] for path in artifact_paths(artifact)}


def verify_inventory(inventory, contracts):
    expected = required_paths(contracts)
    empty = hashlib.sha256(b'').hexdigest()
    missing = sorted(path for path in expected if path not in inventory or inventory[path] == empty)
    if missing:
        raise ValueError('canonical required artifact(s) absent from package: ' + ', '.join(missing))
    return len(expected)


def add_managed_plugins(root):
    build = root.find(N + 'build')
    if build is not None:
        managed = build.findall(N + 'pluginManagement/' + N + 'plugins/' + N + 'plugin')
        if managed:
            active = build.find(N + 'plugins')
            if active is None:
                active = ET.SubElement(build, N + 'plugins')
            present = {(field(p, 'groupId'), field(p, 'artifactId')) for p in active}
            for plugin in managed:
                if (field(plugin, 'groupId'), field(plugin, 'artifactId')) not in present:
                    active.append(copy.deepcopy(plugin))
    for profile in root.findall(N + 'profiles/' + N + 'profile'):
        add_managed_plugins(profile)


def write_reactor(folder, contracts):
    folder.mkdir(parents=True, exist_ok=False)
    root = ET.Element(N + 'project')
    for k, v in [('modelVersion', '4.0.0'), ('groupId', 'dev.offline.cache'),
                 ('artifactId', 'contract-reactor'), ('version', '1.0.0'), ('packaging', 'pom')]:
        ET.SubElement(root, N + k).text = v
    modules = ET.SubElement(root, N + 'modules')
    profiles = set()
    for base, (models, _) in contracts.items():
        for ident, model in models.items():
            module = f'{base}/{ident}'
            ET.SubElement(modules, N + 'module').text = module
            target = folder / module / 'pom.xml'
            target.parent.mkdir(parents=True)
            model = copy.deepcopy(model)
            add_managed_plugins(model)
            profiles.update(field(p, 'id') for p in model.findall(N + 'profiles/' + N + 'profile'))
            ET.ElementTree(model).write(target, encoding='utf-8', xml_declaration=True)
    ET.ElementTree(root).write(folder / 'pom.xml', encoding='utf-8', xml_declaration=True)
    return sorted(profiles)


LIFECYCLE_PLUGINS = frozenset({
    'maven-clean-plugin', 'maven-resources-plugin', 'maven-compiler-plugin',
    'maven-surefire-plugin', 'maven-jar-plugin', 'maven-install-plugin',
    'maven-deploy-plugin', 'maven-dependency-plugin',
})
UNRELATED_MANAGED_PLUGINS = frozenset({
    'kotlin-maven-plugin', 'hibernate-maven-plugin', 'liquibase-maven-plugin',
    'jooq-codegen-maven', 'native-maven-plugin', 'protobuf-maven-plugin',
    'flyway-maven-plugin',
})


def section_plugin_ids(record):
    ids = {p['artifactId'] for key in ('plugins', 'managed_plugins') for p in record[key]}
    for profile in record['profiles']:
        ids.update(section_plugin_ids(profile['sections']))
    return ids


def declared_plugin_ids(contracts):
    ids = set(LIFECYCLE_PLUGINS)
    for _, oracle in contracts.values():
        for model in oracle['models'].values():
            ids.update(section_plugin_ids(model['sections']))
    return sorted(ids)


def reject_unrelated_managed_plugins(paths, contracts, project=None):
    forbidden = UNRELATED_MANAGED_PLUGINS - ({'flyway-maven-plugin'} if project == 'aquifer' else set())
    allowed = required_paths(contracts)
    for path in paths:
        parts = Path(path).parts
        if len(parts) >= 4 and parts[-3] in forbidden and path.endswith('.jar'):
            if path not in allowed:
                raise ValueError('Unexpected unrelated managed plugin: ' + path)


def plugin_only_profiles(contracts):
    # A projected model has no executions or extensions. Be conservative about
    # future models: inheritance or any other profile input keeps the full matrix.
    for models, _ in contracts.values():
        for model in models.values():
            if model.find(N + 'parent') is not None:
                return False
            for profile in model.findall(N + 'profiles/' + N + 'profile'):
                if not is_plugin_only_profile(profile):
                    return False
    return True


def is_plugin_only_profile(profile):
    if any(child.tag not in (N + 'id', N + 'build') for child in profile):
        return False
    build = profile.find(N + 'build')
    if build is None:
        return True
    if any(child.tag != N + 'plugins' for child in build):
        return False
    for plugin in build.findall(N + 'plugins/' + N + 'plugin'):
        if field(plugin, 'artifactId') == 'maven-dependency-plugin':
            return False
        if any(child.tag not in (N + 'groupId', N + 'artifactId', N + 'version',
                                 N + 'dependencies', N + 'inherited') for child in plugin):
            return False
    return True


def resolution_variants(project, contracts, profiles):
    variants = [[]] + [[profile] for profile in profiles]
    if len(profiles) > 1:
        variants.append(profiles)
    reuse_dependencies = project == 'ci-common' and plugin_only_profiles(contracts)
    return [(active, not active or not reuse_dependencies) for active in variants]


def run_maven(folder, repository, variants, offline, dependency_version, plugin_ids):
    # Preserve the plugin matrix: profile activation may select different plugins.
    # The plugin allowlist must not filter the independent dependency resolution.
    for active, resolve_dependencies in variants:
        command = ['mvn', '-B', '-ntp', '-f', str(folder / 'pom.xml'),
                   f'-Dmaven.repo.local={repository}']
        if offline:
            command.append('-o')
        if active:
            command.append('-P' + ','.join(active))
        dependency = f'org.apache.maven.plugins:maven-dependency-plugin:{dependency_version}'
        if resolve_dependencies:
            subprocess.run([*command, dependency + ':resolve', '-DincludeScope=test'],
                           cwd=folder, check=True)
        subprocess.run([*command, dependency + ':resolve-plugins',
                        '-DincludeArtifactIds=' + ','.join(plugin_ids)], cwd=folder, check=True)


def run_inherited_seeds(root, project, contracts, repository, folder, offline):
    # Reuse project-specific probes, not previously built ZIPs. Each runs in its
    # own workspace but shares this generation's fresh Maven repository.
    from compose_models import load_projects, materialize
    projects = load_projects(root)
    for base in contracts:
        if base == project or base not in projects:
            continue
        seed = folder / ('seed-' + base)
        materialize(root, base, seed)
        env = dict(os.environ, DEVKIT_SEED_ONLY='1', DEVKIT_BUNDLE_REPOSITORY=str(repository))
        if offline:
            env['MAVEN_ARGS'] = '-o ' + env.get('MAVEN_ARGS', '')
        subprocess.run(['bash', str(seed / projects[base]['script'])], env=env, check=True)


def resolve_shared(root, project, repository, folder, offline=False):
    from compose_models import load_catalog
    contracts = selected_contracts(root, project)
    profiles = write_reactor(folder, contracts)
    dependency = load_catalog(root / 'bases')['ci-common']['dependency']
    variants = resolution_variants(project, contracts, profiles)
    run_maven(folder, repository, variants, offline, dependency, declared_plugin_ids(contracts))
    run_inherited_seeds(root, project, contracts, repository, folder, offline)
    if not offline:
        # Before the consumer adds its own artifacts, enforce the shared boundary.
        paths = (p.relative_to(repository).as_posix() for p in repository.rglob('*.jar'))
        reject_unrelated_managed_plugins(paths, contracts)
    return contracts


def verify_archive(root, project, archive, scratch):
    contracts = selected_contracts(root, project)
    inventory = artifact_inventory(archive)
    count = verify_inventory(inventory, contracts)
    # Apply the anti-pollution gate to every exact outgoing distribution,
    # including plugins added by the consumer seed after shared resolution.
    # Permit only exact canonical requirements and the explicit Aquifer exception.
    reject_unrelated_managed_plugins(inventory, contracts, project)
    print(f'Canonical source oracle: {count} required artifact files present', flush=True)
    scratch.mkdir(parents=True, exist_ok=False)
    with tarfile.open(archive, 'r:gz') as tar:
        tar.extractall(scratch, filter='data')
    resolve_shared(root, project, scratch / 'maven-repository', scratch / 'proof', offline=True)
    return {'bases': {name: {'source': oracle['source'],
                             'oracle_sha256': hashlib.sha256((root / 'contracts' / name /
                                                              'requirements.json').read_bytes()).hexdigest()}
                      for name, (_, oracle) in contracts.items()},
            'required_artifact_files': count, 'canonical_projection_verified': True,
            'extracted_repository_offline_verified': True,
            'source_scope': 'pinned_export_not_live_private_checkout'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'resolve', 'verify'))
    parser.add_argument('project')
    parser.add_argument('path', type=Path, nargs='?')
    parser.add_argument('scratch', type=Path, nargs='?')
    args = parser.parse_args()
    if args.action == 'check':
        contracts = selected_contracts(ROOT, args.project)
        print('Canonical bases: ' + ', '.join(contracts))
        return
    if args.path is None or args.scratch is None:
        parser.error('path and scratch are required')
    if args.action == 'resolve':
        resolve_shared(ROOT, args.project, args.path.resolve(), args.scratch.resolve())
    else:
        receipt = verify_archive(ROOT, args.project, args.path.resolve(), args.scratch.resolve())
        (args.scratch / 'canonical-verification.json').write_text(json.dumps(receipt, sort_keys=True) + '\n')
        print('Canonical shared contract verification: PASS')


if __name__ == '__main__':
    main()
