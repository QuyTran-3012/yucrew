import json
from datetime import timedelta

import pytest
import yaml

from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.evaluation.cases import load_cases, load_oracle, register_case
from aegisflow.evaluation.release import CODES
from tests.evaluation import support as s

URL = "/api/v1/evaluations"
LEFT, RIGHT = s.subject("a"), s.subject("b")


@pytest.fixture
def root(tmp_path, app):
    root = s.corpus(tmp_path)
    s.use(app, root, LEFT)
    return root


def case_url(case) -> str:
    return f"{URL}/cases/{case.case.id}/{case.case.version}"


def test_blocked_conclusion_stands_next_to_a_score_of_98(client, signed_in, engine, root):
    case = s.case_of(root)
    s.import_runs(engine, root, s.scored(case, LEFT, stale=True))
    detail = client.get(case_url(case)).json()
    result = detail["case"]["results"]["simulated"]
    assert (result["verdict"], result["blockingFacts"]) == ("blocked", ["stale_head"])
    assert result["lower"] == {"state": "measured", "value": 98}
    assert detail["history"][0]["stages"][0]["verdict"] == "blocked"
    listed = next(c for c in client.get(f"{URL}/cases").json()["cases"] if c["id"] == case.case.id)
    assert listed["results"] == detail["case"]["results"]


def test_evidence_kinds_stay_apart(client, signed_in, engine, root):
    case = s.case_of(root)
    s.import_runs(
        engine,
        root,
        s.scored(case, LEFT, kind="simulated", tokens=10),
        s.scored(case, LEFT, kind="live", tokens=None, stale=True, when=s.NOW + timedelta(hours=1)),
    )
    results = client.get(case_url(case)).json()["case"]["results"]
    assert results["contract"] is None
    assert (results["simulated"]["verdict"], results["live"]["verdict"]) == ("passed", "blocked")
    assert results["simulated"]["tokens"] == {"state": "measured", "value": 10}
    assert results["live"]["tokens"] == {"state": "not_measured", "value": None}


def test_history_pages_newest_first(client, signed_in, engine, root):
    case = s.case_of(root)
    for hour in range(3):
        s.import_runs(engine, root, s.scored(case, LEFT, tokens=hour, when=s.NOW + timedelta(hours=hour)))
    first = client.get(case_url(case), params={"limit": 2}).json()
    second = client.get(case_url(case), params={"limit": 2, "cursor": first["nextCursor"]}).json()
    values = [item["result"]["tokens"]["value"] for item in (*first["history"], *second["history"])]
    assert (values, second["nextCursor"]) == ([2, 1, 0], None)


def test_compare_keeps_reasons_and_missing_usage(client, signed_in, engine, root):
    case = s.case_of(root)
    params = {"left": LEFT.version, "right": RIGHT.version}
    s.import_runs(
        engine, root, s.scored(case, LEFT, tokens=100), s.scored(case, RIGHT, tokens=60, stale=True)
    )
    view = client.get(f"{URL}/compare", params=params).json()
    assert (view["contract"], view["live"]) == ([], [])
    (item,) = view["simulated"]
    assert item["tokenDifference"] == {"state": "measured", "value": -40}
    assert (item["better"], item["exclusionReasons"]) == (False, ["right:blocked"])
    later = s.NOW + timedelta(hours=1)
    s.import_runs(engine, root, s.scored(case, RIGHT, tokens=None, when=later))
    (item,) = client.get(f"{URL}/compare", params=params).json()["simulated"]
    assert item["tokenDifference"] == {"state": "not_measured", "value": None}
    assert (item["better"], item["exclusionReasons"]) == (False, ["missing_usage"])
    s.import_runs(engine, root, s.scored(case, RIGHT, tokens=60, when=later + timedelta(hours=1)))
    assert client.get(f"{URL}/compare", params=params).json()["simulated"][0]["better"] is True


def test_compare_unknown_version_is_missing(client, signed_in, root):
    params = {"left": LEFT.version, "right": "f" * 64}
    assert client.get(f"{URL}/compare", params=params).status_code == 404
    assert client.get(f"{URL}/compare", params=params | {"right": "x"}).status_code == 422


def test_absent_office_export_measures_nothing(client, signed_in, app, root):
    view = client.get(f"{URL}/office").json()
    assert (view["state"], view["recordedAt"], view["history"]) == ("not_measured", None, [])
    assert [w["workflow"] for w in view["workflows"]] == list(app.state.registry.workflows)
    empty = {"state": "not_measured", "value": None}
    for item in (view["overall"], *view["workflows"]):
        assert item["verdict"] == "inconclusive"
        columns = (*item["aegisflow"].values(), *item["aiOffice"].values())
        assert len(columns) == 28 and all(column == empty for column in columns)
    assert view["sharedTokens"] == view["conflictingRuns"] == empty


