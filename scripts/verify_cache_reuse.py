#!/usr/bin/env python3
"""Require a second fresh distribution to use the first generation's immutable cache."""
import argparse
import json
from pathlib import Path


def manifest_fields(path):
    result = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        if '=' in line:
            key, value = line.split('=', 1)
            if key != 'artifact_sha256':
                result[key] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('first', type=Path)
    parser.add_argument('second', type=Path)
    args = parser.parse_args()
    first = manifest_fields(args.first)
    second = manifest_fields(args.second)
    initial = json.loads(first['resolution_transport'])
    warm = json.loads(second['resolution_transport'])
    if first['resolution_inventory_sha256'] != second['resolution_inventory_sha256']:
        raise SystemExit('immutable distribution changed during warm generation')
    if warm.get('artifact_hits', 0) <= 0:
        raise SystemExit('second generation did not reuse cached artifacts')
    for key in ('artifact_misses', 'upstream_artifact_bytes', 'corrupt_entries',
                'repeated_completed_artifact_downloads', 'unique_artifacts_downloaded'):
        if warm.get(key, 0) != 0:
            raise SystemExit(f'unexpected warm generation {key}: {warm[key]}')
    with args.second.open('a', encoding='utf-8') as stream:
        stream.write('first_generation_transport=' + json.dumps(initial, sort_keys=True) + '\n')
        stream.write('first_generation_elapsed_seconds=' + first['generation_elapsed_seconds'] + '\n')
        stream.write('cache_reuse_verification=PASS\n')
    print(f"Warm generation: {warm['artifact_hits']} artifact hits, zero upstream artifact bytes")


if __name__ == '__main__':
    main()
