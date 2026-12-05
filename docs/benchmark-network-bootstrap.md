# Guarded network bootstrap for future isolated campaigns

Docker auto-allocation can install a bridge route that shadows the saved LAN proxy
even when no experiment container is running. For **new** campaigns call
`scripts/bootstrap_benchmark_network.py` before starting campaign services.
It is outside the sealed harness. Nothing in this change retrofits an old run.

Run on the Linux host of the local Docker daemon (on this installation, Ubuntu WSL).
Reading the daemon namespace may require root. Supply the **actual installation's**
app_secrets.json read-only, not a sanitized or empty copy; saved proxy hostnames are
resolved even if presently disabled. Use repeatable `--protect-ip` for additional
host/arm-specific routes, including any proxy set directly on a benchmark container.
The tool never outputs the proxy URL or its credentials.

```sh
# Plan only. Optional --subnet 10.42.90.0/24 requests one range and rejects overlap.
python3 scripts/bootstrap_benchmark_network.py --campaign pilot-001 \
  --saved-secrets /mnt/d/syrBioGPT/instance/app_secrets.json

# Future runs only: explicit opt-in. Use a NEW receipt inside the new campaign.
python3 scripts/bootstrap_benchmark_network.py --campaign pilot-001 \
  --saved-secrets /mnt/d/syrBioGPT/instance/app_secrets.json \
  --create-receipt /path/to/new-campaign/network-receipt.jsonl
```

Only the second form can create a network. It inventories again under a host-local
lock, pins the RFC1918 /24, and refuses to adopt any existing name or overwrite a
receipt. It checks all local Docker IPAM ranges, all non-default IPv4 routing tables
(including Windows routes in WSL), gateway addresses, and all IPs resolved for
saved/environment proxies. If the local daemon namespace, saved settings, routes,
Docker networks or DNS cannot be verified, it refuses to create the bridge. This is
IPv4-only; no routes, proxy settings, running containers or firewall policy are changed
by the script itself. Creating a bridge does of course install its own Docker route.

Configure the *new* campaign to consume the explicit network ID in the final
`state=verified` receipt (for Compose, mark the network external and use its verified
name). Do not let a launcher, Compose or a fallback create a second auto-allocated
network. The bootstrap verifies the exact ID, random ownership label, name, driver,
scope and sole subnet. A lone `state=intent` is **not** an authorization to proceed,
delete or reuse a network. There is no network removal command in this tool. After
creation, run the campaign's separate uncredentialed route/reachability preflight for
*all arms* before enrollment; this local planning check cannot guarantee upstream health
or exclude later VPN/host route changes.

Offline regression: `.venv/bin/python -m pytest -q tests/test_benchmark_network_bootstrap.py`.
