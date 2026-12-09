#!/usr/bin/env python3
"""Independent oracle: extract canonical declarations from committed source XML.

This path does not read the projected POMs or the builder's version catalogue.
It is run on the trusted side; its output contains public requirements only.
"""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import xml.etree.ElementTree as ET
from source_contract import read_source

N = '{http://maven.apache.org/POM/4.0.0}'
FIELDS = ('groupId', 'artifactId', 'version', 'type', 'classifier', 'scope', 'optional')
PATHS = {'dependencies': 'dependencies/dependency',
         'managed_dependencies': 'dependencyManagement/dependencies/dependency',
         'plugins': 'build/plugins/plugin',
         'managed_plugins': 'build/pluginManagement/plugins/plugin'}
VAR = re.compile(r'\$\{([^}]+)\}')


def path_id(path):
    return 'm-' + hashlib.sha256(path.encode()).hexdigest()[:16]


def nodes(root, path):
    return root.findall('/'.join(N + p for p in path.split('/')))


def field(node, name):
    return (node.findtext(N + name) or '').strip()


def public(group):
    return group != 'ai.sixme' and not group.startswith('ai.sixme.')


def declared_coordinate(node, plugin=False):
    group = field(node, 'groupId') or ('org.apache.maven.plugins' if plugin else '')
    if not public(group):
        return None
    result = {'groupId': group, 'artifactId': field(node, 'artifactId')}
    for key in FIELDS[2:]:
        if node.find(N + key) is not None:
            result[key] = field(node, key)
    if plugin:
        if node.find(N + 'inherited') is not None:
            result['inherited'] = field(node, 'inherited')
        result['dependencies'] = declarations(node, 'dependencies/dependency')
    else:
        result['exclusions'] = [[field(ex, 'groupId'), field(ex, 'artifactId')]
                                for ex in nodes(node, 'exclusions/exclusion')
                                if public(field(ex, 'groupId'))]
    return result


def declarations(root, path):
    result = []
    for item in nodes(root, path):
        coord = declared_coordinate(item, path.endswith('/plugin'))
        if coord is not None:
            result.append(coord)
    return result


def sections(root):
    result = {key: declarations(root, path) for key, path in PATHS.items()}
    props = root.find(N + 'properties')
    result['properties'] = {} if props is None else {
        p.tag[len(N):]: (p.text or '').strip() for p in props
        if p.tag.endswith('.version') or p.tag == N + 'maven.compiler.release'}
    result['profiles'] = [{'id': field(p, 'id'), 'sections': sections(p)}
                          for p in nodes(root, 'profiles/profile')]
    return result


def canonical_parent(root, path, base, poms):
    parent = root.find(N + 'parent')
    if parent is None:
        return None
    if public(field(parent, 'groupId')):
        return {'groupId': field(parent, 'groupId'), 'artifactId': field(parent, 'artifactId'),
                'version': field(parent, 'version'), 'relativePath': ''}
    rel = parent.findtext(N + 'relativePath', '../pom.xml')
    target = posixpath.normpath(str(PurePosixPath(path).parent / rel))
    if target not in poms:
        raise ValueError('source has unresolved private parent')
    original = poms[target]
    if field(parent, 'artifactId') != field(original, 'artifactId'):
        raise ValueError('private relative parent does not match its identity')
    return {'groupId': 'dev.offline.cache', 'artifactId': f'contract-{base}-{path_id(target)}',
            'version': '1.0.0', 'relativePath': f'../{path_id(target)}/pom.xml'}


def read_private_links(poms, spec, registry):
    local = {field(p, 'artifactId') for p in poms.values()}
    permitted = {}
    # Private external links must be represented by a declared shared source.
    for base in spec['requires']:
        linked = registry['bases'][base]
        if linked.get('status', '').startswith('released-'):
            permitted[base] = linked['status'].removeprefix('released-')
    count = 0
    for root in poms.values():
        for kind in ('dependency', 'plugin'):
            for node in root.iter(N + kind):
                if public(field(node, 'groupId')):
                    continue
                artifact = field(node, 'artifactId')
                if artifact not in local and (artifact not in permitted or
                                               field(node, 'version') != permitted[artifact]):
                    raise ValueError('unrepresented private link in canonical source')
                count += 1
    return count


def covered_nodes(root):
    """Refuse any coordinate-bearing source construct not covered by the oracle."""
    known = {root}
    for path in PATHS.values():
        for node in nodes(root, path):
            known.add(node)
            known.update(nodes(node, 'exclusions/exclusion'))
            for dependency in nodes(node, 'dependencies/dependency'):
                known.add(dependency)
                known.update(nodes(dependency, 'exclusions/exclusion'))
    known.update(nodes(root, 'parent'))
    for profile in nodes(root, 'profiles/profile'):
        known.update(covered_nodes(profile))
    return known


