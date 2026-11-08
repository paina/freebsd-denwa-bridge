"""Exercise generated configs with synthetic data, without contacting a router."""

import json
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/flets_direct"


class TemplateTests(unittest.TestCase):
    def setUp(self):
        self.env = Environment(
            loader=FileSystemLoader(ROLE / "templates"),
            undefined=StrictUndefined,
            keep_trailing_newline=True,
        )
        self.env.filters.update(quote=shlex.quote, to_json=json.dumps)
        inventory = yaml.safe_load((ROOT / "inventory.example.yml").read_text())
        self.values = inventory["all"]["children"]["denwa_bridge"]["hosts"]["denwa-router"].copy()
        self.values["ansible_managed"] = "Ansible managed"
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        for name, value in defaults.items():
            self.values[name] = self.env.from_string(value).render(self.values) if isinstance(value, str) else value
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)

    def render(self, name):
        return self.env.get_template(name).render(self.values)

    def configuration(self, *options):
        base = self.directory / "base.json"
        base.write_text(self.render("kea-dhcp6.base.json.j2"))
        result = subprocess.run(
            [sys.executable, "-", str(base), "2001:db8:1234:56f0::/60", *options],
            input=self.render("flets_pd-render.py.j2"), text=True, capture_output=True, check=True,
        )
        return json.loads(result.stdout)["Dhcp6"]

    def test_all_templates_render_and_shellcheck(self):
        for source in sorted((ROLE / "templates").iterdir()):
            rendered = self.render(source.name)
            self.assertNotIn("{{", rendered, source.name)
            if source.name.endswith(".sh.j2"):
                target = self.directory / source.stem
                target.write_text(rendered)
                subprocess.run(["sh", "-n", str(target)], check=True)
                # FreeBSD rc.subr is absent on macOS/Linux; rc variables are
                # consumed externally, and FreeBSD sh supports local.
                subprocess.run(
                    ["shellcheck", "-s", "sh", "-e", "SC1091,SC2034,SC3043", str(target)], check=True,
                )
            elif source.name.endswith(".py.j2"):
                compile(rendered, source.name, "exec")

    def test_prefix_pool_without_optional_data(self):
        conf = self.configuration()
        subnet = conf["subnet6"][0]
        self.assertEqual(subnet["subnet"], "2001:db8:1234:56f0::/60")
        self.assertEqual(subnet["pd-pools"], [{
            "prefix": "2001:db8:1234:56f0::", "prefix-len": 60, "delegated-len": 60,
        }])
        self.assertEqual(conf["option-data"], [])

    def test_learned_options_and_binary_vendor_payload(self):
        # Synthetic TLVs, including zero and non-ASCII bytes; no phone data.
        conf = self.configuration(
            "2001:db8::53 2001:db8::54", "example.net. example.org.",
            "2001:db8::123", "2001:db8::5060", "210", "00:c9:00:03:00:ff:80:00:d2:00:01:42",
        )
        options = {item["name"]: item for item in conf["option-data"]}
        self.assertEqual(options["dns-servers"]["data"], "2001:db8::53, 2001:db8::54")
        self.assertEqual(options["domain-search"]["data"], "example.net, example.org")
        self.assertEqual(options["sntp-servers"]["data"], "2001:db8::123")
        self.assertEqual(options["sip-server-addr"]["data"], "2001:db8::5060")
        self.assertTrue(options["vendor-opts"]["always-send"])
        self.assertEqual(options["ntt-201"]["data"], "00ff80")
        self.assertEqual(options["ntt-210"]["data"], "42")
        self.assertEqual(options["ntt-201"]["space"], "vendor-210")
        self.assertFalse(options["ntt-201"]["csv-format"])
        self.assertTrue(options["ntt-201"]["always-send"])
        self.assertEqual([item["code"] for item in conf["option-def"]], [201, 210])

    def test_reservation_and_quoted_static_option(self):
        self.values["flets_direct_line"].update(
            hgw_duid="00:03:00:01:02:00:00:00:00:02",
            kea_extra_options=[{"name": "test", "data": 'a"b\\c'}],
        )
        conf = self.configuration()
        self.assertEqual(conf["subnet6"][0]["reservations"][0]["prefixes"], ["2001:db8:1234:56f0::/60"])
        self.assertEqual(conf["option-data"][0]["data"], 'a"b\\c')

    def test_vendor_class_uses_wan_mac(self):
        client = self.render("flets_pd-dhclient.conf.j2")
        self.assertIn("send dhcp6.vendor-class 00:00:00:d2:00:06:02:00:00:00:00:02;", client)
        self.assertIn("new_vsio_unknown_210", self.render("flets_pd-hook.sh.j2"))

    def test_prefix_calculation(self):
        # Execute only the embedded Python calculator, never the route/service commands.
        script = re.search(r"python3 -c '(.*?)' \"\$delegated\"", self.render("flets_pd-apply.sh.j2"), re.DOTALL)[1]
        for delegated, length, expected in [
            ("2001:db8:1234:5600::/56", "60", "2001:db8:1234:56f0::/60"),
            ("2001:db8:ab00::/56", "60", "2001:db8:ab00:f0::/60"),
            ("2001:db8::/32", "64", "2001:db8:ffff:ffff::/64"),
        ]:
            result = subprocess.run([sys.executable, "-c", script, delegated, length], text=True, capture_output=True, check=True)
            self.assertEqual(result.stdout.strip(), expected)
        result = subprocess.run([sys.executable, "-c", script, "2001:db8::/64", "60"], check=False, capture_output=True)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
