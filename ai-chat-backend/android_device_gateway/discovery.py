"""Discover one paired wireless device; endpoints stay inside the transport."""
import asyncio
import ipaddress
import re
import subprocess
import time

_IP_PORT_RE = re.compile(r"(\d+\.\d+\.\d+\.\d+):(\d+)")
_MDNS_ALIAS_RE = re.compile(r"adb-[A-Za-z0-9_-]+\._adb-tls-connect\._tcp\.?")
_LAST_WIRELESS_ENDPOINT = ""


def device_rows(output):
    return [tuple(parts[:2]) for line in output.splitlines()
            if len(parts := line.split()) >= 2 and parts[0] != 'List']


def is_wireless_route(value):
    match = _IP_PORT_RE.fullmatch(value)
    if match:
        return ipaddress.ip_address(match[1]).is_private and 0 < int(match[2]) < 65536
    return _MDNS_ALIAS_RE.fullmatch(value) is not None


def remember_wireless_endpoint(serial):
    """Remember the latest valid private ip:port endpoint inside transport memory."""
    global _LAST_WIRELESS_ENDPOINT
    value = str(serial or "").strip()
    if not value:
        _LAST_WIRELESS_ENDPOINT = ""
        return
    if _IP_PORT_RE.fullmatch(value) and is_wireless_route(value):
        _LAST_WIRELESS_ENDPOINT = value


def has_remembered_endpoint():
    return bool(_LAST_WIRELESS_ENDPOINT)


def dedupe_ready_serials(rows):
    """Collapse ip:port and mDNS aliases for the same paired wireless phone."""
    ready = [serial for serial, state in rows if state.lower() == 'device']
    if len(ready) <= 1:
        return ready
    if all(is_wireless_route(serial) for serial in ready):
        ip_routes = [serial for serial in ready if _IP_PORT_RE.fullmatch(serial)]
        aliases = [serial for serial in ready if _MDNS_ALIAS_RE.fullmatch(serial)]
        if len(ip_routes) == 1 and len(ip_routes) + len(aliases) == len(ready):
            return ip_routes
    return ready


def discovery_allowed(rows):
    # A stale TLS route can outlive its random port. Never switch away from a
    # ready phone, an authorization prompt, a USB route, or an explicit serial.
    return all(state == 'offline' and is_wireless_route(serial) for serial, state in rows)


def _wait_ready_wireless(run, deadline, expected_set=None):
    while time.monotonic() < deadline:
        current = device_rows(run('devices').stdout.decode('utf-8', 'replace'))
        if any(state == 'unauthorized' for _, state in current):
            return False
        ready = dedupe_ready_serials(current)
        if ready:
            if len(ready) != 1:
                return False
            chosen = ready[0]
            if expected_set is not None:
                if chosen.rstrip('.') not in expected_set:
                    return False
            elif not is_wireless_route(chosen):
                return False
            remember_wireless_endpoint(chosen)
            return True
        time.sleep(.15)
    return False


def reconnect_once():
    deadline = time.monotonic() + 10
    def run(*args):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired('adb_discovery', 10)
        return subprocess.run(['adb', *args], capture_output=True,
                              timeout=min(2.5, remaining), shell=False)
    def rows():
        result = run('devices')
        if result.returncode != 0:
            raise ValueError('devices_unavailable')
        return device_rows(result.stdout.decode('utf-8', 'replace'))
    try:
        initial = rows()
        ready_initial = dedupe_ready_serials(initial)
        if len(ready_initial) == 1 and is_wireless_route(ready_initial[0]):
            remember_wireless_endpoint(ready_initial[0])
            return True
        if not discovery_allowed(initial):
            return False
        endpoints = {}
        # Give cold mDNS advertisements time to arrive on this request.
        # A warm discovery proceeds immediately, with time left for the handshake.
        for pause in (.2, .4, .7, 1., 1.2, 0.):
            result = run('mdns', 'services')
            if result.returncode != 0:
                return False
            for line in result.stdout.decode('utf-8', 'replace').splitlines():
                parts = line.split()
                if len(parts) != 3 or parts[1].rstrip('.') != '_adb-tls-connect._tcp':
                    continue
                if is_wireless_route(parts[2]) and _IP_PORT_RE.fullmatch(parts[2]):
                    endpoints.setdefault(parts[2], set()).add(parts[0] + '.' + parts[1].rstrip('.'))
            if len(endpoints) > 1:
                return False
            if endpoints:
                break
            if pause:
                time.sleep(min(pause, max(0., deadline-time.monotonic())))
        if not endpoints:
            fallback = _LAST_WIRELESS_ENDPOINT
            if not fallback:
                return False
            current = rows()
            ready = dedupe_ready_serials(current)
            if len(ready) == 1 and is_wireless_route(ready[0]):
                remember_wireless_endpoint(ready[0])
                return True
            if ready or not discovery_allowed(current):
                return False
            result = run('connect', fallback)
            if result.returncode != 0 or b'connected to' not in result.stdout:
                return False
            return _wait_ready_wireless(run, deadline)
        endpoint, aliases = next(iter(endpoints.items()))
        # Discovery may have yielded while another phone/permission appeared.
        current = rows()
        ready = dedupe_ready_serials(current)
        if ready:
            if len(ready) == 1 and ready[0].rstrip('.') in ({endpoint} | aliases):
                remember_wireless_endpoint(ready[0])
                return True
            return False
        if not discovery_allowed(current):
            return False
        result = run('connect', endpoint)
        if result.returncode != 0 or b'connected to' not in result.stdout:
            return False
        return _wait_ready_wireless(run, deadline, expected_set=({endpoint} | aliases))
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


async def reconnect_wireless():
    return await asyncio.to_thread(reconnect_once)
