"""Future isolated campaigns only. Plan by default; never adopt or remove a network."""
import argparse
import ipaddress as ip
import json
import os
import re
import socket
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
LABEL = "org.syrbio.benchmark.network-owner"
PRIVATE = [ip.ip_network(v) for v in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


def check(condition, why):
    if not condition:
        raise ValueError(why)


def command(argv):
    p = subprocess.run(argv, capture_output=True, timeout=30)
    check(p.returncode == 0, "Required network inventory or Docker operation failed: " + argv[0])
    return p.stdout.decode("utf-8-sig").strip()


def rows(raw):
    value = json.loads(raw)
    check(isinstance(value, list) and all(isinstance(r, dict) for r in value), "Incomplete network inventory")
    return value


def route_ranges(routes, windows=False):
    check(routes, "Missing host routes")
    result = []
    for route in routes:
        dst = route["DestinationPrefix" if windows else "dst"]
        if dst not in ("default", "0.0.0.0/0", "::/0"):
            result.append(ip.ip_network(dst, strict=False))
        gateways = [route.get("NextHop" if windows else "gateway")] + [
            h.get("gateway") for h in route.get("nexthops", [])]
        for address in filter(None, gateways):
            if not ip.ip_address(address).is_unspecified:
                result.append(ip.ip_network(address))
    return result


def docker_ranges(networks):
    result = []
    check(networks, "Missing Docker network inventory")
    for item in networks:
        if item["Driver"] in ("null", "host"):
            continue
        configs = item["IPAM"]["Config"]
        check(isinstance(configs, list) and configs, "Unverifiable Docker network allocation")
        result.extend(ip.ip_network(c["Subnet"]) for c in configs)
    return result


def proxy_addresses(secrets, env, extra, resolver=socket.getaddrinfo):
    # Parse only the exact saved settings source for this installation. Do not use the
    # convenience API that silently treats unreadable/malformed storage as empty.
    check(isinstance(secrets, dict), "Invalid saved proxy settings")
    section = secrets.get("network_proxy", {})
    check(isinstance(section, dict), "Invalid saved proxy section")
    urls = [section.get("proxy_url", "")] + [env.get(k, "") for k in
            ("ALL_PROXY","all_proxy","HTTP_PROXY","http_proxy","HTTPS_PROXY","https_proxy")]
    addresses = {ip.ip_address(v) for v in extra}
    for url in filter(None, urls):
        try:
            host = urlsplit(url).hostname
            check(host, "Missing proxy hostname")
            found = {ip.ip_address(r[4][0]) for r in resolver(host, None, type=socket.SOCK_STREAM)}
            check(found, "Empty resolution")
        except (ValueError, TypeError, AttributeError, OSError):
            raise ValueError("Cannot verify proxy host; URL redacted") from None
        addresses.update(found)
    return {a.ipv4_mapped if a.version == 6 and a.ipv4_mapped else a for a in addresses}


def choose(occupied, requested=None):
    def safe(n):
        return n.version == 4 and n.prefixlen == 24 and any(n.subnet_of(p) for p in PRIVATE) and not any(
            r.version == n.version and n.overlaps(r) for r in occupied)
    if requested:
        n = ip.ip_network(requested, strict=True)
        check(safe(n), "Requested network conflicts or is not an RFC1918 /24")
        return str(n)
    for pool in PRIVATE:
        for candidate in pool.subnets(new_prefix=24):
            if safe(candidate):
                return str(candidate)
    raise ValueError("No verified private /24 available")


def inventory(name, secrets_path, extra):
    check(sys.platform == "linux", "Run on the Linux/WSL Docker daemon host")
    # Reject remote Docker/Desktop daemons: their routing tables cannot be verified here.
    daemon = command(DOCKER + ["info", "--format", "{{.Name}}"])
    pids = command(["pgrep", "-x", "dockerd"]).split()
    check(daemon == socket.gethostname() and len(pids) == 1 and
          os.stat("/proc/self/ns/net").st_ino == os.stat(f"/proc/{int(pids[0])}/ns/net").st_ino,
          "Cannot verify this is the local Docker daemon network namespace")
    routes = route_ranges(rows(command(["ip", "-j", "-4", "route", "show", "table", "all"])))
    if "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower():
        ps = ("$ErrorActionPreference='Stop'; ConvertTo-Json -Compress -InputObject "
              "@(Get-NetRoute -AddressFamily IPv4 | Select-Object DestinationPrefix,NextHop)")
        routes += route_ranges(rows(command(["powershell.exe", "-NoProfile", "-Command", ps])), windows=True)
    ids = command(DOCKER + ["network", "ls", "--quiet", "--no-trunc"]).split()
    check(ids and all(re.fullmatch("[a-f0-9]{64}", i) for i in ids), "Invalid Docker network IDs")
    networks = rows(command(DOCKER + ["network", "inspect", *ids]))
    check({r["Id"] for r in networks} == set(ids), "Docker network inventory changed; retry")
    check(all(r["Name"] != name for r in networks), "Campaign network name already exists; refusing adoption")
    addresses = proxy_addresses(json.loads(secrets_path.read_text(encoding="utf-8-sig")), os.environ, extra)
    return routes + docker_ranges(networks) + [ip.ip_network(a) for a in addresses]


def ownership(record, identity, name, owner, subnet):
    check(re.fullmatch("[a-f0-9]{64}", identity) and record["Id"] == identity and
          record["Name"] == name and record["Driver"] == "bridge" and record["Scope"] == "local" and
          record.get("Labels", {}).get(LABEL) == owner and not record.get("EnableIPv6") and
          [c["Subnet"] for c in record["IPAM"]["Config"]] == [subnet], "New network ownership/IPAM check failed")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--campaign", required=True)
    p.add_argument("--saved-secrets", required=True, type=Path, help="actual app_secrets.json; read-only")
    p.add_argument("--protect-ip", action="append", default=[], help="additional protected literal IP; repeatable")
    p.add_argument("--subnet", help="optional requested RFC1918 /24; reject overlap")
    p.add_argument("--create-receipt", type=Path, help="explicit opt-in to create; NEW receipt file required")
    args = p.parse_args()
    check(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,44}", args.campaign), "Invalid campaign identifier")
    name = "syrbio-bench-" + args.campaign
    if args.create_receipt is None:
        print(json.dumps({"name":name, "subnet":choose(inventory(name,args.saved_secrets,args.protect_ip),args.subnet),
                          "created":False}))
        return
    # Serialize bootstraps on this host (Linux abstract socket: no stale lock or filesystem write).
    with socket.socket(socket.AF_UNIX) as lock:
        lock.bind("\0syrbio-benchmark-network-bootstrap-v1")
        subnet = choose(inventory(name,args.saved_secrets,args.protect_ip), args.subnet)
        owner = uuid.uuid4().hex
        with args.create_receipt.open("x", encoding="utf-8") as receipt:
            # Journal intent before mutation. A failed/uncertain creation is not a usable receipt.
            receipt.write(json.dumps({"state":"intent","name":name,"owner":owner,"subnet":subnet})+"\n")
            receipt.flush()
            os.fsync(receipt.fileno())
            identity = command(DOCKER + ["network","create","--driver","bridge","--subnet",subnet,
                "--label",LABEL+"="+owner,name])
            check(re.fullmatch("[a-f0-9]{64}", identity), "Unexpected network creation receipt")
            details = rows(command(DOCKER+["network","inspect",identity]))
            check(len(details)==1, "Unexpected network inspect result")
            ownership(details[0], identity, name, owner, subnet)
            record = {"state":"verified","name":name,"network_id":identity,"owner":owner,"subnet":subnet}
            receipt.write(json.dumps(record)+"\n")
            receipt.flush()
            os.fsync(receipt.fileno())
            print(json.dumps(record))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        # Never echo proxy credentials, raw settings or Docker diagnostic payloads.
        print("Benchmark network bootstrap refused: " + (str(exc) if type(exc) is ValueError
              else type(exc).__name__), file=sys.stderr)
        raise SystemExit(1)
