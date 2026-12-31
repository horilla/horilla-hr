"""Online health of biometric devices: a quick reachability check, remembered for a short while."""

import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from django.core.cache import cache

CACHE_SECONDS = 60
TIMEOUT = 2


def _target(device):
    """The (host, port) to knock on for this device, or None when it has none."""
    if device.machine_type in ("zk", "cosec", "dahua"):
        return (
            (device.machine_ip, device.port)
            if device.machine_ip and device.port
            else None
        )
    parsed = urlparse(device.api_url or "")
    if not parsed.hostname:
        return None
    return parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


def _reachable(host, port):
    """Whether something answers on host:port, and how long it took in milliseconds."""
    started = time.monotonic()
    try:
        with socket.create_connection((host, int(port)), timeout=TIMEOUT):
            return True, round((time.monotonic() - started) * 1000)
    except OSError:
        return False, None


def device_health(device, refresh=False):
    """{"status": "online" | "offline" | "unknown", "latency": ms or None}, cached for a minute."""
    key = f"bio-health-{device.pk}-{device.machine_ip}-{device.port}"
    if not refresh:
        found = cache.get(key)
        if found:
            return found
    target = _target(device)
    if not target:
        result = {"status": "unknown", "latency": None}
    else:
        up, latency = _reachable(*target)
        result = {"status": "online" if up else "offline", "latency": latency}
    cache.set(key, result, CACHE_SECONDS)
    return result


def devices_health(devices, refresh=False):
    """Health of many devices at once, keyed by device id."""
    devices = list(devices)
    if not devices:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(devices))) as pool:
        results = list(pool.map(lambda d: device_health(d, refresh), devices))
    return {str(d.pk): r for d, r in zip(devices, results)}