def check_source_coverage(root):
    if root.tag == N + 'project':
        known = covered_nodes(root)
    elif root.tag == N + 'profiles':
        known = {root}
        for profile in root:
            known.update(covered_nodes(profile))
    elif root.tag == N + 'pluginManagement':
        holder = ET.Element(N + 'project')
        ET.SubElement(holder, N + 'build').append(root)
        known = covered_nodes(holder)
    else:
        raise ValueError('unsupported canonical Maven input')
    for node in root.iter():
        if node.find(N + 'artifactId') is not None and node not in known:
            raise ValueError('coordinate-bearing source declaration is not covered')
        if node.tag in {N + 'extensions', N + 'annotationProcessorPaths', N + 'artifactItems'}:
            raise ValueError('unsupported Maven resolution construct in canonical source')


def original_records(base, inputs, spec, registry):
    poms = {p: ET.fromstring(raw) for p, raw in inputs.items() if p.endswith('pom.xml')}
    count = read_private_links(poms, spec, registry)
    result = {}
    for path, raw in inputs.items():
        root = ET.fromstring(raw)
        check_source_coverage(root)
        if path in poms:
            record = sections(root)
            parent = canonical_parent(root, path, base, poms)
            packaging = field(root, 'packaging') or 'jar'
        elif root.tag == N + 'profiles':
            record = sections(ET.Element(N + 'project'))
            record['profiles'] = [{'id': field(p, 'id'), 'sections': sections(p)}
                                  for p in root.findall(N + 'profile')]
            parent, packaging = None, 'pom'
        elif root.tag == N + 'pluginManagement':
            record = sections(ET.Element(N + 'project'))
            record['managed_plugins'] = declarations(root, 'plugins/plugin')
            parent, packaging = None, 'pom'
        else:
            raise ValueError('unknown canonical input type')
        ident = path_id(path)
        result[ident] = {'source_sha256': hashlib.sha256(raw).hexdigest(),
                         'parent': parent, 'packaging': packaging, 'sections': record}
    return result, count


def resolve_text(text, props):
    if not text:
        return None
    seen = set()
    while VAR.search(text):
        if text in seen:
            raise ValueError('cyclic source version property')
        seen.add(text)
        def replace(match):
            if match[1] not in props:
                raise ValueError('source version property is not locally resolvable')
            return props[match[1]]
        text = VAR.sub(replace, text)
    return text


def model_properties(ident, records, seen=()):
    if ident in seen:
        raise ValueError('cyclic model parent')
    record = records[ident]
    parent = record['parent']
    inherited = {}
    if parent and parent['groupId'] == 'dev.offline.cache':
        parent_id = parent['relativePath'].split('/')[1]
        inherited = model_properties(parent_id, records, (*seen, ident))
    return {**inherited, **record['sections']['properties']}


def explicit_artifacts(items, props, kind):
    result = set()
    for item in items:
        version = resolve_text(item.get('version'), props)
        if version:
            result.add((item['groupId'], item['artifactId'], version,
                        'jar' if kind == 'plugin' else item.get('type', 'jar'),
                        item.get('classifier', '')))
        if kind == 'plugin':
            result.update(explicit_artifacts(item['dependencies'], props, 'dependency'))
    return result


def explicit_sections(record, props):
    props = {**props, **record['properties']}
    result = set()
    for kind in PATHS:
        result.update(explicit_artifacts(record[kind], props,
                                        'plugin' if kind.endswith('plugins') else 'dependency'))
    for profile in record['profiles']:
        result.update(explicit_sections(profile['sections'], props))
    return result


def exact_artifacts(records):
    result = set()
    for ident, item in records.items():
        props = model_properties(ident, records)
        parent = item['parent']
        if parent and parent['groupId'] != 'dev.offline.cache':
            result.add((parent['groupId'], parent['artifactId'],
                        resolve_text(parent['version'], props), 'pom', ''))
        result.update(explicit_sections(item['sections'], props))
    return sorted(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base')
    parser.add_argument('source', type=Path)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    registry = json.loads((args.root / 'contracts/registry.json').read_text())
    spec = registry['bases'][args.base]
    inputs = read_source(args.source, spec)
    records, count = original_records(args.base, inputs, spec, registry)
    output = {'schema': 1, 'source': spec, 'models': records,
              'omitted_private_links': count, 'exact_artifacts': exact_artifacts(records)}
    path = args.root / 'contracts' / args.base / 'requirements.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, indent=2, sort_keys=True) + '\n')
    print(f'{args.base}: {len(records)} source inputs, '
          f'{len(output["exact_artifacts"])} exact public coordinates; independent oracle exported')


if __name__ == '__main__':
    main()
