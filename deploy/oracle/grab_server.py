"""Keeps asking Oracle Cloud for the free ARM server until it gets one.

Oracle's free Ampere servers are often "out of capacity" in a region for hours or days, and
the only way through is to keep trying. Run this every ~10 minutes (cron on an always-on box):

    */10 * * * * cd ~/startup-daily-grab && .venv/bin/python grab_server.py >> grab.log 2>&1

It needs ~/.oci/config (API key) and, to email when it succeeds, RESEND_API_KEY,
APPROVAL_EMAIL and EMAIL_FROM in a .env next to it. Once a server exists it only reports.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import oci
import requests

HERE = Path(__file__).resolve().parent
STATE = HERE / "grab_state.json"
NAME = "startup-daily"
SHAPES = [(4, 24), (2, 12)]          # try the full free allowance first, then half
BOOT_GB = 100
SSH_KEY = (HERE / "ssh_key.pub").read_text().strip()


def env() -> dict:
    out = {}
    f = HERE / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"')
    return out


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


def email(subject: str, html: str) -> None:
    e = env()
    if not (e.get("RESEND_API_KEY") and e.get("APPROVAL_EMAIL")):
        return
    requests.post("https://api.resend.com/emails", timeout=30,
                  headers={"Authorization": f"Bearer {e['RESEND_API_KEY']}"},
                  json={"from": e.get("EMAIL_FROM", "Startup Daily Studio <studio@crowscap.xyz>"),
                        "to": [e["APPROVAL_EMAIL"]], "subject": subject, "html": html})


def ensure_network(cfg: dict, vnet: oci.core.VirtualNetworkClient) -> str:
    """Returns a public subnet id, creating a small network the first time."""
    comp = cfg["tenancy"]
    for s in vnet.list_subnets(comp).data:
        if s.lifecycle_state == "AVAILABLE" and not s.prohibit_public_ip_on_vnic:
            vcn = vnet.get_vcn(s.vcn_id).data
            ensure_internet(vnet, vcn, s.route_table_id or vcn.default_route_table_id)
            open_web_ports(vnet, vcn)
            return s.id
    log("creating network")
    vcn = vnet.create_vcn(oci.core.models.CreateVcnDetails(
        compartment_id=comp, cidr_blocks=["10.0.0.0/16"], display_name=f"{NAME}-vcn", dns_label="sdaily")).data
    oci.wait_until(vnet, vnet.get_vcn(vcn.id), "lifecycle_state", "AVAILABLE")
    igw = vnet.create_internet_gateway(oci.core.models.CreateInternetGatewayDetails(
        compartment_id=comp, vcn_id=vcn.id, is_enabled=True, display_name=f"{NAME}-igw")).data
    vnet.update_route_table(vcn.default_route_table_id, oci.core.models.UpdateRouteTableDetails(route_rules=[
        oci.core.models.RouteRule(destination="0.0.0.0/0", network_entity_id=igw.id)]))
    open_web_ports(vnet, vcn)
    sub = vnet.create_subnet(oci.core.models.CreateSubnetDetails(
        compartment_id=comp, vcn_id=vcn.id, cidr_block="10.0.0.0/24", display_name=f"{NAME}-subnet",
        dns_label="pub", prohibit_public_ip_on_vnic=False)).data
    oci.wait_until(vnet, vnet.get_subnet(sub.id), "lifecycle_state", "AVAILABLE")
    return sub.id


def ensure_internet(vnet, vcn, route_table_id: str) -> None:
    """A subnet left behind by the console wizard may lack the route out to the internet."""
    rt = vnet.get_route_table(route_table_id).data
    if any(r.destination == "0.0.0.0/0" for r in rt.route_rules):
        return
    gws = vnet.list_internet_gateways(vcn.compartment_id, vcn_id=vcn.id).data
    igw = gws[0] if gws else vnet.create_internet_gateway(oci.core.models.CreateInternetGatewayDetails(
        compartment_id=vcn.compartment_id, vcn_id=vcn.id, is_enabled=True, display_name=f"{NAME}-igw")).data
    vnet.update_route_table(rt.id, oci.core.models.UpdateRouteTableDetails(route_rules=list(rt.route_rules) + [
        oci.core.models.RouteRule(destination="0.0.0.0/0", network_entity_id=igw.id)]))


def open_web_ports(vnet, vcn) -> None:
    """Lets HTTP/HTTPS in (the review page) besides SSH."""
    sl = vnet.get_security_list(vcn.default_security_list_id).data
    have = {r.tcp_options.destination_port_range.min for r in sl.ingress_security_rules
            if r.tcp_options and r.tcp_options.destination_port_range}
    rules = list(sl.ingress_security_rules)
    for port in (22, 80, 443):
        if port not in have:
            rules.append(oci.core.models.IngressSecurityRule(
                protocol="6", source="0.0.0.0/0",
                tcp_options=oci.core.models.TcpOptions(
                    destination_port_range=oci.core.models.PortRange(min=port, max=port))))
    if len(rules) != len(sl.ingress_security_rules):
        vnet.update_security_list(sl.id, oci.core.models.UpdateSecurityListDetails(
            ingress_security_rules=rules, egress_security_rules=sl.egress_security_rules))


def main() -> int:
    cfg = oci.config.from_file()
    comp = cfg["tenancy"]
    compute = oci.core.ComputeClient(cfg)
    vnet = oci.core.VirtualNetworkClient(cfg)

    for inst in compute.list_instances(comp).data:
        if inst.display_name == NAME and inst.lifecycle_state not in ("TERMINATED", "TERMINATING"):
            ip = public_ip(cfg, compute, vnet, inst.id)
            STATE.write_text(json.dumps({"id": inst.id, "state": inst.lifecycle_state, "ip": ip}))
            log(f"server exists: {inst.lifecycle_state} {ip}")
            return 0

    ad = oci.identity.IdentityClient(cfg).list_availability_domains(comp).data[0].name
    subnet = ensure_network(cfg, vnet)
    image = compute.list_images(comp, operating_system="Canonical Ubuntu", operating_system_version="24.04",
                                shape="VM.Standard.A1.Flex", sort_by="TIMECREATED", sort_order="DESC").data[0]

    # One launch per run, alternating sizes: a second launch in the same run is always refused
    # as "too many requests", so the smaller size was never really tried.
    slot = (int(time.time()) // 600) % len(SHAPES)
    for ocpus, mem in SHAPES[slot:slot + 1]:
        try:
            inst = compute.launch_instance(oci.core.models.LaunchInstanceDetails(
                compartment_id=comp, availability_domain=ad, display_name=NAME, shape="VM.Standard.A1.Flex",
                shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(ocpus=ocpus, memory_in_gbs=mem),
                source_details=oci.core.models.InstanceSourceViaImageDetails(
                    image_id=image.id, boot_volume_size_in_gbs=BOOT_GB),
                create_vnic_details=oci.core.models.CreateVnicDetails(subnet_id=subnet, assign_public_ip=True),
                metadata={"ssh_authorized_keys": SSH_KEY})).data
        except oci.exceptions.ServiceError as e:
            if e.status in (500, 429) or "capacity" in str(e.message).lower():
                log(f"{ocpus} OCPU / {mem} GB: {e.code} ({e.message[:80]})")
                if e.status == 429:
                    return 0
                time.sleep(45)   # back-to-back launches trip Oracle's per-tenant rate limit
                continue
            raise
        log(f"GOT IT: {ocpus} OCPU / {mem} GB, waiting for it to start")
        oci.wait_until(compute, compute.get_instance(inst.id), "lifecycle_state", "RUNNING", max_wait_seconds=900)
        ip = public_ip(cfg, compute, vnet, inst.id)
        STATE.write_text(json.dumps({"id": inst.id, "state": "RUNNING", "ip": ip, "ocpus": ocpus, "mem": mem}))
        log(f"server running at {ip}")
        email("Your free Oracle server for Startup Daily is ready",
              f"<p>Oracle finally had room: the free server ({ocpus} cores, {mem} GB) is running at "
              f"<b>{ip}</b>.</p><p>Tell Claude \"the Oracle server is ready\" and it will move the studio "
              f"onto it, so Shorts keep coming with your laptop off.</p>")
        return 0
    return 0


def public_ip(cfg, compute, vnet, instance_id: str) -> str | None:
    for att in compute.list_vnic_attachments(cfg["tenancy"], instance_id=instance_id).data:
        ip = vnet.get_vnic(att.vnic_id).data.public_ip
        if ip:
            return ip
    return None


if __name__ == "__main__":
    sys.exit(main())
