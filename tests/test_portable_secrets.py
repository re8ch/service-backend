from pathlib import Path

import pytest

from operations.security.portable_secrets import (
    ENCRYPTED_REGEX,
    GENERATED_DOMAIN_HEADERS,
    Rejected,
    validate_document,
    validate_path,
)


RECIPIENT = "age1repositoryowned"
PATH = Path("clusters/re8ch/secrets/example.sops.yaml")


def secret(*, recipient=RECIPIENT, recipients=None, encrypted_regex=ENCRYPTED_REGEX):
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "example", "namespace": "example"},
        "stringData": {"token": "ENC[AES256_GCM,data:ciphertext]"},
        "sops": {
            "age": recipients if recipients is not None else [{"recipient": recipient}],
            "encrypted_regex": encrypted_regex,
        },
    }


def test_accepts_repository_owned_ciphertext():
    validate_document(secret(), RECIPIENT, PATH)


def test_accepts_empty_opaque_placeholder_without_sops():
    document = {
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
        "metadata": {"name": "example", "namespace": "example"},
    }
    validate_document(document, RECIPIENT, Path("clusters/re8ch/secrets/example.yaml"))


def test_rejects_empty_non_opaque_placeholder_without_sops():
    document = {
        "apiVersion": "v1", "kind": "Secret", "type": "kubernetes.io/tls",
        "metadata": {"name": "example", "namespace": "example"},
    }
    with pytest.raises(Rejected, match="must be a .sops.yaml"):
        validate_document(document, RECIPIENT, Path("clusters/re8ch/secrets/example.yaml"))


def test_rejects_plaintext_secret():
    document = secret()
    document["stringData"]["token"] = "plaintext"
    with pytest.raises(Rejected, match="plaintext"):
        validate_document(document, RECIPIENT, PATH)


def test_rejects_legacy_recipient():
    with pytest.raises(Rejected, match="repository recipient"):
        validate_document(secret(recipient="age1sharedlegacy"), RECIPIENT, PATH)


def test_rejects_recipient_fanout():
    with pytest.raises(Rejected, match="exactly one"):
        validate_document(
            secret(recipients=[{"recipient": RECIPIENT}, {"recipient": "age1other"}]),
            RECIPIENT,
            PATH,
        )


def test_rejects_missing_encrypted_field_boundary():
    with pytest.raises(Rejected, match="data\\|stringData"):
        validate_document(secret(encrypted_regex="^data$"), RECIPIENT, PATH)


def test_rejects_plain_yaml_secret():
    with pytest.raises(Rejected, match="must be a .sops.yaml"):
        validate_document(secret(), RECIPIENT, Path("clusters/re8ch/secrets/example.yaml"))


def test_generated_domain_bundle_defers_to_source_secret_validation(tmp_path):
    bundle = tmp_path / "resources.yaml"
    for header in GENERATED_DOMAIN_HEADERS:
        bundle.write_text(header + "apiVersion: v1\nkind: Secret\n")
        validate_path(bundle, RECIPIENT)


def test_helm_template_defers_to_rendered_resource_validation(tmp_path):
    chart = tmp_path / "chart"
    template = chart / "templates" / "resource.yaml"
    template.parent.mkdir(parents=True)
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: example\nversion: 0.1.0\n")
    template.write_text("{{- if .Values.enabled }}\nkind: Secret\n{{- end }}\n")
    validate_path(template, RECIPIENT)
