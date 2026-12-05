"""Pure/offline guard tests; no Docker clients, socket connects or host changes."""
import ipaddress as ip
import json
import socket
import sys

import pytest
from scripts import bootstrap_benchmark_network as b


def rec(cidr="10.0.0.0/24"):
    return {"Driver":"bridge","Scope":"local","Name":"syrbio-bench-test","Id":"a"*64,
            "Labels":{b.LABEL:"nonce"},"IPAM":{"Config":[{"Subnet":cidr}]}}


def test_windows_gateway_and_wsl_vpn_and_proxy_all_reserved():
    ranges = b.route_ranges([{"dst":"default","gateway":"10.0.0.1"},{"dst":"10.0.1.0/24"}])
    ranges += b.route_ranges([{"DestinationPrefix":"10.0.2.0/24","NextHop":"0.0.0.0"}], True)
    ranges += b.docker_ranges([rec("10.0.3.0/24"),{"Driver":"host"},{"Driver":"null"}])
    ranges += [ip.ip_network("10.0.4.100")]
    assert b.choose(ranges) == "10.0.5.0/24"
    for conflict in ("10.0.0.0/24","10.0.4.0/24","8.8.8.0/24","10.0.0.0/16"):
        with pytest.raises(ValueError):
            b.choose(ranges, conflict)
    # The exact incident: default-route proxy host, not otherwise in LAN inventory.
    with pytest.raises(ValueError):
        b.choose([ip.ip_network("192.168.1.70")],"192.168.1.0/24")


def test_incomplete_inventory_or_unresolvable_proxy_refused_without_disclosing_keys():
    for fn, items in [(b.docker_ranges,[]),(b.route_ranges,[]),
                      (b.docker_ranges,[{"Driver":"bridge","IPAM":{"Config":[]}}])]:
        with pytest.raises(ValueError):
            fn(items)
    secrets = {"network_proxy":{"proxy_url":"http://u:private-secret@svc:9191"}}
    def dns(host, _, **kw):
        assert host == "svc"
        return [(None,None,None,None,("10.1.2.3",0)),(None,None,None,None,("::ffff:10.3.0.4",0))]
    assert {str(a) for a in b.proxy_addresses(secrets, {}, ["172.22.33.44"], dns)} == {
        "10.1.2.3","10.3.0.4","172.22.33.44"}
    with pytest.raises(ValueError, match="URL redacted") as fail:
        b.proxy_addresses(secrets, {}, [], resolver=lambda *a, **kw:[])
    assert "private-secret" not in str(fail.value)


@pytest.mark.parametrize("field,value",[("Id","b"*64),("Name","other"),("Labels",{}),
    ("Scope","swarm"),("Driver","host"),("EnableIPv6",True),("IPAM",{"Config":[{"Subnet":"10.1.0.0/24"}]})])
def test_exact_ownership(field, value):
    payload = rec()
    b.ownership(payload,"a"*64,"syrbio-bench-test","nonce","10.0.0.0/24")
    payload[field]=value
    with pytest.raises(ValueError):
        b.ownership(payload,"a"*64,"syrbio-bench-test","nonce","10.0.0.0/24")


def test_default_plan_never_calls_docker_create(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv",["plan","--campaign","test","--saved-secrets","not-read-in-test"])
    monkeypatch.setattr(b, "inventory",lambda *a:[ip.ip_network("10.0.0.0/24")])
    monkeypatch.setattr(b,"command",lambda *a:pytest.fail("dry-run must not create a network"))
    b.main()
    assert json.loads(capsys.readouterr().out)=={"name":"syrbio-bench-test","subnet":"10.0.1.0/24","created":False}


def test_existing_receipt_cannot_be_reused(monkeypatch, tmp_path):
    class MockLock:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def bind(self, name): pass
    receipt=tmp_path/"receipt"
    receipt.write_text("prior")
    monkeypatch.setattr(sys,"argv",["create","--campaign","test","--saved-secrets","ignored","--create-receipt",str(receipt)])
    monkeypatch.setattr(b,"inventory",lambda *a:[])
    monkeypatch.setattr(socket,"socket",lambda *a:MockLock())
    monkeypatch.setattr(b,"command",lambda *a:pytest.fail("must not create"))
    with pytest.raises(FileExistsError):
        b.main()
    assert receipt.read_text()=="prior"
