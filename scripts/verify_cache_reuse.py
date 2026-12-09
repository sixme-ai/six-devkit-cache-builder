#!/usr/bin/env python3
"""Prove cache reuse from an independent restored or second generation."""
import argparse
import json
from pathlib import Path


from validate_bundle import (REUSE_FIELDS, read_manifest, validate_reuse, validate_transport,
                             validate_warm, validate_restored_reuse, json_field)


def record_restored_reuse(manifest, restored_key):
    fields, artifacts = read_manifest(manifest)
    if REUSE_FIELDS & fields.keys():
        raise ValueError('cache reuse receipt already present')
    warm = json_field(fields, 'resolution_transport')
    validate_transport(artifacts, warm)
    if not restored_key:
        return False
    try:
        validate_warm(warm)
    except ValueError:
        return False
    validate_restored_reuse({**fields, 'cache_restored_key': restored_key}, warm)
    with manifest.open('a', encoding='utf-8') as stream:
        stream.write('cache_restored_key=' + restored_key + '\n')
        stream.write('cache_reuse_mode=restored-cache\n')
        stream.write('cache_reuse_verification=PASS\n')
    print(f"Restored cache generation: {warm['artifact_hits']} artifact hits, zero upstream artifact bytes")
    return True


def record_two_generations(first_path, second_path):
    first, first_artifacts = read_manifest(first_path)
    second, second_artifacts = read_manifest(second_path)
    initial = json_field(first, 'resolution_transport')
    warm = json_field(second, 'resolution_transport')
    if (first_artifacts != second_artifacts
            or first['resolution_inventory_sha256'] != second['resolution_inventory_sha256']
            or first['source_commit'] != second['source_commit']
            or first['bundle_project'] != second['bundle_project']):
        raise SystemExit('immutable distribution or source changed during warm generation')
    validate_transport(first_artifacts, initial)
    validate_transport(second_artifacts, warm)
    validate_reuse(initial, warm)
    if REUSE_FIELDS & second.keys():
        raise ValueError('cache reuse receipt already present')
    with second_path.open('a', encoding='utf-8') as stream:
        stream.write('cache_reuse_mode=two-generations\n')
        stream.write('first_generation_transport=' + json.dumps(initial, sort_keys=True) + '\n')
        stream.write('first_generation_elapsed_seconds=' + first['generation_elapsed_seconds'] + '\n')
        stream.write('cache_reuse_verification=PASS\n')
    print(f"Warm generation: {warm['artifact_hits']} artifact hits, zero upstream artifact bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('first', type=Path)
    parser.add_argument('second', type=Path, nargs='?')
    parser.add_argument('--restored-key')
    args = parser.parse_args()
    if args.restored_key is not None:
        if args.second is not None:
            parser.error('restored cache proof uses one independent manifest')
        return 0 if record_restored_reuse(args.first, args.restored_key) else 3
    if args.second is None:
        parser.error('second generation manifest is required')
    record_two_generations(args.first, args.second)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
