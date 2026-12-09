#!/usr/bin/env python3
"""Download published release assets over public HTTPS without a GitHub token."""
import argparse
import concurrent.futures
import datetime
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def download(asset, directory):
    name = asset['name']
    target = directory / name
    partial = directory / (name + '.partial')
    for attempt in range(1, 4):
        try:
            request = urllib.request.Request(asset['url'], headers={'User-Agent': 'Ymer-published-release-verification'})
            # No Authorization header: this tests the public release URL itself.
            digest, size = hashlib.sha256(), 0
            with urllib.request.urlopen(request, timeout=90) as response, partial.open('wb') as out:
                if response.status != 200 or urllib.parse.urlsplit(response.geturl()).scheme != 'https':
                    raise ValueError('Expected an HTTPS 200 download response')
                host = urllib.parse.urlsplit(response.geturl()).hostname
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    if size > asset['size']:
                        raise ValueError('Downloaded payload exceeded expected size')
                    out.write(chunk)
                    digest.update(chunk)
            actual = digest.hexdigest()
            if size != asset['size'] or actual != asset['sha256']:
                raise ValueError('Downloaded size or SHA-256 did not match pinned release evidence')
            partial.replace(target)
            record = {**asset, 'http_status': 200, 'downloaded_size': size, 'downloaded_sha256': actual,
                      'final_host': host, 'attempts': attempt, 'status': 'passed', 'authenticated': False}
            print(f'PASS {name}: HTTPS 200, {size} bytes, SHA-256 {actual}', flush=True)
            return record
        except (OSError, ValueError, urllib.error.URLError) as error:
            partial.unlink(missing_ok=True)
            code = getattr(error, 'code', None)
            print(f'Retry {attempt}/3 {name}: {type(error).__name__}' + (f' HTTP {code}' if code else ''), flush=True)
            if attempt == 3:
                return {**asset, 'status': 'failed', 'error_type': type(error).__name__, 'http_error': code,
                        'authenticated': False}
            time.sleep(attempt * 5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixture', type=Path, default=Path('scripts/release-checks/expected-rc3.json'))
    parser.add_argument('--directory', type=Path, default=Path('dist'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--files', nargs='+', help='Optional exact subset; otherwise verify every public asset')
    args = parser.parse_args()
    fixture = json.loads(args.fixture.read_text())
    assert fixture['repo'] == 'MKlolbullen/Ymer' and fixture['tag'] == 'v1.0.0-rc.3'
    assets = fixture['assets']
    assert len(assets) == 29 and len({a['name'] for a in assets}) == 29
    prefix = f"https://github.com/{fixture['repo']}/releases/download/{fixture['tag']}/"
    for asset in assets:
        assert Path(asset['name']).name == asset['name'] and '/' not in asset['name'] and '\\' not in asset['name']
        assert asset['name'] not in {'.', '..'} and not asset['name'].endswith('.partial')
        assert re.fullmatch(r'[0-9a-f]{64}', asset['sha256']) and isinstance(asset['size'], int) and asset['size'] > 0
        assert asset['url'] == prefix + urllib.parse.quote(asset['name'], safe='')
    if args.files:
        assert len(set(args.files)) == len(args.files) and set(args.files) <= {a['name'] for a in assets}
        assets = [a for a in assets if a['name'] in args.files]
    args.directory.mkdir(parents=True, exist_ok=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
        results = list(executor.map(lambda a: download(a, args.directory), assets))
    report = {'repo': fixture['repo'], 'tag': fixture['tag'], 'source_sha': fixture['source_sha'],
              'checked_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'authenticated': False, 'assets': results,
              'passed': sum(a['status'] == 'passed' for a in results),
              'failed': sum(a['status'] == 'failed' for a in results)}
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(f"Public download check: {report['passed']} passed, {report['failed']} failed", flush=True)
    return int(report['failed'] != 0)


if __name__ == '__main__':
    sys.exit(main())
