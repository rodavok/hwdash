"""parse_pve_resources tested against real output from the home Proxmox hosts.

The fixture holds the "proxmox" section of each host in beelink-hosts.json (the
/api/hosts dump). That is parser OUTPUT, so each test rebuilds the raw
`pvesh get /cluster/resources` rows from it and checks the parser gives it back.
Run: .venv/bin/python -m unittest discover tests
"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "reporter"))
from hwreport import parse_pve_resources  # noqa: E402

with open(os.path.join(HERE, "fixtures", "proxmox-sample.json")) as f:
    SAMPLE = json.load(f)


def raw_rows(p, node=None, int_vmid=True):
    node = node or p["node"]
    rows = []
    for g in p["guests"]:
        rows.append({"type": "qemu" if g["type"] == "VM" else "lxc", "node": node,
                     "id": f"{'qemu' if g['type'] == 'VM' else 'lxc'}/{g['vmid']}",
                     "vmid": g["vmid"] if int_vmid else str(g["vmid"]), "name": g["name"],
                     "status": g["status"], "cpu": g["cpu_pct"] / 100, "maxcpu": g["cpus"],
                     "mem": g["mem"], "maxmem": g["maxmem"], "uptime": g["uptime_s"]})
    for s in p["storage"]:
        rows.append({"type": "storage", "node": node, "id": f"storage/{node}/{s['name']}",
                     "storage": s["name"], "plugintype": s["kind"], "shared": int(s["shared"]),
                     "status": "available", "maxdisk": s["total"], "disk": s["used"]})
    return rows


class SampleTests(unittest.TestCase):
    def test_sample_has_hosts(self):
        self.assertTrue(SAMPLE)

    def test_round_trip(self):
        for host, p in SAMPLE.items():
            with self.subTest(host=host):
                self.assertEqual(parse_pve_resources(raw_rows(p), p["node"]), p)

    def test_string_vmid(self):
        for host, p in SAMPLE.items():
            with self.subTest(host=host):
                got = parse_pve_resources(raw_rows(p, int_vmid=False), p["node"])
                self.assertEqual(got["guests"], p["guests"])

    def test_vmid_from_id_when_missing(self):
        p = next(iter(SAMPLE.values()))
        rows = raw_rows(p)
        for r in rows:
            r.pop("vmid", None)
        self.assertEqual(parse_pve_resources(rows, p["node"])["guests"], p["guests"])

    def test_ordering_and_invariants(self):
        for host, p in SAMPLE.items():
            with self.subTest(host=host):
                g = p["guests"]
                self.assertEqual(g, sorted(g, key=lambda x: (x["status"] != "running", x["vmid"])))
                names = [s["name"] for s in p["storage"]]
                self.assertEqual(names, sorted(names))
                for s in p["storage"]:
                    self.assertEqual(s["used"] + s["free"], s["total"])
                    self.assertAlmostEqual(s["pct"], s["used"] / s["total"] * 100, delta=0.05)

    def test_input_order_does_not_matter(self):
        for host, p in SAMPLE.items():
            with self.subTest(host=host):
                self.assertEqual(parse_pve_resources(raw_rows(p)[::-1], p["node"]), p)


class EdgeTests(unittest.TestCase):
    def setUp(self):
        self.p = SAMPLE["beelink"]

    def test_other_nodes_ignored_in_cluster(self):
        rows = raw_rows(self.p) + raw_rows(SAMPLE["optiplex"], node="other")
        self.assertEqual(parse_pve_resources(rows, self.p["node"]), self.p)

    def test_single_node_hostname_mismatch_falls_back(self):
        got = parse_pve_resources(raw_rows(self.p), "not-the-node-name")
        self.assertEqual(got["guests"], self.p["guests"])
        self.assertEqual(got["storage"], self.p["storage"])

    def test_multi_node_mismatch_gives_nothing(self):
        rows = raw_rows(self.p, node="a") + raw_rows(self.p, node="b")
        got = parse_pve_resources(rows, "c")
        self.assertEqual((got["guests"], got["storage"]), ([], []))

    def test_templates_unavailable_and_empty_storage_skipped(self):
        rows = raw_rows(self.p)
        rows.append({"type": "qemu", "node": self.p["node"], "vmid": 900, "template": 1, "status": "stopped"})
        rows.append({"type": "storage", "node": self.p["node"], "storage": "gone", "status": "unknown",
                     "maxdisk": 10, "disk": 1})
        rows.append({"type": "storage", "node": self.p["node"], "storage": "zero", "status": "available",
                     "maxdisk": 0, "disk": 0})
        rows += ["junk", None]
        self.assertEqual(parse_pve_resources(rows, self.p["node"]), self.p)

    def test_stopped_guest_with_missing_fields(self):
        rows = [{"type": "lxc", "node": "n", "id": "lxc/300", "status": "stopped"}]
        g = parse_pve_resources(rows, "n")["guests"][0]
        self.assertEqual((g["vmid"], g["type"], g["name"], g["cpu_pct"], g["uptime_s"]),
                         (300, "CT", "lxc-300", 0.0, 0))
        self.assertIsNone(g["mem"])

    def test_empty(self):
        self.assertEqual(parse_pve_resources([], "n"), {"node": "n", "guests": [], "storage": []})


if __name__ == "__main__":
    unittest.main()
