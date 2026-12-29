from copy import deepcopy
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from . import chrome_upgrade as upgrade, desktop


def existing(platform):
    obj = desktop.render(platform, "a", upgrade.CHROME, upgrade.STAGEHAND)
    browser = obj["spec"]["template"]["spec"]["containers"][0]
    browser["env"][0]["value"] = "https://example.com/preserved"
    obj["metadata"]["resourceVersion"] = "42"
    if platform == "metricool":
        browser["volumeMounts"][0]["subPath"] = "selkies"
    return obj


class ChromeUpgrade(unittest.TestCase):
    def test_isolated_targets(self):
        self.assertEqual(upgrade.PLATFORMS, set(desktop.PAGES) - {"meta"})
        self.assertEqual(len(upgrade.PLATFORMS), 17)
        for platform in upgrade.PLATFORMS:
            current = existing(platform)
            original = deepcopy(current)
            target = upgrade.render(current, allow_metricool=True)
            self.assertEqual(current, original)
            self.assertEqual(target["metadata"]["resourceVersion"], "42")
            spec = target["spec"]
            self.assertEqual(spec["strategy"], {"type": "Recreate"})
            self.assertEqual(spec["replicas"], 1)
            pod = spec["template"]["spec"]
            browser, console = pod["containers"]
            init, = pod["initContainers"]
            self.assertEqual([init["image"], browser["image"], console["image"]],
                             [upgrade.CHROME, upgrade.CHROME, upgrade.STAGEHAND])
            self.assertEqual(browser["env"], current["spec"]["template"]["spec"]["containers"][0]["env"])
            name = "merchant-" + platform + "-a"
            self.assertEqual(pod["volumes"][0]["persistentVolumeClaim"], {"claimName": name})
            self.assertEqual(pod["volumes"][-1]["secret"], {"secretName": name + "-chrome-keyring",
                             "defaultMode": 0o444, "items": [{"key": "unlock", "path": "unlock"}]})
            self.assertEqual(browser["volumeMounts"][0]["subPath"], "chrome-v1")
            self.assertEqual(browser["volumeMounts"][-1], {"name": "chrome-keyring",
                             "mountPath": "/run/merchant-keyring", "readOnly": True})
            for container in (console, init):
                self.assertNotIn("chrome-keyring", {m["name"] for m in container["volumeMounts"]})
            self.assertRaises(ValueError, upgrade.render, target, allow_metricool=True)

    def test_fail_closed(self):
        self.assertRaises(ValueError, upgrade.render, existing("meta"), allow_metricool=True)
        for flag in (False, 1, "true"):
            self.assertRaises(ValueError, upgrade.render, existing("metricool"), allow_metricool=flag)
        for mutate in (
            lambda d: d["metadata"].update(namespace="admin"),
            lambda d: d["spec"].update(replicas=2),
            lambda d: d["spec"].update(strategy={"type": "RollingUpdate"}),
            lambda d: d["spec"]["template"]["spec"]["volumes"][0]["persistentVolumeClaim"].update(claimName="other"),
            lambda d: d["spec"]["template"]["metadata"]["labels"].update(account="b"),
        ):
            obj = existing("jd")
            mutate(obj)
            self.assertRaises(ValueError, upgrade.render, obj)

    def test_atomic_init(self):
        for platform, source in (("jd", "headed"), ("metricool", "selkies")):
            with TemporaryDirectory() as root:
                base = Path(root)
                src, dst = base / source, base / "chrome-v1"
                obj = upgrade.render(existing(platform), allow_metricool=True)
                script = obj["spec"]["template"]["spec"]["initContainers"][0]["command"][-1]
                script = script.replace("cd /profile", 'cd "$1"')
                # Non-root test hosts cannot assign the container UID.
                script = script.replace("chown 1000:1000", f"chown {os.getuid()}:{os.getgid()}")
                if shutil.which("gmv"):
                    script = script.replace("mv -T", "gmv -T")

                def run(code=script):
                    return subprocess.run(["/bin/sh", "-ec", code, "test", root], capture_output=True).returncode

                self.assertNotEqual(run(), 0)
                src.symlink_to(base)
                self.assertNotEqual(run(), 0)
                src.unlink()
                src.mkdir()
                (src / ".hidden").write_text("old")
                (src / "SingletonLock").symlink_to("unavailable")
                dst.symlink_to(src)
                self.assertNotEqual(run(), 0)
                dst.unlink()
                self.assertNotEqual(run(script.replace("chmod 0700", "false #")), 0)
                self.assertFalse(dst.exists())
                self.assertFalse(list(base.glob(".chrome-v1.*")))
                self.assertEqual(run(), 0)
                self.assertEqual((dst / ".hidden").read_text(), "old")
                self.assertTrue((dst / "SingletonLock").is_symlink())
                (dst / ".hidden").write_text("new")
                self.assertEqual(run(), 0)
                self.assertEqual((dst / ".hidden").read_text(), "new")
                self.assertEqual((src / ".hidden").read_text(), "old")
