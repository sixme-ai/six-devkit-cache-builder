#!/usr/bin/env python3
"""Require a second fresh distribution to use the first generation's immutable cache."""
import argparse
import json
from pathlib import Path


from validate_bundle import read_manifest, validate_reuse, validate_transport, json_field


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('first', type=Path)
    parser.add_argument('second', type=Path)
    args = parser.parse_args()
    first, first_artifacts = read_manifest(args.first)
    second, second_artifacts = read_manifest(args.second)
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
    if 'cache_reuse_verification' in second:
        raise SystemExit('cache reuse receipt already present')
    with args.second.open('a', encoding='utf-8') as stream:
        stream.write('first_generation_transport=' + json.dumps(initial, sort_keys=True) + '\n')
        stream.write('first_generation_elapsed_seconds=' + first['generation_elapsed_seconds'] + '\n')
        stream.write('cache_reuse_verification=PASS\n')
    print(f"Warm generation: {warm['artifact_hits']} artifact hits, zero upstream artifact bytes")


if __name__ == '__main__':
    main()
