#!/usr/bin/env python3
"""Export public Maven declarations from an authorized, pinned source checkout.

This tool is run on the trusted side, never by the public Actions runner.
Only public coordinates and coordinate-related properties are exported.
No original POM, configuration, application sources or credentials are exported.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

NS = '{http://maven.apache.org/POM/4.0.0}'
ET.register_namespace('', NS[1:-1])
SAFE = re.compile(r'[A-Za-z0-9_.+${}:-]+\Z')
ID = re.compile(r'[a-z0-9-]+\Z')
FIELDS = ('groupId', 'artifactId', 'version', 'type', 'classifier', 'scope', 'optional')


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args])


def read_source(root, spec):
    commit = spec['commit']
    if git(root, 'rev-parse', 'HEAD').decode().strip() != commit:
        raise ValueError('source checkout does not match pinned commit')
    files = git(root, 'ls-tree', '-r', '--name-only', '-z', commit).decode().split('\0')
    poms = sorted(p for p in files if p == 'pom.xml' or p.endswith('/pom.xml'))
    if 'pom.xml' not in poms:
        raise ValueError('pinned source has no root POM')
    configured = spec.get('overlays', [])
    if len(configured) != len(set(configured)) or any(p not in files for p in configured):
        raise ValueError('duplicate or missing source input')
    # Maven provider configuration is a source too. Do not silently lose newly
    # introduced overlay XML merely because it is absent from a manual list.
    discovered = [p for p in files if p.startswith('config/maven/') and p.endswith('.xml')]
    paths = sorted(set(poms + configured + discovered))
    # Read committed bytes, not possibly modified files in the working tree.
    return {p: git(root, 'show', f'{commit}:{p}') for p in paths}


def value(element, tag):
    return element.findtext(NS + tag)


def safe(text):
    if text is None or not SAFE.fullmatch(text.strip()):
        raise ValueError('unsupported or unsafe Maven declaration')
    return text.strip()


def private(group):
    return group == 'ai.sixme' or group.startswith('ai.sixme.')


def coord(element, kind):
    group = value(element, 'groupId') or ('org.apache.maven.plugins' if kind == 'plugin' else '')
    if private(group):
        return None
    result = ET.Element(NS + kind)
    ET.SubElement(result, NS + 'groupId').text = safe(group)
    for field in FIELDS[1:]:
        text = value(element, field)
        if text is not None:
            if field == 'version' and 'SNAPSHOT' in text.upper():
                raise ValueError('public snapshot is not supported')
            ET.SubElement(result, NS + field).text = safe(text)
    if value(result, 'artifactId') is None:
        raise ValueError('missing artifactId')
    return result


def dependencies(parent):
    result = ET.Element(NS + 'dependencies')
    for node in parent.findall(NS + 'dependency'):
        item = coord(node, 'dependency')
        if item is None:
            continue
        if value(item, 'scope') == 'system':
            raise ValueError('public system-scoped dependency cannot be distributed')
        exclusions = node.find(NS + 'exclusions')
        if exclusions is not None:
            out = ET.SubElement(item, NS + 'exclusions')
            for ex in exclusions.findall(NS + 'exclusion'):
                group, artifact = value(ex, 'groupId'), value(ex, 'artifactId')
                if not private(group or ''):
                    x = ET.SubElement(out, NS + 'exclusion')
                    for key, val in [('groupId', group), ('artifactId', artifact)]:
                        ET.SubElement(x, NS + key).text = safe(val) if val != '*' else val
        result.append(item)
    return result


def plugins(parent):
    result = ET.Element(NS + 'plugins')
    for node in parent.findall(NS + 'plugin'):
        item = coord(node, 'plugin')
        if item is None:
            continue
        dep = node.find(NS + 'dependencies')
        if dep is not None:
            item.append(dependencies(dep))
        inherited = value(node, 'inherited')
        if inherited is not None:
            ET.SubElement(item, NS + 'inherited').text = safe(inherited)
        result.append(item)
    return result


def properties(node):
    result = ET.Element(NS + 'properties')
    for child in node:
        name = child.tag.removeprefix(NS)
        # Only properties relevant to dependency/version resolution are public.
        if name.endswith('.version') or name in ('java.version', 'maven.compiler.release'):
            result.append(ET.Element(child.tag))
            result[-1].text = safe(child.text)
    return result


def section(source, target, path, transform):
    node = source.find('/'.join(NS + part for part in path.split('/')))
    if node is None:
        return
    current = target
    for part in path.split('/')[:-1]:
        child = current.find(NS + part)
        if child is None:
            child = ET.SubElement(current, NS + part)
        current = child
    current.append(transform(node))


def copy_sections(source, target):
    section(source, target, 'properties', properties)
    section(source, target, 'dependencyManagement/dependencies', dependencies)
    section(source, target, 'dependencies', dependencies)
    section(source, target, 'build/pluginManagement/plugins', plugins)
    section(source, target, 'build/plugins', plugins)
    # Profile-specific coordinate declarations retain Maven profile isolation.
    original = source.find(NS + 'profiles')
    if original is not None:
        out = ET.SubElement(target, NS + 'profiles')
        for profile in original.findall(NS + 'profile'):
            p = ET.SubElement(out, NS + 'profile')
            ET.SubElement(p, NS + 'id').text = safe(value(profile, 'id'))
            copy_sections(profile, p)


def model_id(path):
    return 'm-' + hashlib.sha256(path.encode()).hexdigest()[:16]


def project(base, ident, packaging):
    out = ET.Element(NS + 'project')
    for k, v in [('modelVersion', '4.0.0'), ('groupId', 'dev.offline.cache'),
                 ('artifactId', f'contract-{base}-{ident}'), ('version', '1.0.0'),
                 ('packaging', packaging)]:
        ET.SubElement(out, NS + k).text = v
    return out


def write_parent(source, target, path, base, source_models):
    parent = source.find(NS + 'parent')
    if parent is None:
        return
    group = value(parent, 'groupId') or ''
    if private(group):
        rel = value(parent, 'relativePath')
        rel = '../pom.xml' if rel is None else rel
        from posixpath import normpath, dirname, join
        parent_path = normpath(join(dirname(path), rel))
        if parent_path not in source_models:
            raise ValueError('private parent is outside pinned source; cannot infer contract')
        element = ET.Element(NS + 'parent')
        for k, v in [('groupId', 'dev.offline.cache'),
                     ('artifactId', f'contract-{base}-{model_id(parent_path)}'),
                     ('version', '1.0.0'), ('relativePath', f'../{model_id(parent_path)}/pom.xml')]:
            ET.SubElement(element, NS + k).text = v
    else:
        element = coord(parent, 'parent')
        ET.SubElement(element, NS + 'relativePath')
    target.insert(1, element)


def export_models(base, inputs):
    sources = {p: ET.fromstring(data) for p, data in inputs.items() if p.endswith('pom.xml')}
    output = {}
    for path, root in sources.items():
        ident = model_id(path)
        out = project(base, ident, value(root, 'packaging') or 'jar')
        write_parent(root, out, path, base, sources)
        copy_sections(root, out)
        output[ident] = out
    # The CI provider contributes profiles and lifecycle plugins outside its POM.
    for path, data in inputs.items():
        if path in sources:
            continue
        root = ET.fromstring(data)
        ident = model_id(path)
        out = project(base, ident, 'pom')
        if root.tag == NS + 'profiles':
            holder = ET.Element(NS + 'project')
            holder.append(root)
            copy_sections(holder, out)
        elif root.tag == NS + 'pluginManagement':
            build = ET.SubElement(out, NS + 'build')
            management = ET.SubElement(build, NS + 'pluginManagement')
            management.append(plugins(root.find(NS + 'plugins')))
        else:
            raise ValueError('unsupported external Maven contract input')
        output[ident] = out
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base')
    parser.add_argument('source', type=Path)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    if not ID.fullmatch(args.base):
        raise ValueError('invalid base name')
    spec = json.loads((args.root / 'contracts/registry.json').read_text())['bases'][args.base]
    inputs = read_source(args.source, spec)
    models = export_models(args.base, inputs)
    dest = args.root / 'contracts' / args.base / 'models'
    dest.mkdir(parents=True, exist_ok=True)
    expected = {f'{ident}.xml' for ident in models}
    for path in dest.glob('*.xml'):
        if path.name not in expected:
            path.unlink()
    for ident, tree in sorted(models.items()):
        ET.indent(tree, space='  ')
        ET.ElementTree(tree).write(dest / f'{ident}.xml', encoding='utf-8', xml_declaration=True)
    print(f'{args.base}: {len(models)} public models exported from {spec["commit"]}')


if __name__ == '__main__':
    main()
