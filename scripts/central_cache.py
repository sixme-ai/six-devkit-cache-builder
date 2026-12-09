#!/usr/bin/env python3
"""Read-through transport cache for Maven Central; never resolves a Maven graph."""
import argparse
from collections import Counter
import hashlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import pathlib
import re
import shutil
import signal
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

CENTRAL = 'https://repo.maven.apache.org/maven2/'
SEGMENT = re.compile(r'[A-Za-z0-9_.+()-]+\Z')
CHECKSUMS = ('.sha1', '.sha256', '.sha512', '.md5')
CHUNK = 1024 * 1024
UPSTREAM_ATTEMPTS = 4
MAX_RETRY_DELAY = 60
RETRYABLE_HTTP = frozenset({429, 500, 502, 503, 504})


def artifact_path(request):
    url = urllib.parse.urlsplit(request)
    if url.scheme or url.netloc or url.query or url.fragment:
        raise ValueError('only Maven Central paths are accepted')
    if not url.path.startswith('/maven2/'):
        raise ValueError('invalid Maven Central path')
    parts = urllib.parse.unquote(url.path[8:], errors='strict').split('/')
    if any(not SEGMENT.fullmatch(part) or part in ('.', '..') for part in parts):
        raise ValueError('invalid Maven Central path segment')
    if parts[:2] == ['ai', 'sixme'] or parts[:3] == ['dev', 'offline', 'cache']:
        raise PermissionError('private or synthetic coordinates are not distributable')
    if any('SNAPSHOT' in part.upper() for part in parts):
        raise PermissionError('snapshot coordinates are not allowed')
    relative = '/'.join(parts)
    name = parts[-1]
    checksum = next((suffix for suffix in CHECKSUMS if name.endswith(suffix)), '')
    if checksum:
        name = name[:-len(checksum)]
    if name == 'maven-metadata.xml' and len(parts) >= 2:
        return relative, 'metadata'
    prefix = parts[-3] + '-' + parts[-2] if len(parts) >= 4 else ''
    tail = name[len(prefix):] if prefix and name.startswith(prefix) else ''
    if not re.fullmatch(r'(?:\.[A-Za-z0-9_.+()-]+|-[A-Za-z0-9_.+()-]+\.[A-Za-z0-9_.+()-]+)', tail):
        raise ValueError('not an immutable Maven release artifact')
    return relative, 'checksum' if checksum else 'artifact'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def digest_file(path):
    sha256 = hashlib.sha256()
    sha1 = hashlib.sha1()
    count = 0
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b''):
            sha256.update(chunk)
            sha1.update(chunk)
            count += len(chunk)
    return {'size': count, 'sha256': sha256.hexdigest(), 'sha1': sha1.hexdigest()}


def parse_sha1(raw):
    text = raw.decode('ascii').strip()
    if not re.fullmatch(r'[a-fA-F0-9]{40}(?:\s+[^\r\n]+)?', text):
        raise ValueError('invalid upstream SHA-1 checksum')
    return text[:40].lower()