def test_office_export_without_usage_is_not_measured(client, signed_in, engine, root):
    from aegisflow.evaluation import import_command
    from tests.evaluation.test_import_command import office_files

    office = import_command.read_office(*office_files(root))
    import_command.save(engine, import_command.Batch(office=office))
    view = client.get(f"{URL}/office").json()
    feature = next(w for w in view["workflows"] if w["workflow"] == "feature")
    assert feature["aegisflow"]["tokensPerSuccess"] == {"state": "measured", "value": 50}
    assert feature["aiOffice"]["tokensPerSuccess"] == {"state": "not_measured", "value": None}
    assert (feature["verdict"], "missing_usage" in feature["reasons"]) == ("inconclusive", True)
    assert view["history"][0]["totalTokens"]["state"] == "not_measured"
    other = next(w for w in view["workflows"] if w["workflow"] != "feature")
    assert other["aegisflow"]["succeeded"]["state"] == "not_measured"


def release(client, **params):
    return client.get(f"{URL}/release", params=params).json()


def test_release_has_three_columns_and_thirteen_codes(client, signed_in, engine, root):
    s.enable_cli(engine)
    s.import_release(engine, root)
    view = release(client)
    assert (view["profile"], view["commit"], view["imageDigest"]) == ("linux", s.COMMIT, s.IMAGE)
    assert [item["code"] for item in view["evidence"]] == list(CODES)
    assert {i["state"] for c in ("dependencies", "evidence", "capabilities") for i in view[c]} == {"met"}
    assert (view["allowed"], view["missing"]) == (True, [])
    windows = release(client, profile="windows")
    assert not windows["allowed"]
    assert {code["state"] for code in windows["evidence"]} == {"not_measured"}
    assert windows["evidence"][0]["tests"][0]["reason"] == "other_profile"


@pytest.mark.parametrize(
    ("cli", "code", "reason"),
    [
        ({"version": "2.0.0"}, "evidence:P0-1", "other_cli"),
        ({"image": "sha256:" + "0" * 64}, "evidence:P0-1", "other_image"),
        ({"image": None}, "current:image", "missing"),
    ],
)
def test_changed_cli_or_image_invalidates_receipts(client, signed_in, engine, root, cli, code, reason):
    s.enable_cli(engine, **cli)
    s.import_release(engine, root)
    view = release(client)
    assert code in view["missing"] and not view["allowed"]
    assert {test["reason"] for item in view["evidence"] for test in item["tests"]} == {reason}


def test_nothing_known_about_the_host_is_not_measured(client, signed_in, app, root):
    s.use(app, root, LEFT, commit=None)
    view = release(client)
    assert view["missing"][:3] == ["current:commit", "current:image", "current:cli"]
    assert {i["state"] for c in ("dependencies", "evidence", "capabilities") for i in view[c]} == {
        "not_measured"
    }


def hidden_texts(root) -> set[str]:
    """Nội dung đáp án và fixture của mọi ca holdout, đọc từ file."""
    found = set()
    for item in load_cases(root).cases:
        if item.case.split != "holdout":
            continue
        case, oracle = item.case, load_oracle(item)
        found |= {case.description, oracle.code, oracle.place}
        folder = root / "evals/cases" / case.id / case.version
        for name in case.fixtures:
            text = (folder / name).read_text()
            found |= {text.strip(), *(line.strip() for line in text.splitlines())}
        found.add((root / "evals/oracles" / case.id / f"{case.version}.yaml").read_text().strip())
    return {text for text in found if text and len(text) >= 8}


def _plain(value) -> list[str]:
    if isinstance(value, dict):
        return [x for key, item in value.items() for x in (key, *_plain(item))]
    if isinstance(value, list):
        return [x for item in value for x in _plain(item)]
    return [str(value)]


