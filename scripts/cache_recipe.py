#!/usr/bin/env python3
"""Source-bound public resolution plan: no cached archive or synthetic artifact."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import subprocess
import tarfile
import tempfile
import urllib.parse
import urllib.request

from bundle_inventory import (artifact_inventory, checksum_suffix, file_kind,
                              inventory_digest, member_path, verify_transfers)
from central_cache import CHUNK, NoRedirect
from compose_models import project_sources, unique_keys
from shared_contracts import (reject_unrelated_managed_plugins, selected_contracts,
                              verify_inventory)
from validate_bundle import json_field, read_manifest

ROOT = Path(__file__).resolve().parents[1]
SHA = re.compile(r'[0-9a-f]{64}\Z')
COMMIT = re.compile(r'[0-9a-f]{40}\Z')
MAX_PLAN_BYTES = 8 * 1024 * 1024
MAX_AUX_BYTES = 64 * 1024


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def validate_identity(project, commit):
    if project_sources(ROOT, project).get('resolution_recipe') is not True or not COMMIT.fullmatch(commit):
        raise ValueError('unsupported resolution plan identity')


def runtime_identity():
    # Profile activation can depend on the real JDK, OS and runner image.
    # Maven distribution and selected models are pinned by the source commit.
    java = subprocess.check_output(['java', '-version'], stderr=subprocess.STDOUT,
                                   text=True).strip()
    return {'java': java, 'system': platform.system(), 'arch': platform.machine(),
            'kernel': platform.release(), 'image_os': os.environ.get('ImageOS', ''),
            'image_version': os.environ.get('ImageVersion', '')}


def validate_plan(plan, project, commit, runtime=None):
    validate_identity(project, commit)
    if runtime is None:
        runtime = runtime_identity()
    if (set(plan) != {'schema', 'project', 'source_commit', 'runtime', 'inventory_sha256', 'files'}
            or type(plan['schema']) is not int or plan['schema'] != 1
            or plan['project'] != project or plan['source_commit'] != commit
            or plan['runtime'] != runtime
            or not isinstance(plan['files'], dict) or not plan['files']):
        raise ValueError('invalid resolution plan identity')
    files, inventory = {}, {}
    for relative, record in plan['files'].items():
        if member_path('maven-repository/' + relative) != relative:
            raise ValueError('invalid resolution plan path')
        if not isinstance(record, dict) or not SHA.fullmatch(record.get('sha256', '')):
            raise ValueError('invalid resolution plan digest')
        kind = file_kind(relative)
        digest = record['sha256']
        if kind == 'artifact':
            if set(record) != {'sha256'}:
                raise ValueError('artifact bytes must come from the transport cache')
            data = None
        else:
            if set(record) != {'sha256', 'data'}:
                raise ValueError('missing resolution plan auxiliary bytes')
            if PurePosixPath(relative).name.startswith('maven-metadata'):
                raise ValueError('mutable Maven metadata cannot be replayed')
            data = base64.b64decode(record['data'], validate=True)
            if not data or len(data) > MAX_AUX_BYTES or sha256(data) != digest:
                raise ValueError('invalid resolution plan auxiliary bytes')
        if kind != 'metadata':
            inventory[relative] = digest
        files[relative] = (digest, data)
    for relative in files:
        if any(p.as_posix() in files for p in PurePosixPath(relative).parents):
            raise ValueError('resolution plan file/directory collision')
        if file_kind(relative) == 'checksum':
            target = relative.removesuffix(checksum_suffix(relative))
            if target not in files or file_kind(target) != 'artifact':
                raise ValueError('resolution plan checksum lacks artifact')
    if plan['inventory_sha256'] != inventory_digest(inventory):
        raise ValueError('resolution plan inventory digest mismatch')
    contracts = selected_contracts(ROOT, project)
    verify_inventory(inventory, contracts)
    reject_unrelated_managed_plugins(inventory, contracts, project)
    return files


def read_plan(path, project, commit):
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError('resolution plan is not a regular file')
    if path.stat().st_size > MAX_PLAN_BYTES:
        raise ValueError('oversized resolution plan')
    with path.open(encoding='utf-8') as stream:
        plan = json.load(stream, object_pairs_hook=unique_keys)
    return validate_plan(plan, project, commit)


def fetch_artifact(base_url, relative, target, expected):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    url = base_url + '/' + urllib.parse.quote(relative, safe='/.-_')
    digest = hashlib.sha256()
    count = 0
    with opener.open(url, timeout=120) as response, target.open('xb') as output:
        for chunk in iter(lambda: response.read(CHUNK), b''):
            output.write(chunk)
            digest.update(chunk)
            count += len(chunk)
    if not count or digest.hexdigest() != expected:
        raise ValueError(f'restored artifact digest mismatch: {relative}')


def materialize(files, repository, base_url):
    url = urllib.parse.urlsplit(base_url)
    if (url.scheme != 'http' or url.hostname != '127.0.0.1' or url.port is None
            or url.username is not None or url.password is not None
            or url.path != '/maven2' or url.query or url.fragment):
        raise ValueError('resolution plan requires the current loopback transport')
    if repository.is_symlink() or not repository.is_dir() or any(repository.iterdir()):
        raise ValueError('resolution plan requires a fresh repository')
    pending = []
    with ThreadPoolExecutor(max_workers=8) as executor:
        for relative, (digest, data) in sorted(files.items()):
            target = repository / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if data is None:
                pending.append(executor.submit(fetch_artifact, base_url, relative, target, digest))
            else:
                with target.open('xb') as output:
                    output.write(data)
        for future in pending:
            future.result()
    print(f'Restored source-bound resolution plan: {len(pending)} real artifact transfers', flush=True)


def capture(path, archive, project, commit):
    validate_identity(project, commit)
    fields, declared = read_manifest(archive.with_name('manifest.txt'))
    if fields['bundle_project'] != project or fields['source_commit'] != commit:
        raise ValueError('validated bundle identity mismatch')
    metrics = json_field(fields, 'resolution_transport')
    metadata_requests = metrics.get('upstream_metadata_requests', 0)
    if type(metadata_requests) is not int or metadata_requests != 0:
        print('Resolution plan not cached: remote mutable metadata was requested', flush=True)
        return False
    inventory = artifact_inventory(archive)
    if inventory != declared or fields['resolution_inventory_sha256'] != inventory_digest(inventory):
        raise ValueError('validated bundle inventory mismatch')
    verify_transfers(inventory, metrics)
    files = {}
    with tarfile.open(archive, 'r:gz') as bundle:
        for entry in bundle:
            relative = member_path(entry.name)
            if entry.isdir():
                continue
            kind = file_kind(relative)
            if PurePosixPath(relative).name.startswith('maven-metadata'):
                print('Resolution plan not cached: archive contains mutable Maven metadata', flush=True)
                return False
            if kind == 'artifact':
                files[relative] = {'sha256': inventory[relative]}
                continue
            if entry.size > MAX_AUX_BYTES:
                print('Resolution plan not cached: oversized auxiliary file', flush=True)
                return False
            with bundle.extractfile(entry) as stream:
                data = stream.read()
            files[relative] = {'sha256': sha256(data),
                               'data': base64.b64encode(data).decode('ascii')}
    runtime = runtime_identity()
    plan = {'schema': 1, 'project': project, 'source_commit': commit, 'runtime': runtime,
            'inventory_sha256': inventory_digest(inventory), 'files': files}
    validate_plan(plan, project, commit, runtime)
    encoded = json.dumps(plan, sort_keys=True, separators=(',', ':')).encode('utf-8') + b'\n'
    if len(encoded) > MAX_PLAN_BYTES:
        print('Resolution plan not cached: oversized plan', flush=True)
        return False
    if path.parent.is_symlink():
        raise ValueError('resolution plan directory must not be a symlink')
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.plan-', delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(encoded)
            stream.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    print(f'Saved source-bound resolution plan: {len(encoded)} bytes', flush=True)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('restore', 'capture'))
    parser.add_argument('plan', type=Path)
    parser.add_argument('project')
    parser.add_argument('commit')
    parser.add_argument('target', type=Path)
    parser.add_argument('--base-url')
    args = parser.parse_args()
    if args.action == 'capture':
        return 0 if capture(args.plan, args.target, args.project, args.commit) else 3
    try:
        files = read_plan(args.plan, args.project, args.commit)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f'Resolution plan unavailable; resolve normally: {error}', flush=True)
        return 3
    # Once a transfer starts, errors are fatal. Never hide a partial materialization
    # by resetting the transport receipt or publishing a different inventory.
    materialize(files, args.target, args.base_url)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
