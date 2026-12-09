#!/usr/bin/env python3
"""Inspect exactly the public repository contained in an outgoing Maven tarball."""
import argparse
import hashlib
import json
from pathlib import PurePosixPath
import re
import tarfile

from central_cache import CHECKSUMS, SEGMENT, artifact_path

REPOSITORY = 'maven-repository'
METADATA = re.compile(r'maven-metadata(?:-[A-Za-z0-9_.+()-]+)?\.xml\Z')
CHECKSUM_ALGORITHMS = {'.sha1': 'sha1', '.sha256': 'sha256', '.sha512': 'sha512', '.md5': 'md5'}


def checksum_suffix(name):
    return next((suffix for suffix in CHECKSUMS if name.endswith(suffix)), '')


def mutable_metadata(name):
    base = name.removesuffix(checksum_suffix(name))
    return bool(METADATA.fullmatch(base)) or base in ('_remote.repositories', 'resolver-status.properties')


def member_path(name):
    parts = name.split('/')
    if (parts[0] != REPOSITORY or any(not SEGMENT.fullmatch(p) or p in ('.', '..') for p in parts)
            or any('SNAPSHOT' in p.upper() for p in parts)):
        raise ValueError(f'invalid repository member: {name}')
    relative = parts[1:]
    if relative[:2] == ['ai', 'sixme'] or relative[:3] == ['dev', 'offline', 'cache']:
        raise ValueError(f'private or synthetic artifact: {name}')
    return '/'.join(relative)


def file_kind(relative):
    parts = relative.split('/')
    name = parts[-1]
    if name.endswith('.lastUpdated'):
        raise ValueError(f'failed resolution marker: {relative}')
    if len(parts) >= 2 and mutable_metadata(name):
        return 'metadata'
    _, kind = artifact_path('/maven2/' + relative)
    return kind


def file_hashes(stream):
    hashes = {name: hashlib.new(name) for name in CHECKSUM_ALGORITHMS.values()}
    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
        for digest in hashes.values():
            digest.update(chunk)
    return {name: digest.hexdigest() for name, digest in hashes.items()}


def checksum_text(stream, suffix):
    raw = stream.read(4097)
    width = hashlib.new(CHECKSUM_ALGORITHMS[suffix]).digest_size * 2
    text = raw.decode('ascii').strip()
    if len(raw) > 4096 or not re.fullmatch(rf'[a-fA-F0-9]{{{width}}}(?:\s+[^\r\n]+)?', text):
        raise ValueError('invalid archived checksum')
    return text[:width].lower()


def artifact_inventory(archive):
    artifacts, members, hashes, checksums = {}, {}, {}, {}
    with tarfile.open(archive, 'r:gz') as bundle:
        for entry in bundle:
            relative = member_path(entry.name)
            if relative in members:
                raise ValueError(f'duplicate repository member: {entry.name}')
            members[relative] = entry.isdir()
            if entry.isdir():
                continue
            if not relative or entry.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or entry.size <= 0:
                raise ValueError(f'invalid or empty repository file: {entry.name}')
            kind = file_kind(relative)
            suffix = checksum_suffix(relative)
            with bundle.extractfile(entry) as stream:
                if suffix:
                    checksums[relative] = checksum_text(stream, suffix)
                    stream.seek(0)
                hashes[relative] = file_hashes(stream)
            if kind != 'metadata':
                artifacts[relative] = hashes[relative]['sha256']
    for relative in members:
        for parent in PurePosixPath(relative).parents:
            if members.get(parent.as_posix()) is False:
                raise ValueError(f'file used as repository directory: {parent}')
    for relative, expected in checksums.items():
        suffix = checksum_suffix(relative)
        target = relative.removesuffix(suffix)
        if target not in hashes or hashes[target][CHECKSUM_ALGORITHMS[suffix]] != expected:
            raise ValueError(f'archived checksum mismatch or absent target: {relative}')
    if not any(file_kind(path) == 'artifact' for path in artifacts):
        raise ValueError('empty Maven distribution')
    return artifacts


def inventory_digest(artifacts):
    encoded = json.dumps(artifacts, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def verify_transfers(artifacts, metrics):
    expected = {path: digest for path, digest in artifacts.items() if file_kind(path) == 'artifact'}
    actual = metrics.get('served_artifacts')
    if not isinstance(actual, dict) or actual != expected:
        if not isinstance(actual, dict):
            raise ValueError('missing completed artifact transfer inventory')
        missing = sorted(expected.keys() - actual.keys())
        extra = sorted(actual.keys() - expected.keys())
        changed = sorted(p for p in expected.keys() & actual.keys() if expected[p] != actual[p])
        raise ValueError(f'archive/transport mismatch: missing={missing}, extra={extra}, changed={changed}')
    if metrics.get('conflicting_artifact_responses', 0) != 0:
        raise ValueError('conflicting completed artifact responses')
    if type(metrics.get('completed_artifact_responses')) is not int or metrics['completed_artifact_responses'] < len(expected):
        raise ValueError('invalid completed artifact response count')


def manifest(artifacts):
    print('resolution_inventory_sha256=' + inventory_digest(artifacts))
    print(f'resolution_artifact_files={len(artifacts)}')
    for path, digest in sorted(artifacts.items()):
        print(f'artifact_sha256={digest} {path}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive')
    parser.add_argument('--compare')
    parser.add_argument('--transport')
    args = parser.parse_args()
    artifacts = artifact_inventory(args.archive)
    if args.transport:
        with open(args.transport, encoding='utf-8') as stream:
            verify_transfers(artifacts, json.load(stream))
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
