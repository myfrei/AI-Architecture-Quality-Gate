"""Independent unit checks for the demo budget and the three-year decision."""

import unittest
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.demo.tco import demo, economics, fmt, read

PRICES = {
    "cpu": D("1.24"),
    "ram": D("0.33"),
    "gpu_cpu": D("1.15"),
    "gpu_ram": D("0.3074"),
    "gpu": D("70.27"),
    "ipv4": D("0.26352"),
    "ssd": D("0.0199"),
    "snapshot": D("0.0051"),
    "egress": D("1.42"),
}
WORK = {
    "engineer_rate": D(2500),
    "architect_rate": D(3000),
    "changes_month": D(1000),
    "coverage": D("0.4"),
    "manual_minutes": D(12),
    "assisted_minutes": D(7),
    "reuse": D("0.7"),
}
SITE = {
    "vcpus": D(8),
    "ram_gib": D(32),
    "gpu_nodes": D(0),
    "ssd_gib": D(100),
    "snapshot_gib": D(100),
    "shared_month": D(0),
    "setup_engineer": D(100),
    "setup_architect": D(40),
    "ops_engineer": D(12),
    "ops_architect": D(8),
}


class CostTests(unittest.TestCase):
    def test_disk_survives_shutdown_and_reserve_applies_once(self) -> None:
        plan = {"ssd_gib": D(100), "reserve": D("0.10"), "paid_egress_gib": D(0)}
        window = {"vm_hours": D(12), "disk_hours": D(96)}
        bill = demo(PRICES, plan, window)
        self.assertEqual(bill["compute"], D("1074.84384"))
        self.assertEqual(bill["storage"], D("191.04"))
        self.assertEqual(bill["budget"], D("1392.472224"))
        plan["paid_egress_gib"] = D(10)
        self.assertEqual(demo(PRICES, plan, window)["budget"] - bill["budget"], D("15.62"))
        with self.assertRaises(ValueError):
            demo(PRICES, plan, dict(window, disk_hours=D(11)))

    def test_pilot_setup_once_and_net_time_value(self) -> None:
        cpu = economics(PRICES, WORK, SITE)
        self.assertEqual(cpu["monthly"], D("70775.40"))
        self.assertEqual(cpu["quarter"], D("582326.20"))
        self.assertEqual(cpu["year1"], D("1219304.80"))
        self.assertEqual(cpu["tco"], D("2917914.40"))
        self.assertEqual(cpu["net"], D("-397914.40"))
        self.assertEqual(fmt(cpu["min_minutes"]), "5,79")
        self.assertEqual(cpu["min_changes"], 464)
        for n, net in ((463, "-1014.40"), (464, "5285.60")):
            work = dict(WORK, changes_month=D(n), coverage=D(1))
            self.assertEqual(economics(PRICES, work, SITE)["net"], D(net))

    def test_gpu_node_includes_its_own_cpu_and_ram_without_public_ip(self) -> None:
        t4 = dict(SITE, gpu_nodes=D(1), vcpus=D(0), ram_gib=D(0))
        self.assertEqual(economics(PRICES, WORK, t4)["compute"], D("65193.964"))

    def test_undefined_and_negative_savings(self) -> None:
        empty = economics(PRICES, dict(WORK, coverage=D(0)), SITE)
        self.assertIsNone(empty["unit"])
        self.assertIsNone(empty["min_minutes"])
        self.assertEqual(empty["roi"], -100)
        same = economics(PRICES, dict(WORK, assisted_minutes=D(12)), SITE)
        self.assertIsNone(same["min_changes"])
        slower = economics(PRICES, dict(WORK, assisted_minutes=D(13), reuse=D(0)), SITE)
        self.assertEqual(slower["benefit_month"], -20000)
        self.assertIsNone(slower["min_minutes"])

    def test_reject_bad_rates_and_quantities(self) -> None:
        with TemporaryDirectory() as folder:
            path = Path(folder) / "inputs.json"
            for entry in [
                '"coverage":1.1',
                '"reuse":-1',
                '"cpu":null',
                '"gpu_nodes":0.5',
                '"cpu":true',
                '"ram":NaN',
            ]:
                path.write_text("{" + entry + "}", encoding="utf-8")
                with self.subTest(entry=entry), self.assertRaises(ValueError):
                    read(path)
