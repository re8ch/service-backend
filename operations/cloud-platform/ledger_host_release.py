"""Exact, secret-free host release for the Ledger PostgREST helpers."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any

SOURCE_COMMIT = "6df379e9ee7c848b9b0b8b64b623c25ca9b34059"
FILES = (
    {
        "source": "re8ch-host-op",
        "path": "/usr/local/libexec/re8ch-ai/re8ch-host-op",
        "sha256": "cd5e205c13c6702e2bd41aaf547f5227722fafe748909de08ab1116ae8b5f208",
        "mode": 0o755,
        "uid": 0,
        "gid": 0,
    },
    {
        "source": "ledger-postgrest-project.py",
        "path": "/usr/local/libexec/re8ch-ai/ledger-postgrest-project",
        "sha256": "8b1baf45c76e978a1fec44382a9b0d9c6679b75bf10e92bed9143e5b9868d349",
        "mode": 0o755,
        "uid": 0,
        "gid": 0,
    },
)


def contract() -> dict[str, Any]:
    return {
        "targetHost": "domain-ex",
        "sourceCommit": SOURCE_COMMIT,
        "files": [
            {key: item[key] for key in ("path", "sha256", "mode", "uid", "gid")}
            for item in FILES
        ],
    }


def plan_hash() -> str:
    return hashlib.sha256(
        json.dumps(contract(), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def payload(source_root: Path, idempotency_key: str) -> str:
    files = []
    for item in FILES:
        content = (source_root / item["source"]).read_bytes()
        if hashlib.sha256(content).hexdigest() != item["sha256"]:
            raise ValueError("host release source does not match the reviewed digest")
        files.append({
            **{key: item[key] for key in ("path", "sha256", "mode", "uid", "gid")},
            "content": base64.b64encode(content).decode("ascii"),
        })
    return json.dumps({
        "sourceCommit": SOURCE_COMMIT,
        "idempotencyKey": idempotency_key,
        "files": files,
    }, sort_keys=True, separators=(",", ":"))


# The caller can execute only this reviewed program. All targets and metadata are
# revalidated on the host; none are accepted from an API caller.
REMOTE_INSTALLER = r'''
import base64,hashlib,json,os,stat,sys,tempfile
expected_commit="6df379e9ee7c848b9b0b8b64b623c25ca9b34059"
expected={
"/usr/local/libexec/re8ch-ai/re8ch-host-op":("cd5e205c13c6702e2bd41aaf547f5227722fafe748909de08ab1116ae8b5f208",493,0,0),
"/usr/local/libexec/re8ch-ai/ledger-postgrest-project":("8b1baf45c76e978a1fec44382a9b0d9c6679b75bf10e92bed9143e5b9868d349",493,0,0),
}
try:
 p=json.load(sys.stdin)
 if p.get("sourceCommit")!=expected_commit or not isinstance(p.get("idempotencyKey"),str) or not (8<=len(p["idempotencyKey"])<=128): raise ValueError()
 files=p.get("files")
 if not isinstance(files,list) or {x.get("path") for x in files}!=set(expected): raise ValueError()
 for x in files:
  path=x["path"]; digest,mode,uid,gid=expected[path]
  if (x.get("sha256"),x.get("mode"),x.get("uid"),x.get("gid"))!=(digest,mode,uid,gid): raise ValueError()
  data=base64.b64decode(x.get("content","").encode("ascii"),validate=True)
  if hashlib.sha256(data).hexdigest()!=digest: raise ValueError()
  parent=os.path.dirname(path); os.makedirs(parent,mode=0o755,exist_ok=True)
  fd,tmp=tempfile.mkstemp(prefix=".re8ch-host-release-",dir=parent)
  try:
   with os.fdopen(fd,"wb") as f: f.write(data); f.flush(); os.fsync(f.fileno())
   os.chown(tmp,uid,gid); os.chmod(tmp,mode); os.replace(tmp,path)
   dfd=os.open(parent,os.O_RDONLY|os.O_DIRECTORY)
   try: os.fsync(dfd)
   finally: os.close(dfd)
  finally:
   if os.path.exists(tmp): os.unlink(tmp)
 out=[]
 for path,(digest,mode,uid,gid) in expected.items():
  s=os.lstat(path)
  with open(path,"rb") as f: actual=hashlib.sha256(f.read()).hexdigest()
  if not stat.S_ISREG(s.st_mode) or stat.S_IMODE(s.st_mode)!=mode or s.st_uid!=uid or s.st_gid!=gid or actual!=digest: raise ValueError()
  out.append({"path":path,"sha256":actual,"mode":mode,"uid":uid,"gid":gid})
 print(json.dumps({"status":"verified","targetHost":"domain-ex","sourceCommit":expected_commit,"files":out},sort_keys=True,separators=(",",":")))
except Exception:
 print('{"status":"failed"}',file=sys.stderr); sys.exit(1)
'''.strip()


def verified_readback(stdout: str) -> dict[str, Any]:
    observed = json.loads(stdout)
    expected = {**contract(), "status": "verified"}
    if observed != expected:
        raise ValueError("host release readback differs from the reviewed contract")
    return observed
