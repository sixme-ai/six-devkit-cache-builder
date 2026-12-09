#!/usr/bin/env python3
"""Inspect exactly the public repository contained in an outgoing Maven tarball."""
import argparse
import hashlib
import json
from pathlib import PurePosixPath
import tarfile


def artifact_inventory(archive):
    artifacts = {}
    seen = set()
    with tarfile.open(archive, 'r:gz') as bundle:
        for entry in bundle:
            path = PurePosixPath(entry.name)
            if path.is_absolute() or '..' in path.parts or path.parts[:1] != ('maven-repository',):
                raise ValueError(f'invalid repository member: {entry.name}')
            if entry.isdir():
                continue
            if not entry.isfile() or str(path) in seen:
                raise ValueError(f'invalid or duplicate file: {entry.name}')
            seen.add(str(path))
            relative = path.relative_to('maven-repository')
            if relative.parts[:2] == ('ai', 'sixme') or relative.parts[:3] == ('dev', 'offline', 'cache'):
                raise ValueError(f'private or synthetic artifact: {relative}')
            if relative.name.endswith('.lastUpdated'):
                raise ValueError(f'failed resolution marker: {relative}')
            if mutable_metadata(relative.name):
                continue
            with bundle.extractfile(entry) as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            artifacts[str(relative)] = digest
    if not artifacts:
        raise ValueError('empty Maven distribution')
    return artifacts


def mutable_metadata(name):
    return (name.startswith('maven-metadata') or name == '_remote.repositories'
            or name == 'resolver-status.properties')


def manifest(artifacts):
    encoded = json.dumps(artifacts, sort_keys=True, separators=(',', ':')).encode('utf-8')
    print('resolution_inventory_sha256=' + hashlib.sha256(encoded).hexdigest())
    print(f'resolution_artifact_files={len(artifacts)}')
    for path, digest in sorted(artifacts.items()):
        print(f'artifact_sha256={digest} {path}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive')
    parser.add_argument('--compare')
    args = parser.parse_args()
    artifacts = artifact_inventory(args.archive)
    if args.compare:
        previous = artifact_inventory(args.compare)
        if artifacts != previous:
            different = set(artifacts).symmetric_difference(previous)
            changed = {key for key in artifacts.keys() & previous.keys() if artifacts[key] != previous[key]}
            raise SystemExit(f'resolution inventory changed: {sorted(different | changed)}')
        print(f'Identical immutable resolution inventory: {len(artifacts)} files')
    else:
        manifest(artifacts)


if __name__ == '__main__':
    main()