def retry_delay(header, attempt):
    """Use bounded exponential backoff, respecting a valid Retry-After."""
    fallback = 2 ** (attempt + 1)
    if header is None:
        return fallback
    if header.isascii() and header.isdecimal():
        try:
            return max(fallback, int(header))
        except ValueError:
            return MAX_RETRY_DELAY + 1
    try:
        retry_at = parsedate_to_datetime(header)
        if retry_at.tzinfo is None:
            return fallback
        return max(fallback, (retry_at - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return fallback


class CentralCache:
    def __init__(self, root):
        self.entries = root / 'entries'
        if self.entries.is_symlink():
            raise ValueError('cache entries must not be a symlink')
        self.entries.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.path_locks = {}
        self.stats = Counter()
        self.completed_downloads = Counter()
        self.served_artifacts = {}
        self.opener = urllib.request.build_opener(NoRedirect())

    def record(self, **counts):
        with self.lock:
            self.stats.update(counts)

    def snapshot(self):
        with self.lock:
            return {**self.stats,
                    **{key: self.stats[key] for key in (
                        'artifact_hits', 'artifact_misses', 'upstream_artifact_bytes',
                        'corrupt_entries', 'completed_artifact_responses')},
                    'served_artifacts': dict(self.served_artifacts),
                    'unique_artifacts_downloaded': len(self.completed_downloads),
                    'repeated_completed_artifact_downloads': sum(
                        n - 1 for n in self.completed_downloads.values()),
                    'max_completed_downloads_per_artifact': max(
                        self.completed_downloads.values(), default=0)}

    def record_served(self, relative, digest):
        with self.lock:
            if self.served_artifacts.setdefault(relative, digest) != digest:
                self.stats['conflicting_artifact_responses'] += 1
            self.stats['completed_artifact_responses'] += 1

    def path_lock(self, relative):
        with self.lock:
            return self.path_locks.setdefault(relative, threading.Lock())

    def entry_path(self, relative):
        return self.entries / hashlib.sha256(relative.encode('utf-8')).hexdigest()

    def discard(self, path):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        self.record(corrupt_entries=1)

    def verified_entry(self, relative):
        path = self.entry_path(relative)
        if not path.exists() and not path.is_symlink():
            return None
        try:
            if path.is_symlink() or not path.is_dir():
                raise ValueError('invalid cache entry')
            data = path / 'data'
            metadata = path / 'metadata.json'
            if (data.is_symlink() or metadata.is_symlink()
                    or not data.is_file() or not metadata.is_file()):
                raise ValueError('invalid cache entry files')
            saved = json.loads(metadata.read_text(encoding='utf-8'))
            actual = digest_file(data)
            if (not actual['size'] or saved['path'] != relative
                    or any(saved[k] != v for k, v in actual.items())):
                raise ValueError('cache integrity mismatch')
            if parse_sha1(saved['upstream_sha1'].encode('ascii')) != actual['sha1']:
                raise ValueError('upstream checksum mismatch')
            return path, saved
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.discard(path)
            return None

    def upstream(self, relative, method='GET'):
        url = CENTRAL + urllib.parse.quote(relative, safe='/.-_+()')
        request = urllib.request.Request(url, method=method,
                                         headers={'User-Agent': 'Six-Public-Maven-Cache/1'})
        for attempt in range(UPSTREAM_ATTEMPTS):
            self.record(upstream_requests=1)
            try:
                return self.opener.open(request, timeout=90)
            except urllib.error.HTTPError as error:
                if error.code not in RETRYABLE_HTTP or attempt == UPSTREAM_ATTEMPTS - 1:
                    raise
                delay = retry_delay(error.headers.get('Retry-After'), attempt)
                if delay > MAX_RETRY_DELAY:
                    # Respect the server's cooldown; fail instead of retrying early.
                    raise
                self.record(upstream_retries=1)
                error.close()
                time.sleep(delay)

    def fetch_checksum(self, relative):
        self.record(upstream_checksum_requests=1)
        with self.upstream(relative + '.sha1') as response:
            raw = response.read(4097)
        if len(raw) > 4096:
            raise ValueError('oversized upstream SHA-1 checksum')
        parse_sha1(raw)
        self.record(upstream_checksum_bytes=len(raw))
        return raw

    def download_entry(self, relative):
        path = self.entry_path(relative)
        with tempfile.TemporaryDirectory(prefix='.part-', dir=self.entries) as temp:
            stage = pathlib.Path(temp) / 'entry'
            stage.mkdir()
            self.record(upstream_artifact_requests=1)
            with self.upstream(relative) as response, (stage / 'data').open('wb') as output:
                declared_size = response.headers.get('Content-Length')
                for chunk in iter(lambda: response.read(CHUNK), b''):
                    self.record(upstream_artifact_bytes=len(chunk))
                    output.write(chunk)
            actual = digest_file(stage / 'data')
            if not actual['size']:
                raise ValueError('empty artifact transfer')
            if declared_size is not None and actual['size'] != int(declared_size):
                raise ValueError('incomplete artifact transfer')
            raw_checksum = self.fetch_checksum(relative)
            if parse_sha1(raw_checksum) != actual['sha1']:
                raise ValueError('Maven Central artifact checksum mismatch')
            metadata = {'path': relative, **actual, 'upstream_sha1': raw_checksum.decode('ascii')}
            (stage / 'metadata.json').write_text(json.dumps(metadata), encoding='utf-8')
            stage.rename(path)
        with self.lock:
            self.completed_downloads[relative] += 1
            self.stats.update(artifact_misses=1)
        return path, metadata

    def artifact(self, relative, head=False):
        with self.path_lock(relative):
            entry = self.verified_entry(relative)
            if entry is not None:
                if not head:
                    self.record(artifact_hits=1)
                return entry
            if head:
                return None
            return self.download_entry(relative)

    def cached_checksum(self, relative):
        if not relative.endswith('.sha1'):
            return None
        artifact = relative[:-5]
        with self.path_lock(artifact):
            entry = self.verified_entry(artifact)
            if entry is None:
                return None
            self.record(checksum_hits=1)
            return entry[1]['upstream_sha1'].encode('ascii')


class CacheHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Maven logs requested coordinates; cache metrics record the transport separately.
        return

    def do_HEAD(self):
        self.serve_request(head=True)

    def do_GET(self):
        self.serve_request(head=False)

    def respond(self, size, head, stream, hash_artifact=False):
        self.send_response(200)
        if size is not None:
            self.send_header('Content-Length', str(size))
        self.send_header('Content-Type', 'application/octet-stream')
        self.end_headers()
        if head:
            return None
        if not hash_artifact:
            shutil.copyfileobj(stream, self.wfile, CHUNK)
            return None
        digest = hashlib.sha256()
        count = 0
        for chunk in iter(lambda: stream.read(CHUNK), b''):
            self.wfile.write(chunk)
            digest.update(chunk)
            count += len(chunk)
        if count != size:
            raise ValueError('served artifact size changed')
        return digest.hexdigest()

    def serve_request(self, head):
        try:
            relative, kind = artifact_path(self.path)
            self.serve_path(relative, kind, head)
        except PermissionError:
            self.send_error(403)
        except urllib.error.HTTPError as error:
            self.server.cache.record(upstream_http_errors=1)
            self.send_error(error.code if error.code in (404, 429, 500, 502, 503, 504) else 502)
        except (BrokenPipeError, ConnectionResetError):
            self.server.cache.record(disconnected_clients=1)
        except (OSError, ValueError) as error:
            self.server.cache.record(transport_errors=1)
            print(f'Central cache error: {error}', flush=True)
            self.send_error(502)

    def serve_path(self, relative, kind, head):
        import io
        cache = self.server.cache
        if kind == 'artifact':
            entry = cache.artifact(relative, head)
            if entry is not None:
                path, info = entry
                with (path / 'data').open('rb') as stream:
                    digest = self.respond(info['size'], head, stream, hash_artifact=True)
                if digest is not None:
                    cache.record_served(relative, digest)
                    if digest != info['sha256']:
                        cache.record(conflicting_artifact_responses=1)
                return
        elif kind == 'checksum':
            raw = cache.cached_checksum(relative)
            if raw is not None:
                self.respond(len(raw), head, io.BytesIO(raw))
                return
        # Mutable metadata is always revalidated by Maven against the actual upstream.
        cache.record(**{f'upstream_{kind}_requests': 1})
        with cache.upstream(relative, 'HEAD' if head else 'GET') as response:
            size = response.headers.get('Content-Length')
            self.respond(size, head, response)
            if not head and size is not None:
                cache.record(**{f'upstream_{kind}_bytes': int(size)})


def stop_server(signum, frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cache', type=pathlib.Path)
    parser.add_argument('ready', type=pathlib.Path)
    parser.add_argument('metrics', type=pathlib.Path)
    args = parser.parse_args()
    cache = CentralCache(args.cache)
    server = ThreadingHTTPServer(('127.0.0.1', 0), CacheHandler)
    server.cache = cache
    # Complete in-flight receipts before saving the final transport evidence.
    server.daemon_threads = False
    signal.signal(signal.SIGTERM, stop_server)
    args.ready.write_text(str(server.server_port), encoding='ascii')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        args.metrics.write_text(json.dumps(cache.snapshot(), sort_keys=True) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
