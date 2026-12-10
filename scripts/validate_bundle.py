#!/usr/bin/env python3
"""Recompute the outgoing bundle evidence before upload and publication."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile

from bundle_inventory import artifact_inventory, inventory_digest, verify_transfers
from compose_models import materialize, project_sources, unique_keys
from shared_contracts import (selected_contracts, verify_inventory,
                              reject_unrelated_managed_plugins)

ROOT = Path(__file__).resolve().parents[1]
SHA256 = re.compile(r'[0-9a-f]{64}\Z')
CACHE_KEY = re.compile(r'public-central-v[0-9]+-[A-Za-z0-9]+-[A-Za-z0-9]+-[0-9]+-[0-9]+\Z')
PAIR_FIELDS = {'first_generation_transport', 'first_generation_elapsed_seconds'}
REUSE_FIELDS = PAIR_FIELDS | {'cache_reuse_verification', 'cache_reuse_mode', 'cache_restored_key'}


def read_manifest(path):
    fields, artifacts = {}, {}
    for line in path.read_text(encoding='utf-8').splitlines():
        key, sep, value = line.partition('=')
        if not sep or not re.fullmatch(r'[a-zA-Z0-9_-]+', key) or not value:
            raise ValueError(f'invalid manifest record: {key}')
        if key == 'artifact_sha256':
            digest, space, name = value.partition(' ')
            if not space or not SHA256.fullmatch(digest) or not name or name in artifacts:
                raise ValueError('invalid or duplicate manifest artifact')
            artifacts[name] = digest
        else:
            if key in fields:
                raise ValueError(f'duplicate manifest field: {key}')
            fields[key] = value
    return fields, artifacts


def json_field(fields, key):
    return json.loads(fields[key], object_pairs_hook=unique_keys)


def validate_transport(artifacts, metrics):
    verify_transfers(artifacts, metrics)
    required = ('artifact_hits', 'artifact_misses', 'upstream_artifact_bytes',
                'corrupt_entries', 'unique_artifacts_downloaded',
                'repeated_completed_artifact_downloads', 'max_completed_downloads_per_artifact')
    for key in required:
        if type(metrics.get(key)) is not int or metrics[key] < 0:
            raise ValueError(f'invalid transport counter: {key}')
    if (metrics['repeated_completed_artifact_downloads'] != 0
            or metrics['max_completed_downloads_per_artifact'] != int(metrics['artifact_misses'] > 0)
            or metrics['artifact_misses'] != metrics['unique_artifacts_downloaded']
            or metrics['artifact_hits'] + metrics['artifact_misses'] < metrics['completed_artifact_responses']):
        raise ValueError('inconsistent transport counters or repeated downloads')
    if metrics['artifact_misses'] and not metrics['upstream_artifact_bytes']:
        raise ValueError('inconsistent upstream artifact byte count')


def validate_warm(warm):
    if warm['artifact_hits'] <= 0 or warm['completed_artifact_responses'] <= 0:
        raise ValueError('warm generation did not serve artifacts from the cache')
    for key in ('artifact_misses', 'upstream_artifact_bytes', 'corrupt_entries',
                'repeated_completed_artifact_downloads', 'unique_artifacts_downloaded'):
        if warm[key] != 0:
            raise ValueError(f'unexpected warm generation {key}: {warm[key]}')


def validate_reuse(initial, warm):
    validate_warm(warm)
    if initial['served_artifacts'] != warm['served_artifacts']:
        raise ValueError('warm generation changed the artifact transfer inventory')


def validate_restored_reuse(fields, warm):
    if not CACHE_KEY.fullmatch(fields.get('cache_restored_key', '')):
        raise ValueError('missing or invalid restored cache key')
    if not re.fullmatch(r'[1-9][0-9]*', fields.get('cache_restore_uncompressed_bytes', '')):
        raise ValueError('missing restored cache bytes')
    validate_warm(warm)


def verify_reuse_receipt(fields, artifacts, warm, required):
    if not required and not REUSE_FIELDS & fields.keys():
        return
    if fields.get('cache_reuse_verification') != 'PASS':
        raise ValueError('missing successful cache reuse receipt')
    mode = fields.get('cache_reuse_mode')
    if mode == 'restored-cache':
        if PAIR_FIELDS & fields.keys():
            raise ValueError('ambiguous cache reuse receipt')
        validate_restored_reuse(fields, warm)
    elif mode == 'two-generations':
        if 'cache_restored_key' in fields:
            raise ValueError('ambiguous cache reuse receipt')
        if not re.fullmatch(r'[0-9]+', fields.get('first_generation_elapsed_seconds', '')):
            raise ValueError('missing first generation duration')
        initial = json_field(fields, 'first_generation_transport')
        validate_transport(artifacts, initial)
        validate_reuse(initial, warm)
    else:
        raise ValueError('unknown cache reuse proof mode')


def verify_archive_checksum(archive):
    checksum = archive.with_name(archive.name + '.sha256').read_text(encoding='ascii').strip()
    expected = re.fullmatch(r'([0-9a-f]{64})  ' + re.escape(archive.name), checksum)
    with archive.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    if expected is None or expected[1] != actual:
        raise ValueError('invalid outgoing archive SHA-256 receipt')
    return actual


def verify_canonical_receipt(root, project, artifacts, receipt):
    contracts = selected_contracts(root, project)
    expected_count = verify_inventory(artifacts, contracts)
    reject_unrelated_managed_plugins(artifacts, contracts, project)
    bases = {name: {'source': oracle['source'], 'oracle_sha256': hashlib.sha256(
        (root / 'contracts' / name / 'requirements.json').read_bytes()).hexdigest()}
        for name, (_, oracle) in contracts.items()}
    if (receipt.get('bases') != bases or receipt.get('required_artifact_files') != expected_count
            or receipt.get('canonical_projection_verified') is not True
            or receipt.get('extracted_repository_offline_verified') is not True
            or receipt.get('source_scope') != 'pinned_export_not_live_private_checkout'):
        raise ValueError('canonical verification receipt does not match selected source contracts')


def verify_model_receipt(root, project, receipt):
    with tempfile.TemporaryDirectory() as temp:
        materialize(root, project, Path(temp))
        expected = json.loads((Path(temp) / 'model-provenance.json').read_text(encoding='utf-8'))
    if receipt != expected:
        raise ValueError('manifest model provenance does not match selected source models')


def verify_manifest(root, project, archive, commit, require_reuse=False):
    spec = project_sources(root, project)
    if archive.name != spec['archive']:
        raise ValueError('archive name does not match selected project')
    digest = verify_archive_checksum(archive)
    fields, declared = read_manifest(archive.with_name('manifest.txt'))
    if not re.fullmatch(r'[0-9a-f]{40}', commit) or fields.get('source_commit') != commit:
        raise ValueError('manifest source commit does not match expected source')
    if fields.get('bundle_archive_sha256') != digest or fields.get('bundle_project') != project:
        raise ValueError('manifest archive digest or project mismatch')
    mode = fields.get('resolution_generation_mode', 'full-resolution')
    recipe_enabled = spec.get('resolution_recipe') is True
    if mode not in ('full-resolution', 'restored-closure') or (mode == 'restored-closure' and not recipe_enabled):
        raise ValueError('invalid resolution generation mode')
    if 'resolution_recipe_written' in fields and (not recipe_enabled or mode != 'full-resolution' or fields['resolution_recipe_written'] != 'true'):
        raise ValueError('invalid resolution plan creation receipt')
    artifacts = artifact_inventory(archive)
    if (declared != artifacts or fields.get('resolution_inventory_sha256') != inventory_digest(artifacts)
            or fields.get('resolution_artifact_files') != str(len(artifacts))):
        raise ValueError('manifest inventory differs from outgoing archive')
    if not re.fullmatch(r'[0-9]+', fields.get('generation_elapsed_seconds', '')):
        raise ValueError('invalid generation duration')
    if fields.get('offline_extracted_bundle_verification') != 'PASS':
        raise ValueError('missing successful extracted consumer offline verification')
    verify_canonical_receipt(root, project, artifacts, json_field(fields, 'canonical_contract'))
    verify_model_receipt(root, project, json_field(fields, 'model_provenance'))
    warm = json_field(fields, 'resolution_transport')
    validate_transport(artifacts, warm)
    verify_reuse_receipt(fields, artifacts, warm, require_reuse)
    return fields


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project')
    parser.add_argument('archive', type=Path)
    parser.add_argument('commit')
    parser.add_argument('--require-reuse', action='store_true')
    args = parser.parse_args()
    verify_manifest(ROOT, args.project, args.archive, args.commit, args.require_reuse)
    print(f'Outgoing {args.project} manifest and archive: PASS')


if __name__ == '__main__':
    main()
