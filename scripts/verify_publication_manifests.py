"""Verify explicit publication manifests against local Git blobs, never worktree bytes.

Run from the repository: python scripts/verify_publication_manifests.py --ref HEAD
    --manifest experiments/results/<archive>/PUBLICATION_MANIFEST.json
Repeat --manifest for multiple archives. No history scan, fetch, filters or writes.
Budgets per invocation: 100 artifact records, 16 MiB per blob, 64 MiB total
blob bytes (including manifests); declared artifact sizes share the same budget.
Exit 0 means every requested record matched. Output contains metadata only.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys


MAX_FILES = 100
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
GIT_TIMEOUT_SECONDS = 10
HEX40 = re.compile(r'[0-9a-fA-F]{40}\Z')
HEX64 = re.compile(r'[0-9a-f]{64}\Z')


class VerificationError(Exception):
    def __init__(self, code, **metadata):
        self.error = dict(code=code, **metadata)


def safe_path(value):
    if (not isinstance(value, str) or not value or value.startswith('/')
            or '\\' in value or re.match(r'^[A-Za-z]:', value)
            or any(part in {'', '.', '..'} for part in value.split('/'))
            or any(ord(character) < 32 or ord(character) == 127
                   or 0xD800 <= ord(character) <= 0xDFFF for character in value)):
        raise VerificationError('invalid_path')
    return value


def git(*arguments, allow_config_miss=False):
    environment = dict(os.environ, GIT_NO_LAZY_FETCH='1', GIT_TERMINAL_PROMPT='0',
                       GIT_NO_REPLACE_OBJECTS='1', GIT_OPTIONAL_LOCKS='0', GIT_LITERAL_PATHSPECS='1')
    try:
        result = subprocess.run(['git', '-c', 'protocol.allow=never', *arguments],
                                capture_output=True, timeout=GIT_TIMEOUT_SECONDS, env=environment)
    except (OSError, subprocess.SubprocessError) as error:
        raise VerificationError('git_unavailable') from error
    if result.returncode and not (allow_config_miss and result.returncode == 1):
        # Git stderr may contain private remote URLs; never forward it.
        raise VerificationError('git_object_unavailable')
    return result


def resolve_tree(ref):
    if ref != 'HEAD' and not HEX40.fullmatch(ref):
        raise VerificationError('invalid_ref')
    config = git('config', '--get-regexp', r'^(extensions\.partialclone|remote\..*\.promisor)$',
                 allow_config_miss=True)
    # Older Git versions can ignore GIT_NO_LAZY_FETCH. Refuse any promisor
    # configuration, including false-valued entries, before touching objects.
    if config.returncode == 0:
        raise VerificationError('partial_clone_forbidden')
    tree = git('rev-parse', '--verify', ref + '^{tree}').stdout.strip()
    if not HEX40.fullmatch(tree.decode('ascii', errors='replace')):
        raise VerificationError('invalid_tree')
    return tree.decode('ascii')


def blob_info(tree, path):
    output = git('ls-tree', '--full-tree', '--long', '-z', tree, '--', path).stdout
    entries = output.split(b'\0')
    matches = []
    for entry in entries:
        if entry:
            metadata, separator, name = entry.partition(b'\t')
            if separator and name == path.encode('utf-8'):
                matches.append(metadata.split())
    if not matches:
        raise VerificationError('missing_path', path=path)
    if len(matches) != 1 or len(matches[0]) != 4:
        raise VerificationError('invalid_git_entry', path=path)
    mode, kind, oid, size = matches[0]
    if mode not in {b'100644', b'100755'} or kind != b'blob':
        raise VerificationError('not_regular_blob', path=path)
    if not HEX40.fullmatch(oid.decode('ascii', errors='replace')) or not size.isdigit():
        raise VerificationError('invalid_git_entry', path=path)
    size = int(size)
    if size > MAX_FILE_BYTES:
        raise VerificationError('budget_exceeded', budget='single_blob_bytes', path=path)
    return oid.decode('ascii'), size


def read_blob(info):
    oid, size = info
    data = git('cat-file', 'blob', oid).stdout
    if len(data) != size:
        raise VerificationError('invalid_git_blob_size')
    return data


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise VerificationError('duplicate_json_key')
        result[key] = value
    return result


def invalid_constant(_value):
    raise VerificationError('invalid_json')


def manifest_records(data):
    try:
        manifest = json.loads(data.decode('utf-8'), object_pairs_hook=unique_keys,
                              parse_constant=invalid_constant)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise VerificationError('invalid_json') from error
    if not isinstance(manifest, dict) or not isinstance(manifest.get('files'), list) or not manifest['files']:
        raise VerificationError('invalid_manifest')
    records = manifest['files']
    if len(records) > MAX_FILES:
        raise VerificationError('budget_exceeded', budget='artifact_count')
    seen = set()
    for item in records:
        if not isinstance(item, dict) or not {'name', 'bytes', 'sha256'} <= item.keys():
            raise VerificationError('invalid_record')
        name = safe_path(item['name'])
        if name in seen:
            raise VerificationError('duplicate_file', path=name)
        seen.add(name)
        if (type(item['bytes']) is not int or item['bytes'] < 0
                or not isinstance(item['sha256'], str) or not HEX64.fullmatch(item['sha256'])):
            raise VerificationError('invalid_record', path=name)
        if item['bytes'] > MAX_FILE_BYTES:
            raise VerificationError('budget_exceeded', budget='single_blob_bytes', path=name)
    return records


def verify(ref, paths):
    result = dict(ok=False, checked_files=0, errors=[])
    try:
        if not paths or len(paths) > MAX_FILES:
            raise VerificationError('budget_exceeded', budget='manifest_count')
        for path in paths:
            safe_path(path)
        if len(set(paths)) != len(paths):
            raise VerificationError('duplicate_manifest')
        tree = resolve_tree(ref)
        result['ref'] = ref
        result['tree'] = tree
        plans = []
        actual_total = declared_total = artifact_count = 0
        for path in paths:
            info = blob_info(tree, path)
            actual_total += info[1]
            declared_total += info[1]
            if max(actual_total, declared_total) > MAX_TOTAL_BYTES:
                raise VerificationError('budget_exceeded', budget='total_blob_bytes')
            records = manifest_records(read_blob(info))
            artifact_count += len(records)
            declared_total += sum(item['bytes'] for item in records)
            if artifact_count > MAX_FILES:
                raise VerificationError('budget_exceeded', budget='artifact_count')
            if declared_total > MAX_TOTAL_BYTES:
                raise VerificationError('budget_exceeded', budget='total_blob_bytes')
            parent = path.rpartition('/')[0]
            plans.extend((path, parent + '/' + item['name'] if parent else item['name'], item)
                         for item in records)
        for manifest, path, item in plans:
            try:
                info = blob_info(tree, path)
                actual_total += info[1]
                if actual_total > MAX_TOTAL_BYTES:
                    raise VerificationError('budget_exceeded', budget='total_blob_bytes')
                data = read_blob(info)
                sha = hashlib.sha256(data).hexdigest()
                result['checked_files'] += 1
                for field, actual in [('bytes', len(data)), ('sha256', sha)]:
                    if item[field] != actual:
                        result['errors'].append(dict(code=field + '_mismatch', manifest=manifest,
                                                     path=path, expected=item[field], actual=actual))
            except VerificationError as error:
                result['errors'].append(dict(manifest=manifest, **error.error))
                if error.error['code'] == 'budget_exceeded':
                    break
    except VerificationError as error:
        result['errors'].append(error.error)
    result['ok'] = not result['errors']
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise VerificationError('invalid_arguments')


def main(argv=None):
    parser = Parser(description=__doc__)
    parser.add_argument('--ref', default='HEAD', help='HEAD or a full 40-hex commit/tree ID')
    parser.add_argument('--manifest', action='append', required=True,
                        help='Repository-relative manifest path; repeat for multiple archives')
    try:
        args = parser.parse_args(argv)
        result = verify(args.ref, args.manifest)
    except VerificationError as error:
        result = dict(ok=False, checked_files=0, errors=[error.error])
    print(json.dumps(result, separators=(',', ':')))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
