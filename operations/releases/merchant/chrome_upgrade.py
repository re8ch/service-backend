"""Offline renderer for existing re8ch A profiles, excluding the Meta pilot."""
from urllib.parse import urlsplit

from . import desktop

CHROME = "ghcr.io/8iops/merchant-browser@sha256:131b7bb3529ab9e194fb6ad3c8ee1d37b6679e6e7cc2046343d2084669064f26"
STAGEHAND = "ghcr.io/8iops/merchant-stagehand@sha256:8684b8ba98f726e027381e7020090db8f707d166a985e2f599194f1d4e16b8d5"
PLATFORMS = frozenset("wed2c ebay amazon jd taobao cj hypersku wiio eprolo metricool youtube tiktok instagram admitad sourcinbox litcommerce channable".split())

COPY = """set -eu
cd /profile
umask 077
test ! -L chrome-v1
if [ -e chrome-v1 ]; then
  test -d chrome-v1
  exit 0
fi
test ! -L SOURCE
test -d SOURCE
temp=$(mktemp -d .chrome-v1.XXXXXXXX)
trap 'rm -rf -- "$temp"' EXIT
cp -a -- SOURCE/. "$temp/"
chmod 0700 "$temp"
chown 1000:1000 "$temp"
mv -T -- "$temp" chrome-v1
trap - EXIT
"""


def render(live, *, allow_metricool=False):
    meta, spec = live["metadata"], live["spec"]
    template = spec["template"]
    pod = template["spec"]
    platform = template["metadata"]["labels"]["platform"]
    if platform not in PLATFORMS or (platform == "metricool" and allow_metricool is not True):
        raise ValueError("unsupported workspace or missing Metricool opt-in")
    target = desktop.render(platform, "a", CHROME, STAGEHAND)
    name = target["metadata"]["name"]
    selector = target["spec"]["selector"]
    if (live["kind"] != "Deployment" or live["apiVersion"] != "apps/v1"
            or meta["name"] != name or meta["namespace"] != "re8ch-merchant"
            or meta.get("deletionTimestamp") or spec["selector"] != selector
            or not selector["matchLabels"].items() <= template["metadata"]["labels"].items()
            or spec["replicas"] != 1 or spec["strategy"] != {"type": "Recreate"}):
        raise ValueError("expected one exclusive re8ch deployment")
    source = "selkies" if platform == "metricool" else "headed"
    browser, console = pod["containers"]
    if (browser["name"] != "browser" or console["name"] != "console"
            or [v["name"] for v in pod["volumes"]] != ["profile", "shm", "ui", "tls"]
            or pod["volumes"][0] != {"name": "profile", "persistentVolumeClaim": {"claimName": name}}
            or browser["volumeMounts"][0] != {"name": "profile", "subPath": source,
                                             "mountPath": "/app/api/user-data-dir"}):
        raise ValueError("unexpected profile binding")
    desired = target["spec"]["template"]["spec"]
    chrome = desired["containers"][0]
    start, *proxy = browser["env"]
    url = urlsplit(start["value"])
    if (start["name"] != "START_URL" or url.scheme != "https" or not url.hostname
            or url.username is not None or proxy != chrome["env"][1:]):
        raise ValueError("unexpected start URL or relay")
    chrome["env"][0]["value"] = start["value"]
    desired["initContainers"][0]["command"][-1] = COPY.replace("SOURCE", source)
    chrome["volumeMounts"][0]["subPath"] = "chrome-v1"
    chrome["volumeMounts"].append({"name": "chrome-keyring", "mountPath": "/run/merchant-keyring", "readOnly": True})
    desired["volumes"].append({"name": "chrome-keyring", "secret": {
        "secretName": name + "-chrome-keyring", "defaultMode": 0o444,
        "items": [{"key": "unlock", "path": "unlock"}]}})
    if "resourceVersion" in meta:
        target["metadata"]["resourceVersion"] = meta["resourceVersion"]
    return target
