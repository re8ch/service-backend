"""Render the tenant deployment for an existing account or a disposable canary."""
import json
from pathlib import Path
import re

PAGES = json.loads(Path(__file__).with_name("destinations.json").read_text())
COPY = """set -eu
cd /profile
test ! -L headed
if [ ! -d headed ]; then
  umask 077
  temp=$(mktemp -d .upgrade.XXXXXXXX)
  for f in Default 'Local State' 'First Run' 'Last Version'; do
    if [ -e "$f" ]; then cp -a -- "$f" "$temp/"; fi
  done
  chown -hR 1000:1000 "$temp"
  mv -T "$temp" headed
fi
rm -f headed/SingletonLock headed/SingletonCookie headed/SingletonSocket
"""


RELAY_PORTS = {"meta": 18081, "youtube": 18082, "instagram": 18083, "tiktok": 18084, "metricool": 18085}


def render(platform, account, browser, controller, *, canary=False, selkies=None):
    if platform not in PAGES or not re.fullmatch("[a-z][a-z0-9-]{0,15}", account):
        raise ValueError("unknown platform or invalid account")
    for image, suffix in ((browser, "browser"), (controller, "stagehand")):
        if not re.fullmatch(r"ghcr\.io/8iops/merchant-" + suffix + "@sha256:[a-f0-9]{64}", image):
            raise ValueError("require immutable product images")
    if selkies is not None and not re.fullmatch(r"ghcr\.io/8iops/merchant-selkies@sha256:[a-f0-9]{64}", selkies):
        raise ValueError("require immutable Selkies image")
    identity = f"merchant-{platform}-{account}"
    name = identity + ("-canary" if canary else "")
    labels = {"app": "merchant-canary" if canary else "merchant-workspace",
              "account": account, "platform": platform}
    security = {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]},
                "runAsNonRoot": True, "runAsUser": 1000, "runAsGroup": 1000}
    startup = {"name": "prepare-profile", "image": browser,
               "command": ["/bin/sh", "-ec", COPY],
               "securityContext": {"runAsUser": 0, "allowPrivilegeEscalation": False,
                                   "seccompProfile": {"type": "RuntimeDefault"}},
               "resources": {"requests": {"cpu": "25m", "memory": "64Mi"},
                             "limits": {"cpu": "500m", "memory": "256Mi"}},
               "volumeMounts": [{"name": "profile", "mountPath": "/profile"}]}
    desktop = {"name": "browser", "image": browser, "securityContext": security,
               "env": [] if canary else [{"name": "START_URL", "value": PAGES[platform]["home"]}],
               "readinessProbe": {"exec": {"command": ["/usr/local/bin/desktop", "check"]},
                                  "periodSeconds": 15, "timeoutSeconds": 6},
               "resources": {"requests": {"cpu": "500m", "memory": "1Gi"},
                             "limits": {"cpu": "2", "memory": "3Gi"}},
               "volumeMounts": [{"name": "profile", "subPath": "headed", "mountPath": "/app/api/user-data-dir"},
                                {"name": "shm", "mountPath": "/dev/shm"}]}
    if selkies is not None:
        # Keep the reviewed profile initializer and the previous browser profile intact.
        startup["command"][-1] = """set -eu
cd /profile
test ! -L selkies
if [ ! -d selkies ]; then
  mkdir -m 0700 selkies
  chown 1000:1000 selkies
fi
rm -f selkies/SingletonLock selkies/SingletonCookie selkies/SingletonSocket
"""
        desktop["image"] = selkies
        desktop["volumeMounts"][0]["subPath"] = "selkies"
        desktop["resources"] = {"requests": {"cpu": "1", "memory": "2Gi"},
                                "limits": {"cpu": "3", "memory": "4Gi"}}
    if not canary and account == "a" and platform in RELAY_PORTS:
        desktop["env"].extend([
            {"name": "https_proxy", "value": f"http://merchant-relay.re8ch-merchant.svc.cluster.local:{RELAY_PORTS[platform]}"},
            {"name": "no_proxy", "value": "127.0.0.1,localhost,::1"},
        ])
    console = {"name": "console", "image": controller, "securityContext": security,
               "command": ["node", "/app/desktop.mjs"],
               "env": [{"name": "PLATFORM", "value": platform}, {"name": "ACCOUNT", "value": account}],
               "readinessProbe": {"tcpSocket": {"port": 8787}, "timeoutSeconds": 3},
               "resources": {"requests": {"cpu": "250m", "memory": "512Mi"},
                             "limits": {"cpu": "1", "memory": "1536Mi"}},
               "volumeMounts": [{"name": "ui", "mountPath": "/app/merchant", "readOnly": True},
                                {"name": "tls", "mountPath": "/run/tls", "readOnly": True}]}
    profile = {"emptyDir": {}} if canary else {"persistentVolumeClaim": {"claimName": identity}}
    pod = {"nodeSelector": {"kubernetes.io/hostname": "r640"},
           "automountServiceAccountToken": False, "enableServiceLinks": False,
           "terminationGracePeriodSeconds": 75, "dnsConfig": {"options": [{"name": "ndots", "value": "1"}]},
           "volumes": [{"name": "profile", **profile},
                       {"name": "shm", "emptyDir": {"medium": "Memory", "sizeLimit": "1Gi"}},
                       {"name": "ui", "configMap": {"name": "merchant-workspace-v1"}},
                       {"name": "tls", "secret": {"secretName": identity + "-tls"}}],
           "initContainers": [startup], "containers": [desktop, console]}
    return {"kind": "Deployment", "apiVersion": "apps/v1",
            "metadata": {"namespace": "re8ch-merchant", "name": name,
                         "labels": {"tenancy.re8ch.com/tenant": "re8ch"}},
            "spec": {"replicas": 1, "strategy": {"type": "Recreate"}, "selector": {"matchLabels": labels},
                     "template": {"metadata": {"labels": labels}, "spec": pod}}}