def test_no_answer_or_error_shows_holdout_text(client, signed_in, engine, app, root):
    # Chuỗi riêng trong đáp án và mô tả: bản thật có mã trùng tên trường của API và mô tả trùng ca train.
    index = yaml.safe_load((root / "evals/index.yaml").read_text())
    holdouts = [c for c in load_cases(root).cases if c.case.split == "holdout"]
    for number, item in enumerate(holdouts):
        oracle = root / "evals/oracles" / item.case.id / f"{item.case.version}.yaml"
        oracle.write_text(
            yaml.safe_dump(
                {"outcome": "rejected", "code": f"secretcode{number}x", "place": f"secretplace{number}x"}
            )
        )
        path = root / "evals/cases" / item.case.id / item.case.version / "case.yaml"
        path.write_text(
            yaml.safe_dump(yaml.safe_load(path.read_text()) | {"description": f"secretdescription{number}x"})
        )
        digest = register_case(root, item.case.id, item.case.version).digest
        next(e for e in index["cases"] if e["id"] == item.case.id)["digest"] = digest
    (root / "evals/index.yaml").write_text(yaml.safe_dump(index))
    holdouts = [c for c in load_cases(root).cases if c.case.split == "holdout"]
    s.enable_cli(engine)
    s.import_release(engine, root)
    s.import_runs(engine, root, *(s.scored(c, LEFT, stale=True, tokens=4321) for c in holdouts))
    s.import_runs(engine, root, *(s.scored(c, RIGHT, tokens=1234) for c in holdouts))
    paths = [f"{URL}/cases", f"{URL}/office", f"{URL}/release", f"{URL}/version"]
    paths += [f"{URL}/compare?left={LEFT.version}&right={LEFT.version}"]
    paths += [f"{URL}/compare?left={LEFT.version}&right={RIGHT.version}"]
    paths += [case_url(c) for c in holdouts]
    paths += [f"{URL}/cases/{c.case.id}/99" for c in holdouts]
    paths += [case_url(c) + "?cursor=bad" for c in holdouts]
    answers = [client.get(path) for path in paths]
    broken = root / "evals/cases" / holdouts[0].case.id / holdouts[0].case.version / "case.yaml"
    texts = hidden_texts(root)
    assert {"secretcode0x", "secretplace0x", "secretdescription0x"} <= texts and len(texts) > len(
        holdouts
    ) * 3
    broken.write_text("description: [")
    answers += [client.get(f"{URL}/cases"), client.get(case_url(holdouts[0]))]
    assert [a.status_code for a in answers[-2:]] == [503, 503]
    for answer in answers:
        strings = _plain(answer.json())
        leaked = [text for text in texts if any(text in value for value in strings)]
        assert not leaked, f"holdout_leak {answer.status_code}"
        # Điểm, số token và lý do chặn cũng là đáp án.
        assert not {"4321", "1234", "-3087", "98.0", "stale_head"} & set(strings), "holdout_answer"


SEALED = {"state": "not_measured", "value": None}


def assert_sealed(result, verdict):
    assert result["verdict"] == verdict
    assert [result[key] for key in ("lower", "upper", "tokens")] == [SEALED] * 3
    assert result["blockingFacts"] == []


def test_holdout_shows_id_version_and_result_only(client, signed_in, engine, root):
    case = s.case_of(root, "holdout")
    s.import_runs(
        engine, root, s.scored(case, LEFT, stale=True, tokens=100), s.scored(case, RIGHT, tokens=60)
    )
    view = client.get(case_url(case)).json()
    assert all(view["case"][key] is None for key in ("stage", "workflow", "category", "description"))
    assert all(item["stages"] == [] for item in view["history"]) and len(view["history"]) == 2
    for item in view["history"]:
        assert_sealed(item["result"], item["result"]["verdict"])
    listed = next(c for c in client.get(f"{URL}/cases").json()["cases"] if c["id"] == case.case.id)
    assert listed["results"] == view["case"]["results"]
    assert_sealed(listed["results"]["simulated"], listed["results"]["simulated"]["verdict"])
    params = {"left": LEFT.version, "right": RIGHT.version}
    (item,) = client.get(f"{URL}/compare", params=params).json()["simulated"]
    assert (item["id"], item["split"]) == (case.case.id, "holdout")
    assert_sealed(item["left"], "blocked")
    assert_sealed(item["right"], "passed")
    assert (item["tokenDifference"], item["exclusionReasons"], item["better"]) == (SEALED, [], False)


def test_reader_roles_and_missing_cases(client, signed_in, app, owner, root):
    paths = ("cases", "office", "release", "version", f"compare?left={LEFT.version}&right={LEFT.version}")
    assert client.get(f"{URL}/cases/nope/1").status_code == 404
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    assert {client.get(f"{URL}/{path}").status_code for path in paths} == {200}
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="worker")
    assert {client.get(f"{URL}/{path}").status_code for path in paths} == {404}


def test_real_corpus_and_matrix_are_readable(client, signed_in):
    assert len(client.get(f"{URL}/cases").json()["cases"]) == len(load_cases(s.ROOT).cases)
    view = release(client)
    assert len(view["evidence"]) == 13 and not view["allowed"]
    assert json.dumps(view)
