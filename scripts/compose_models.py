#!/usr/bin/env python3
"""Expand explicit public seed declarations; Maven alone resolves dependencies."""
import argparse
import hashlib
import json
import pathlib
import re
import sys
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]
REFERENCE = re.compile(r'@\{([a-z0-9-]+)\.([a-z0-9-]+)\}')
IDENTIFIER = re.compile(r'[a-z0-9-]+\Z')


def load_catalog(path):
    catalog = {}
    for source in sorted(path.glob('*.json')):
        values = json.loads(source.read_text(encoding='utf-8'), object_pairs_hook=unique_keys)
        if not IDENTIFIER.fullmatch(source.stem) or not isinstance(values, dict):
            raise ValueError(f'invalid base: {source.name}')
        if any(not IDENTIFIER.fullmatch(k) or not isinstance(v, str) for k, v in values.items()):
            raise ValueError(f'invalid declaration: {source.name}')
        catalog[source.stem] = values
    # Public canonical aliases are derived from verified source projections,
    # not maintained as shadow version literals in the template catalogue.
    if (path.parent / 'contracts/registry.json').is_file():
        from shared_contracts import aliases_from_projection
        for base, aliases in aliases_from_projection(path.parent).items():
            target = catalog.setdefault(base, {})
            if set(target) & set(aliases):
                raise ValueError(f'canonical alias shadowed by manual declaration: {base}')
            target.update(aliases)
    validate_catalog(catalog)
    return catalog


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate declaration: {key}')
        result[key] = value
    return result


def expand(source, catalog, stack=(), used=None):
    def replace(match):
        base, name = match.groups()
        reference = f'{base}.{name}'
        if reference in stack:
            raise ValueError('base reference cycle: ' + ' -> '.join((*stack, reference)))
        if base not in catalog or name not in catalog[base]:
            raise ValueError(f'unknown base reference: {reference}')
        if used is not None:
            used.add(reference)
        return expand(catalog[base][name], catalog, (*stack, reference), used)

    rendered = REFERENCE.sub(replace, source)
    if '@{' in rendered:
        raise ValueError('invalid or unresolved base reference')
    return rendered


def validate_catalog(catalog):
    edges = {base: set() for base in catalog}
    for base, declarations in catalog.items():
        for value in declarations.values():
            expand(value, catalog)
            edges[base].update(other for other, _ in REFERENCE.findall(value) if other != base)
    for base in edges:
        check_base_cycle(base, edges, ())


def check_base_cycle(base, edges, stack):
    if base in stack:
        raise ValueError('base dependency cycle: ' + ' -> '.join((*stack, base)))
    for child in edges[base]:
        check_base_cycle(child, edges, (*stack, base))


def validate_public_pom(content):
    model = ET.fromstring(content)
    namespace = {'m': 'http://maven.apache.org/POM/4.0.0'}
    for group in model.findall('.//m:groupId', namespace):
        if (group.text or '').strip().startswith('ai.sixme'):
            raise ValueError('private Maven coordinate in public model')
    for version in model.findall('.//m:version', namespace):
        if 'SNAPSHOT' in (version.text or '').upper():
            raise ValueError('uncontrolled SNAPSHOT in public model')
    if model.findall('.//m:repositories', namespace) or model.findall('.//m:pluginRepositories', namespace):
        raise ValueError('public models must use Maven Central only')


def load_projects(root):
    return {path.parent.name: json.loads(path.read_text(encoding='utf-8'),
                                        object_pairs_hook=unique_keys)
            for path in sorted((root / 'models').glob('*/project.json'))}


def project_sources(root, project):
    projects = load_projects(root)
    if project not in projects:
        raise ValueError(f'unknown project: {project}')
    return projects[project]


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def validate_base_references(root, project, used, imports):
    from shared_contracts import registry, selected_bases
    if not (root / 'contracts/registry.json').is_file():
        return
    document = registry(root)
    selected = set(selected_bases(document, project))
    referenced = {reference.split('.', 1)[0] for reference in used}
    referenced.update(pathlib.PurePosixPath(source).parts[0] for source in imports)
    unexpected = (referenced & document['bases'].keys()) - selected
    if unexpected:
        raise ValueError(f'{project}: undeclared shared base reference: {sorted(unexpected)}')


def materialize(root, project, output):
    spec = project_sources(root, project)
    catalog = load_catalog(root / 'bases')
    used = set()
    provenance = {}
    for relative in spec['files']:
        parts = pathlib.PurePosixPath(relative)
        if parts.is_absolute() or '..' in parts.parts:
            raise ValueError(f'invalid output path: {relative}')
        source = spec.get('imports', {}).get(relative, f'{project}/{relative}.in')
        src = (root / 'models' / source).resolve()
        if not src.is_relative_to((root / 'models').resolve()):
            raise ValueError(f'invalid model import: {source}')
        dst = output / relative
        content = src.read_text(encoding='utf-8')
        result = expand(content, catalog, used=used)
        if dst.suffix == '.xml':
            validate_public_pom(result)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(result, encoding='utf-8')
        if dst.suffix == '.sh':
            dst.chmod(0o755)
        provenance[str(src.relative_to(root))] = sha256(content.encode('utf-8'))
    validate_base_references(root, project, used, spec.get('imports', {}).values())
    resolved = {key: expand('@{' + key + '}', catalog) for key in sorted(used)}
    provenance['selected_declarations_sha256'] = sha256(
        json.dumps(resolved, sort_keys=True, separators=(',', ':')).encode('utf-8'))
    (output / 'model-provenance.json').write_text(
        json.dumps({'project': project, 'files': provenance, 'references': sorted(used)},
                   indent=2, sort_keys=True) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project')
    parser.add_argument('output', type=pathlib.Path, nargs='?')
    parser.add_argument('--describe', action='store_true')
    args = parser.parse_args()
    try:
        if args.describe:
            print(json.dumps(project_sources(ROOT, args.project), sort_keys=True))
            return 0
        if args.output is None:
            raise ValueError('output directory is required')
        if args.output.exists() and any(args.output.iterdir()):
            raise ValueError('output directory must be empty')
        args.output.mkdir(parents=True, exist_ok=True)
        materialize(ROOT, args.project, args.output)
    except (OSError, ValueError, KeyError, ET.ParseError) as error:
        print(f'model composition failed: {error}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
