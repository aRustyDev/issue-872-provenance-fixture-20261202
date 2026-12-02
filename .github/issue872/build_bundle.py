#!/usr/bin/env python3
"""Build a deterministic synthetic Lambda ZIP bound to a verified Git commit.

No file from the candidate checkout is imported, executed, or placed in the
bundle. The source commit is an input identity, not proof of an eligible PR or
merge; the owner must verify that identity independently before staging.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import zipfile


class FixtureError(ValueError):
    pass


def build(checkout, expected_sha, mode, notes_path, output_dir):
    if (mode not in ('candidate', 'squash') or not isinstance(expected_sha, str)
            or not re.fullmatch(r'[0-9a-f]{40}', expected_sha)):
        raise FixtureError('Invalid reviewed source identity')
    checkout = Path(checkout)
    output_dir = Path(output_dir)
    if (not checkout.is_absolute() or not output_dir.is_absolute()
            or not checkout.is_dir() or not output_dir.is_dir()):
        raise FixtureError('Absolute checkout and existing output directory required')
    try:
        actual = subprocess.run(
            ['git', '-C', str(checkout), 'rev-parse', '--verify', 'HEAD^{commit}'],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10,
            env={'PATH': os.defpath, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                 'GIT_TERMINAL_PROMPT': '0'},
        ).stdout.decode('ascii').strip()
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise FixtureError('Cannot establish checked-out commit') from exc
    if actual != expected_sha:
        raise FixtureError('Checkout does not match the requested source')
    # This is a trusted reviewed notes input, not candidate-controlled code.
    notes = Path(notes_path)
    if not notes.is_absolute() or not hasattr(os, 'O_NOFOLLOW') or not hasattr(os, 'O_NONBLOCK'):
        raise FixtureError('Reviewed release notes are unavailable')
    try:
        fd = os.open(notes, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= 65536:
                raise FixtureError('Invalid release notes')
            notes_bytes = os.read(fd, 65537)
            after = os.fstat(fd)
            identity = lambda item: (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns)
            if len(notes_bytes) != before.st_size or identity(before) != identity(after):
                raise FixtureError('Release notes changed during read')
            try:
                notes_bytes.decode('utf-8')
            except UnicodeDecodeError as exc:
                raise FixtureError('Release notes must be UTF-8') from exc
        finally:
            os.close(fd)
    except OSError as exc:
        raise FixtureError('Reviewed release notes are unavailable') from exc
    handler = ('def handler(event, context):\n'
               '    return {"source_sha": "' + expected_sha + '"}\n').encode('ascii')
    archive = output_dir / 'lambda.zip'
    manifest = output_dir / 'build-manifest.json'
    notes_copy = output_dir / 'release-notes.txt'
    if any(path.exists() or path.is_symlink() for path in (archive, manifest, notes_copy)):
        raise FixtureError('Output already exists')
    archive_created = False
    manifest_created = False
    notes_created = False
    try:
        # Exclusive creation avoids silently replacing an existing artifact.
        with archive.open('xb') as stream:
            archive_created = True
            with zipfile.ZipFile(stream, 'w') as bundle:
                entry = zipfile.ZipInfo('index.py', date_time=(1980, 1, 1, 0, 0, 0))
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                entry.compress_type = zipfile.ZIP_DEFLATED
                bundle.writestr(entry, handler)
        payload = archive.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        inventory = [{'name': 'lambda.zip', 'size': len(payload), 'sha256': digest}]
        canonical_inventory = json.dumps(inventory, ensure_ascii=True, sort_keys=True,
                                         separators=(',', ':')).encode('utf-8')
        data = {
            'schema': 'issue872-synthetic-bundle/v1', 'mode': mode,
            'source_sha': expected_sha, 'bundle_path': 'lambda.zip',
            'bundle_sha256': digest, 'release_notes_digest': 'sha256:' + hashlib.sha256(notes_bytes).hexdigest(),
            'asset_inventory': inventory,
            'inventory_digest': 'sha256:' + hashlib.sha256(canonical_inventory).hexdigest(),
        }
        with notes_copy.open('xb') as stream:
            notes_created = True
            stream.write(notes_bytes)
        with manifest.open('x', encoding='utf-8') as stream:
            manifest_created = True
            json.dump(data, stream, sort_keys=True, separators=(',', ':'))
            stream.write('\n')
        return data
    except Exception:
        # An interrupted build does not return an apparently complete manifest.
        if archive_created:
            archive.unlink(missing_ok=True)
        if manifest_created:
            manifest.unlink(missing_ok=True)
        if notes_created:
            notes_copy.unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkout', required=True)
    parser.add_argument('--source-sha', required=True)
    parser.add_argument('--mode', choices=('candidate', 'squash'), required=True)
    parser.add_argument('--release-notes', required=True)
    parser.add_argument('--output-dir', required=True)
    args = parser.parse_args()
    try:
        result = build(args.checkout, args.source_sha, args.mode, args.release_notes, args.output_dir)
    except Exception:
        parser.exit(1, 'Synthetic bundle failed closed\n')
    print(json.dumps(result, sort_keys=True, separators=(',', ':')))


if __name__ == '__main__':
    main()
