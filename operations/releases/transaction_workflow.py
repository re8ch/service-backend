"""Validate protected resume selection and retain digest-bound workflow evidence."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def correlation(env, *, allow_unreserved=False):
    fields = {key: env.get(key, '') for key in
              ('TRANSACTION_ID', 'TRANSACTION_DIGEST', 'TRANSACTION_ATTEMPT_ID')}
    if not any(fields.values()):
        return None
    for key, pattern in [('TRANSACTION_ID', r'txn_[0-9a-f]{64}'),
                         ('TRANSACTION_DIGEST', r'sha256:[0-9a-f]{64}'),
                         ('TRANSACTION_ATTEMPT_ID', r'attempt_[0-9a-f]{64}')]:
        if allow_unreserved and key == 'TRANSACTION_ATTEMPT_ID' and not fields[key]:
            continue
        if not re.fullmatch(pattern, fields[key]):
            raise ValueError('invalid transaction correlation')
    if fields['TRANSACTION_ID'][4:] != fields['TRANSACTION_DIGEST'][7:]:
        raise ValueError('transaction digest differs from immutable identity')
    return fields


def validate(env):
    value = correlation(env)
    if value is not None:
        if (env.get('RELEASE_MODE') != 'publish' or env.get('REVIEWED_TAKEOVER') != 'false'
                or not re.fullmatch(r'sha256:[0-9a-f]{64}', env.get('REUSE_DIGEST', ''))
                or not re.fullmatch(r'[0-9a-f]{40}', env.get('REUSE_SOURCE_COMMIT', ''))):
            raise ValueError('transaction resume requires unchanged signed artifact; no reset or takeover')
    return value


def evidence(env):
    value = correlation(env, allow_unreserved=True)
    if value is None:
        return
    root = Path(env['RUNNER_TEMP'])
    result_path = root / 'result.json'
    result = json.loads(result_path.read_text()) if result_path.exists() else None
    record = {'apiVersion': 'delivery.re8ch.com/transaction-workflow-evidence/v1alpha1',
              'transactionId': value['TRANSACTION_ID'], 'transactionDigest': value['TRANSACTION_DIGEST'],
              'attemptId': value['TRANSACTION_ATTEMPT_ID'], 'runId': env['GITHUB_RUN_ID'],
              'runAttempt': env['GITHUB_RUN_ATTEMPT'], 'repository': env['GITHUB_REPOSITORY'],
              'sourceCommit': env['GITHUB_SHA'], 'result': result,
              'outcome': 'executor-result' if result else 'unknown-before-executor-result'}
    (root / 'transaction-evidence.json').write_text(json.dumps(record, sort_keys=True)+'\n')


AUDIENCE = "https://operate.tools.re8ch.com/v1/gitops/transactions"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def protected_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open


ERROR_CODES = frozenset({'workflow_authentication_required', 'invalid_transaction_request',
    'transaction_backend_unavailable', 'transaction_journal_unavailable', 'transaction_store_unavailable',
    'transaction_journal_routing_invalid', 'invalid_transaction_body_size', 'not_found'})


def callback(env, action, *, open_url=None, clock=time.monotonic, sleep=time.sleep):
    open_url = open_url or protected_opener()
    value = correlation(env, allow_unreserved=action == "execute-start")
    if value is None:
        return
    if action not in {"execute-start", "result", "verify"}:
        raise ValueError("unsupported transaction checkpoint")
    payload = {"action": action, "transactionDigest": value["TRANSACTION_DIGEST"],
               "attemptId": value["TRANSACTION_ATTEMPT_ID"]}
    if action == "verify":
        payload.pop("attemptId")
    if action == "result":
        path = Path(env["RUNNER_TEMP"]) / "result.json"
        outcome = "partial-or-unknown"
        if path.exists():
            result = json.loads(path.read_text())
            # Only a complete executor result can release the mutation reservation.
            # Pre-executor errors and all failed/rollback outcomes remain unknown.
            if (result.get("outcome") in {"applied", "healthy"}
                    and result.get("approvedDigest") == env.get("REUSE_DIGEST")
                    and re.fullmatch(r"sha256:[0-9a-f]{64}", env.get("REUSE_DIGEST", ""))):
                outcome = "applied"
        payload["outcome"] = outcome
    try:
        separator = "&" if "?" in env["ACTIONS_ID_TOKEN_REQUEST_URL"] else "?"
        request = urllib.request.Request(
            env["ACTIONS_ID_TOKEN_REQUEST_URL"] + separator + urllib.parse.urlencode({"audience": AUDIENCE}),
            headers={"Authorization": "Bearer " + env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
        with open_url(request, timeout=15) as response:
            token = json.load(response)["value"]
        request = urllib.request.Request(
            AUDIENCE + "/" + value["TRANSACTION_ID"] + "/checkpoints",
            data=json.dumps(payload).encode(), method="POST",
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        deadline = clock() + 180
        while True:
            with open_url(request, timeout=15) as response:
                status = getattr(response, 'status', 200)
                acknowledgement = json.load(response)
            if action != "verify" or status != 202:
                break
            if clock() >= deadline:
                raise ValueError("consumer verification remains pending")
            # The same immutable attempt polls one existing conformance Run;
            # it never starts a replacement Job after an uncertain response.
            sleep(min(3, max(0, deadline - clock())))
        if action == "execute-start" and env.get("GITHUB_ENV"):
            attempt = (acknowledgement.get("attemptId") or acknowledgement.get("attempt", {}).get("id")
                       or (acknowledgement.get("attempts") or [{}])[-1].get("id"))
            if not isinstance(attempt, str) or not re.fullmatch(r"attempt_[0-9a-f]{64}", attempt):
                raise ValueError("missing reserved attempt acknowledgement")
            with Path(env["GITHUB_ENV"]).open("a") as handle:
                handle.write("TRANSACTION_ATTEMPT_ID=" + attempt + "\n")
    except Exception:
        raise ValueError("transaction checkpoint unavailable; inspect status before retry") from None


def unified_validate(env, root=Path(".")):
    if env.get("CONTRACT") != "contracts/releases/api-conformance-runner-projection.yaml":
        raise ValueError("unified transaction path requires the reviewed sandbox ReleaseContract")
    selected = env.get("REUSE_DIGEST", "") or env.get("REUSE_SOURCE_COMMIT", "")
    if selected and (not re.fullmatch(r"sha256:[0-9a-f]{64}", env.get("REUSE_DIGEST", ""))
                     or not re.fullmatch(r"[0-9a-f]{40}", env.get("REUSE_SOURCE_COMMIT", ""))):
        raise ValueError("reuse requires an immutable digest and certified source commit")
    value = correlation(env)
    if (selected or value) and (env.get("ROLLBACK_DRILL") != "false" or env.get("ROLLBACK_AUTHORIZATION")):
        raise ValueError("transaction resume cannot select rollback or canary mutation")
    if value and not selected:
        raise ValueError("transaction resume cannot rebuild its signed artifact")
    validate_closure(env, root)


def validate_closure(env, root=Path(".")):
    import yaml
    contract = yaml.safe_load((root / env["CONTRACT"]).read_text())
    release_id = contract["metadata"]["name"]
    path = root / "operations/releases/transaction-closures" / (release_id + ".json")
    if not path.exists():
        if env.get("TRANSACTION_REQUIRED") == "true":
            raise ValueError("reviewed release dependency closure is missing")
        return
    from dependency_closure import Resolver, canonical, digest
    config = json.loads(path.read_text())
    from transaction_consumer import consumer_expectation
    expected_consumer = consumer_expectation(config)
    if set(config) != {"selectedContract", "nodes", "scope", "consumerExpectation"}:
        raise ValueError("invalid reviewed dependency closure configuration")
    scope = config["scope"]
    target = contract["spec"]["target"]
    if (scope.get("cluster") != target["cluster"] or scope.get("namespace") != target["namespace"]
            or scope.get("organization") != "admin"):
        raise ValueError("reviewed closure scope differs from release target")
    if config["nodes"][config["selectedContract"]]["valueDigest"] != digest(canonical(contract)):
        raise ValueError("reviewed closure contract digest differs")
    # This validates immutable graph structure before approval. It is deliberately
    # not a live compatibility claim; the final lock is bound after OCI publication.
    Resolver(lambda key: canonical(config["nodes"][key])).resolve(
        config["selectedContract"], "sha256:" + "0" * 64, scope)


def registration_inputs(env, root=Path(".")):
    import yaml
    contract = yaml.safe_load((root / env["CONTRACT"]).read_text())
    release_id = contract["metadata"]["name"]
    config_path = root / "operations/releases/transaction-closures" / (release_id + ".json")
    if not config_path.exists():
        if env.get("TRANSACTION_REQUIRED") == "true":
            raise ValueError("reviewed release dependency closure is missing")
        return None
    from dependency_closure import Resolver, canonical, digest
    config = json.loads(config_path.read_text())
    from transaction_consumer import consumer_expectation
    expected_consumer = consumer_expectation(config)
    if set(config) != {"selectedContract", "nodes", "scope", "consumerExpectation"}:
        raise ValueError("invalid reviewed dependency closure configuration")
    scope = config["scope"]
    target = contract["spec"]["target"]
    if (scope.get("cluster") != target["cluster"] or scope.get("namespace") != target["namespace"]
            or scope.get("organization") != "admin"):
        raise ValueError("reviewed closure scope differs from release target")
    metadata = json.loads(Path(env["BUNDLE_METADATA"]).read_text())
    artifact_digest = env["OCI_DIGEST"]
    lock = Resolver(lambda key: canonical(config["nodes"][key])).resolve(
        config["selectedContract"], artifact_digest, scope)
    contract_digest = digest(canonical(contract))
    if config["nodes"][config["selectedContract"]]["valueDigest"] != contract_digest:
        raise ValueError("reviewed closure contract digest differs")
    provenance = contract["spec"]["provenance"]
    source_commit = env.get("ARTIFACT_SOURCE_COMMIT") or env["GITHUB_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise ValueError("certified artifact source commit required")
    return {"releaseId": release_id, "clusterRef": target["cluster"], "namespace": target["namespace"],
            "clusterBindingDigest": scope["clusterBindingDigest"],
            "authority": contract["spec"].get("authorityDomain", "api-conformance"), "contractDigest": contract_digest,
            "artifact": {"reference": env["OCI_REFERENCE"] + "@" + artifact_digest,
                         "payloadDigest": metadata["payloadDigest"], "sourceCommit": source_commit,
                         "signer": provenance["signer"], "issuer": provenance["issuer"]},
            "dependencyLockDigest": lock["lockDigest"], "inventory": metadata["inventory"],
            "consumerExpectation": expected_consumer}


def register(env, *, root=Path("."), open_url=None):
    inputs = registration_inputs(env, root)
    if inputs is None:
        return
    from unified_bundle import canonical
    transaction_digest = "sha256:" + hashlib.sha256(canonical({"tenant": "admin", "inputs": inputs})).hexdigest()
    transaction_id = "txn_" + transaction_digest[7:]
    record = {"apiVersion": "delivery.re8ch.com/transaction-registration-evidence/v1alpha1",
              "transactionId": transaction_id, "transactionDigest": transaction_digest,
              "artifact": inputs["artifact"], "registrationOutcome": "not-submitted"}
    def retain():
        if env.get("RUNNER_TEMP"):
            (Path(env["RUNNER_TEMP"]) / "transaction-registration-evidence.json").write_text(json.dumps(record, sort_keys=True) + "\n")
    retain()
    open_url = open_url or protected_opener()
    phase, token = "request-oidc", None
    try:
        separator = "&" if "?" in env["ACTIONS_ID_TOKEN_REQUEST_URL"] else "?"
        request = urllib.request.Request(
            env["ACTIONS_ID_TOKEN_REQUEST_URL"] + separator + urllib.parse.urlencode({"audience": AUDIENCE}),
            headers={"Authorization": "Bearer " + env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
        with open_url(request, timeout=15) as response:
            token = json.load(response)["value"]
        if not isinstance(token, str) or not token or len(token)>32768:
            raise ValueError("invalid workflow credential response")
        phase = "submit-registration"
        record.update(registrationOutcome="unknown", phase=phase)
        retain()  # A response can be lost after a durable idempotent registration.
        request = urllib.request.Request(AUDIENCE, data=json.dumps({"inputs": inputs}).encode(), method="POST",
                                         headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with open_url(request, timeout=15) as response:
            result = json.load(response)
        phase = "validate-acknowledgement"
        if result.get("transactionId") != transaction_id or result.get("transactionDigest") != transaction_digest:
            raise ValueError("invalid transaction registration acknowledgement")
        state = result.get("state")
        states = {"Draft", "Validated", "Signed", "AwaitingPrerequisite", "ReadyToExecute", "AwaitingApproval",
                  "Executing", "Applied", "ReadBackVerified", "ConsumerVerified", "OutcomeUnknown"}
        phase = "export-acknowledgement"
        record.update(registrationOutcome="acknowledged", phase=phase, state=state if isinstance(state, str) and state in states else "unknown")
        retain()
        with Path(env["GITHUB_OUTPUT"]).open("a") as handle:
            handle.write("transaction-id=" + transaction_id + "\n")
            handle.write("transaction-digest=" + transaction_digest + "\n")
        if env.get("REGISTER_EXPORT_ENV") == "true":
            with Path(env["GITHUB_ENV"]).open("a") as handle:
                handle.write("TRANSACTION_ID=" + transaction_id + "\n")
                handle.write("TRANSACTION_DIGEST=" + transaction_digest + "\n")
    except Exception as error:
        record["phase"] = phase
        if isinstance(error, urllib.error.HTTPError):
            record["httpStatus"] = error.code
            try:
                body = json.loads(error.read(4096))
                if isinstance(body, dict) and body.get("error") in ERROR_CODES:
                    record["code"] = body["error"]
            except Exception:
                pass
        retain()
        details = ", ".join(key + "=" + str(record[key]) for key in ("phase", "httpStatus", "code") if key in record)
        raise ValueError("transaction registration unavailable (" + details + "); inspect " + transaction_id + " before retry") from None
    finally:
        token = None


if __name__ == '__main__':
    command = sys.argv[1]
    if command in {"execute-start", "result", "verify"}:
        callback(os.environ, command)
    else:
        {"validate": validate, "evidence": evidence, "register": register, "closure": validate_closure, "unified-validate": unified_validate}[command](os.environ)
