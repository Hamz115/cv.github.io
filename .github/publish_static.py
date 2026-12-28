"""Publish only tracked public files. Never delete objects from a shared origin."""
import hashlib
import mimetypes
import os
from pathlib import Path
import subprocess
from urllib.parse import quote
import uuid

BUCKET, PREFIX, ROOT, EXTENSIONS = ('hamzas.world', '', '.', ['.html', '.css', '.js', '.jpg', '.jpeg', '.png', '.webp', '.svg', '.ico', '.woff', '.woff2', '.ttf', '.pdf', '.webmanifest'])


def inventory():
    names = subprocess.check_output(['git', 'ls-files', '-z', '--', ROOT]).decode().split('\0')
    files = {}
    for name in filter(None, names):
        path = Path(name)
        rel = path.relative_to(ROOT)
        if any(part.startswith('.') or part.lower() in {'docs', 'scripts', 'tests', 'node_modules'} for part in rel.parts):
            continue
        if rel.suffix.lower() not in EXTENSIONS:
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(Path(ROOT).resolve()):
            raise ValueError(name)
        files[PREFIX + rel.as_posix()] = path.read_bytes()
    if not files.get(PREFIX + 'index.html'):
        raise ValueError('Missing site index')
    return files


def publish(files, s3, cdn, owner, distribution):
    if not distribution:
        raise ValueError('Missing distribution')
    origin = dict(Bucket=BUCKET, ExpectedBucketOwner=owner)
    pages = s3.get_paginator('list_objects_v2').paginate(**origin, Prefix=PREFIX)
    remote = {obj['Key']: obj['ETag'] for page in pages for obj in page.get('Contents', [])}
    if PREFIX + 'index.html' not in remote:
        raise ValueError('No existing site at target prefix')
    paths = set()
    count = 0
    try:
        for key in sorted(files, key=lambda k: (k == PREFIX + 'index.html', k.endswith('.html'), k)):
            body = files[key]
            tag = remote.get(key)
            if tag == '"' + hashlib.md5(body, usedforsecurity=False).hexdigest() + '"':
                continue
            if tag:
                with s3.get_object(**origin, Key=key, IfMatch=tag)['Body'] as stream:
                    if stream.read() == body:
                        continue
            path = '/' + quote(key, safe='/')
            paths.add(path)
            if path.endswith('/index.html'):
                paths.add(path[:-10])
                if path != '/index.html':
                    paths.add(path[:-11])
            guard = {'IfMatch': tag} if tag else {'IfNoneMatch': '*'}
            s3.put_object(**origin, Key=key, Body=body, **guard,
                          ContentType=mimetypes.guess_type(key)[0] or 'application/octet-stream',
                          CacheControl='public,max-age=0,must-revalidate')
            count += 1
    finally:
        if paths:
            cdn.create_invalidation(DistributionId=distribution, InvalidationBatch={
                'CallerReference': uuid.uuid4().hex,
                'Paths': {'Quantity': len(paths), 'Items': sorted(paths)}})
    print(f'{count} uploads; {len(files)-count} unchanged; {len(paths)} invalidation paths; no deletions')


if __name__ == '__main__':
    import boto3
    session = boto3.Session(region_name='us-east-1')
    publish(inventory(), session.client('s3'), session.client('cloudfront'),
            session.client('sts').get_caller_identity()['Account'], os.environ['DISTRIBUTION'])
