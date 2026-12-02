"""Follow the EC2 public IP, which changes every time the instance is started.

On AWS (STORAGE_BACKEND=s3) the API asks the instance metadata service for its public IP at startup,
allows http://<ip> as a site origin, and writes the result URL to S3 (<prefix>system/server.json).
The analysis Lambda reads that file, so neither .env nor the Lambda settings need editing after a restart.
"""
from __future__ import annotations

import json
import logging
import urllib.request

from .config import settings

log = logging.getLogger(__name__)
METADATA = 'http://169.254.169.254/latest'
SERVER_INFO_KEY = 'system/server.json'


def public_ip(timeout: float = 1.0) -> str | None:
    if settings.storage_backend.lower() != 's3':
        return None
    try:
        token_request = urllib.request.Request(f'{METADATA}/api/token', method='PUT',
                                               headers={'X-aws-ec2-metadata-token-ttl-seconds': '60'})
        with urllib.request.urlopen(token_request, timeout=timeout) as response:
            token = response.read().decode()
        ip_request = urllib.request.Request(f'{METADATA}/meta-data/public-ipv4', headers={'X-aws-ec2-metadata-token': token})
        with urllib.request.urlopen(ip_request, timeout=timeout) as response:
            ip = response.read().decode().strip()
        return ip if ip and all(part.isdigit() for part in ip.split('.')) and ip.count('.') == 3 else None
    except Exception as exc:  # not on EC2, or no public IP
        log.info('No EC2 public IP: %s', exc)
        return None


def publish(storage, ip: str | None):
    if not ip:
        return
    info = {'public_ip': ip, 'site_url': f'http://{ip}', 'result_url': f'http://{ip}/api/internal/analysis-results'}
    try:
        storage.put(SERVER_INFO_KEY, json.dumps(info).encode(), 'application/json')
        log.info('Published server address %s', info['site_url'])
    except Exception:
        log.exception('Could not publish the server address to S3')
