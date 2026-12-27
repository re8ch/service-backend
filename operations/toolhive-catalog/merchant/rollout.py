"""Run both merchant entry builds and private deployments in one Catalog session."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import quote

import auth
import register
import workload


def save(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as fp:
        json.dump(data, fp, sort_keys=True)
        fp.flush()
        os.fsync(fp.fileno())
    tmp.replace(path)


def report(slot, state, **fields):
    print(json.dumps(dict(account=slot, state=state, **fields)), flush=True)


@contextmanager
def locked(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    owner = directory.stat()
    if directory.is_symlink() or owner.st_uid != os.getuid() or owner.st_mode & 0o077:
        raise ValueError("private receipt directory required")
    with (directory / "rollout.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def receipt_path(directory, slot, body):
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    return directory / f"{slot}-{digest}.json"


def rollout(call, source, directory, timeout=1200, delay=15):
    actor = register.manager(call)
    plans = {s: workload.build_request(s, source) for s in register.SLOTS}
    if not all(register.existing(call, register.draft(s)) for s in register.SLOTS):
        raise ValueError("both paused drafts required")
    with locked(directory):
        end = time.monotonic() + timeout
        rows = {}
        paths = {}
        for slot, body in plans.items():
            path = receipt_path(directory, slot, body)
            paths[slot] = path
            state = json.loads(path.read_bytes()) if path.exists() else {}
            rows[slot] = state
            if not path.exists():
                if register.manager(call) != actor:
                    raise ValueError("identity changed")
                # Once submitted, an unknown outcome requires independent readback.
                save(path, {"submitted": True})
                item = workload.receipt(call("/builds", body), slot)
                state["operationId"] = item["operationId"]
                save(path, state)
            if not workload.BUILD_ID.fullmatch(state.get("operationId", "")):
                report(slot, "submission-unverified")
                raise ValueError("recover the operation before proceeding")
            report(slot, "build", operationId=state["operationId"])

        while True:
            pending = False
            for slot, row in rows.items():
                if "imageRef" in row:
                    continue
                op = row["operationId"]
                ref = quote(plans[slot]["serviceRef"], safe="")
                item = workload.receipt(call(f"/builds/{op}?serviceRef={ref}"), slot, op)
                report(slot, item["state"])
                if item["state"] in ("Failed", "Cancelled"):
                    raise ValueError("build did not succeed")
                if item["state"] == "Ready":
                    row["imageRef"] = item["imageRef"]
                    save(paths[slot], row)
                else:
                    pending = True
            if not pending:
                break
            if time.monotonic() >= end:
                raise TimeoutError
            time.sleep(delay)

        for slot, row in rows.items():
            if row.get("deploymentRequested"):
                continue
            if register.manager(call) != actor:
                raise ValueError("identity changed")

            def tracked(path, body=None):
                if path == "/workloads/deploy":
                    row["deploymentRequested"] = True
                    save(paths[slot], row)
                return call(path, body)

            result = workload.run(tracked, slot, "deploy", operation=row["operationId"],
                                  expected_image=row["imageRef"])
            report(slot, "deployment-submitted", imageRef=result["imageRef"])

        pending = set(register.SLOTS)
        while pending:
            for slot in sorted(pending):
                plan = register.plan(slot)
                expected = plan["getWorkloadStatus"]
                status = call("/workloads/status", expected)
                revision = status.get("revision", {})
                if (any(status.get(k) != v for k, v in expected.items())
                        or status.get("name") != plan["workloadName"]
                        or revision.get("image") != rows[slot]["imageRef"]
                        or revision.get("port") != workload.PORT):
                    raise ValueError("wrong workload identity or revision")
                if status.get("ready") is True and status.get("paused") is False:
                    pending.remove(slot)
                    report(slot, "workload-ready", name=status["name"], imageRef=rows[slot]["imageRef"])
            if pending:
                if time.monotonic() >= end:
                    raise TimeoutError
                time.sleep(delay)
        if register.manager(call) != actor:
            raise ValueError("identity changed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--receipts", type=Path, default=Path.home()/".local/state/re8ch/merchant-5970")
    args = parser.parse_args()
    try:
        for slot in register.SLOTS:
            workload.build_request(slot, args.source)
        rollout(register.api(auth.login()), args.source, args.receipts)
    except (auth.AuthError, register.CatalogError) as exc:
        sys.exit(str(exc))
    except (ValueError, TypeError, KeyError, AttributeError, OSError, http.client.HTTPException):
        sys.exit("Unverified Catalog result. Preserve the receipt directory and inspect the recorded operation.")


if __name__ == "__main__":
    main()
