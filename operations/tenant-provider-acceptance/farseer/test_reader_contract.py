from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent


def test_reader_proposal_is_confined_to_one_runtime_secret():
    proposal = yaml.safe_load((ROOT / "reader.yaml").read_text())
    assert (proposal["tenant"], proposal["instance"]) == ("re8ch", "farseer-db")
    group, reader = proposal["phaseOne"], proposal["phaseTwo"]
    assert "NOLOGIN" in group["attributes"]
    assert "NOINHERIT" in reader["attributes"]
    assert reader["memberships"] == [group["role"]] == ["farseer_gallery_ro"]
    assert reader["routine"] == "farseer_api.farseer_gallery_list(text,jsonb)"
    assert reader["directPrivileges"] == ["CONNECT"]
    assert reader["projection"] == {"namespace": "re8ch-farseer", "name": "farseer-gallery-reader", "key": "uri"}
    secret, role, binding = yaml.safe_load_all((ROOT / "projection.yaml").read_text())
    assert all(obj["metadata"]["namespace"] == "re8ch-farseer" for obj in (secret, role, binding))
    assert secret["metadata"]["name"] == reader["projection"]["name"]
    assert not {"stringData", "data"}.intersection(secret)
    assert role["rules"] == [{"apiGroups": [""], "resources": ["secrets"],
                             "resourceNames": ["farseer-gallery-reader"], "verbs": ["get", "patch"]}]
    assert binding["roleRef"]["name"] == role["metadata"]["name"]
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "postgresql-provider",
                                    "namespace": "tenant-infrastructure"}]


def test_preflight_is_a_single_query():
    parser = pytest.importorskip("pglast")
    sql = (ROOT / "verify.sql").read_text()
    assert sql.count("%s") == 1
    query, = parser.parse_sql(sql.replace("%s", "$1"))
    assert isinstance(query.stmt, parser.ast.SelectStmt)
    assert all(isinstance(cte.ctequery, parser.ast.SelectStmt) for cte in query.stmt.withClause.ctes)
