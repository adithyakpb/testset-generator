"""Project-settings layer tests (design/08 §8.6): schema defaults + unknown-key
rejection, API GET/PUT merge semantics, and job precedence (job > project >
default) via jobs.resolve_effective.

All app imports are function-level: importing app.db binds the DATABASE_URL
env var at import time, and this file must not race test_api's temp-DB setup.
"""
import io

from fastapi.testclient import TestClient


def client():
    import os
    import tempfile
    os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/t.db"
    from app.main import app
    return TestClient(app).__enter__()  # enter ctx so startup (init_db; demo seed only if SEED_DEMO) runs


def wait_job(client, job_id, timeout=30):
    import time
    for _ in range(timeout * 10):
        r = client.get(f"/v1/jobs/{job_id}").json()
        if r["status"] in ("succeeded", "failed"):
            return r
        time.sleep(0.1)
    raise AssertionError("job timeout")


def _mk_project(c, name="settings-test"):
    r = c.post("/v1/projects", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ---- schema unit tests ----

def test_schema_defaults():
    from app.settings_schema import DEFAULTS
    assert set(DEFAULTS) == {"ingest", "anonymize", "analyze", "generation", "transform", "export", "privacy"}
    assert DEFAULTS["ingest"]["max_record_chars"] == 8000
    assert DEFAULTS["anonymize"]["entity_types"] == ["email", "phone", "card", "name", "date"]
    assert DEFAULTS["analyze"]["ngram_range"] == [1, 3]
    assert DEFAULTS["analyze"]["embedding_backend"] == "auto"
    assert DEFAULTS["generation"]["count"] == 5 and DEFAULTS["generation"]["use_llm"] is True
    assert DEFAULTS["transform"]["preset"] == "moderate" and DEFAULTS["transform"]["cmd_tolerance"] == 0.25
    # ops defaults mirror transforms.PRESETS["moderate"]
    assert DEFAULTS["transform"]["ops"]["typos"] == {"probability": 1.0, "intensity": 0.15}
    assert DEFAULTS["transform"]["ops"]["grammar"] == {"probability": 0.5, "intensity": 0.5}
    assert DEFAULTS["transform"]["ops"]["mangle"] == {"probability": 0.6, "intensity": 0.6}
    assert DEFAULTS["export"]["default_format"] == "jsonl"


def test_schema_rejects_unknown_keys():
    import pytest
    from pydantic import ValidationError

    from app.settings_schema import ProjectSettings
    with pytest.raises(ValidationError):
        ProjectSettings.model_validate({"bogus_group": {}})
    with pytest.raises(ValidationError):
        ProjectSettings.model_validate({"analyze": {"bogus": 1}})
    with pytest.raises(ValidationError):
        ProjectSettings.model_validate({"transform": {"ops": {"typos": {"nope": 1}}}})


def test_resolve_deep_merges_over_defaults():
    from app.settings_schema import DEFAULTS, resolve
    assert resolve({}) == DEFAULTS
    resolved = resolve({"transform": {"ops": {"typos": {"probability": 0.9}}}})
    assert resolved["transform"]["ops"]["typos"]["probability"] == 0.9
    # sibling fields keep their defaults (deep merge, not group replacement)
    assert resolved["transform"]["ops"]["typos"]["intensity"] == DEFAULTS["transform"]["ops"]["typos"]["intensity"]
    assert resolved["ingest"] == DEFAULTS["ingest"]
    assert DEFAULTS["transform"]["ops"]["typos"]["probability"] == 1.0  # DEFAULTS not mutated


def test_resolve_migrates_legacy_flat_keys():
    from app.settings_schema import resolve
    resolved = resolve({"default_cmd": 0.35, "preset": "moderate"})  # demo project's stored doc
    assert resolved["generation"]["cmd"] == 0.35
    assert resolved["transform"]["preset"] == "moderate"
    assert resolve({"use_llm": False})["generation"]["use_llm"] is False


# ---- resolve_effective precedence (unit) ----

def test_resolve_effective_precedence():
    from app.jobs import resolve_effective
    from app.settings_schema import DEFAULTS
    # default <- project <- job
    assert resolve_effective({}, {})["generation"]["count"] == 5
    assert resolve_effective({"generation": {"count": 10}}, {})["generation"]["count"] == 10
    assert resolve_effective({"generation": {"count": 10}}, {"count": 2})["generation"]["count"] == 2
    # None job values mean "not specified" and never override
    eff = resolve_effective({"generation": {"register": "polite-formal"}}, {"register": None})
    assert eff["generation"]["register"] == "polite-formal"
    # messiness aliases the transform preset; job-level wins
    assert resolve_effective({}, {"messiness": "heavy"})["transform"]["preset"] == "heavy"
    eff = resolve_effective({"transform": {"preset": "mild"}}, {"messiness": "heavy"})
    assert eff["transform"]["preset"] == "heavy" and eff["generation"]["messiness"] == "heavy"
    # project-level: explicit transform.preset outranks the generation.messiness alias
    assert resolve_effective({"transform": {"preset": "heavy"}}, {})["transform"]["preset"] == "heavy"
    eff = resolve_effective({"generation": {"messiness": "heavy"}}, {})
    assert eff["transform"]["preset"] == "heavy"
    eff = resolve_effective({"transform": {"preset": "mild"}, "generation": {"messiness": "heavy"}}, {})
    assert eff["transform"]["preset"] == "mild"
    # use_llm drives both stages
    eff = resolve_effective({"transform": {"use_llm": True}}, {"use_llm": False})
    assert eff["generation"]["use_llm"] is False and eff["transform"]["use_llm"] is False
    # job-only keys pass through; other groups resolve normally
    eff = resolve_effective({"analyze": {"top_k": 30}}, {"intent_ids": ["int_1"], "seed": 7, "mode": "single_turn"})
    assert eff["intent_ids"] == ["int_1"] and eff["seed"] == 7 and eff["mode"] == "single_turn"
    assert eff["analyze"]["top_k"] == 30 and eff["analyze"]["min_term_freq"] == 2
    # unknown project keys are rejected, not ignored
    import pytest
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        resolve_effective({"bogus": True}, {})
    with pytest.raises(ValidationError):
        resolve_effective({}, {"count": "six"})  # bad job value fails loudly
    assert DEFAULTS["generation"]["count"] == 5  # helper never mutates DEFAULTS


# ---- API tests ----

def test_get_settings_resolved_shape():
    c = client()
    pid = _mk_project(c)
    r = c.get(f"/v1/projects/{pid}/settings")
    assert r.status_code == 200
    doc = r.json()
    assert doc["project_id"] == pid and doc["settings"] == {}
    assert set(doc["resolved"]) == {"ingest", "anonymize", "analyze", "generation", "transform", "export", "privacy"}
    assert doc["resolved"]["generation"]["count"] == 5
    assert doc["resolved"]["transform"]["ops"]["code_mix"]["intensity"] == 1.0


def test_put_partial_merge_semantics():
    c = client()
    pid = _mk_project(c)
    r = c.put(f"/v1/projects/{pid}/settings",
              json={"generation": {"count": 9}, "transform": {"ops": {"typos": {"probability": 0.9}}}})
    assert r.status_code == 200, r.text
    doc = r.json()
    # stored doc keeps only what the client sent
    assert doc["settings"] == {"generation": {"count": 9}, "transform": {"ops": {"typos": {"probability": 0.9}}}}
    # resolved doc fills in everything else
    assert doc["resolved"]["generation"]["count"] == 9
    assert doc["resolved"]["generation"]["messiness"] == "moderate"
    assert doc["resolved"]["transform"]["ops"]["typos"]["intensity"] == 0.15
    # a second PUT deep-merges over the first (nested ops survive)
    r2 = c.put(f"/v1/projects/{pid}/settings", json={"transform": {"use_llm": False}})
    assert r2.status_code == 200
    assert r2.json()["settings"]["transform"]["ops"]["typos"]["probability"] == 0.9
    assert r2.json()["resolved"]["transform"]["use_llm"] is False
    assert r2.json()["resolved"]["generation"]["count"] == 9
    # GET agrees with the PUT result
    g = c.get(f"/v1/projects/{pid}/settings").json()
    assert g["settings"] == r2.json()["settings"] and g["resolved"] == r2.json()["resolved"]


def test_put_unknown_key_422_with_field_paths():
    c = client()
    pid = _mk_project(c)
    r = c.put(f"/v1/projects/{pid}/settings", json={"analyze": {"bogus": 1}})
    assert r.status_code == 422
    paths = [e["path"] for e in r.json()["detail"]["errors"]]
    assert "analyze.bogus" in paths
    r = c.put(f"/v1/projects/{pid}/settings", json={"nope": {}})
    assert r.status_code == 422
    assert "nope" in [e["path"] for e in r.json()["detail"]["errors"]]
    # nothing persisted on rejection
    assert c.get(f"/v1/projects/{pid}/settings").json()["settings"] == {}


def test_put_migrates_legacy_flat_keys():
    c = client()
    pid = _mk_project(c)
    r = c.put(f"/v1/projects/{pid}/settings", json={"default_cmd": 0.4})
    assert r.status_code == 200
    assert r.json()["settings"]["generation"]["cmd"] == 0.4
    assert r.json()["resolved"]["generation"]["cmd"] == 0.4


def test_get_settings_on_legacy_flat_settings_project():
    # CHANGED (demo seeding is opt-in via SEED_DEMO — see test_boot.py): exercise
    # the legacy flat-key migration by creating a project with the same legacy
    # settings the demo seed stores, instead of reading the auto-seeded demo.
    c = client()
    pid = c.post("/v1/projects", json={"name": "legacy-flat",
                                       "settings": {"default_cmd": 0.35, "preset": "moderate"}}).json()["id"]
    r = c.get(f"/v1/projects/{pid}/settings")
    assert r.status_code == 200
    assert r.json()["resolved"]["generation"]["cmd"] == 0.35
    assert r.json()["resolved"]["transform"]["preset"] == "moderate"


def test_ingest_knob_flows_into_upload():
    c = client()
    pid = _mk_project(c)
    assert c.put(f"/v1/projects/{pid}/settings", json={"ingest": {"max_record_chars": 10}}).status_code == 200
    payload = b"short ok\nthis line is definitely too long for the limit\n"
    r = c.post(f"/v1/projects/{pid}/seeds", files={"file": ("up.txt", io.BytesIO(payload))})
    assert r.json()["ingested"] == 1 and r.json()["rejected"] == 1


def test_project_settings_flow_into_generation_job():
    c = client()
    pid = _mk_project(c, "settings-e2e")
    assert c.put(f"/v1/projects/{pid}/settings", json={"generation": {"count": 3}}).status_code == 200
    r = c.post(f"/v1/projects/{pid}/seeds",
               files={"file": ("seeds.txt", io.BytesIO(b"where is my order 12345\nmy order 12345 is late\n"
                                                    b"refund status for order\nI want a refund for my order"))})
    assert r.json()["ingested"] == 4
    spec = c.post(f"/v1/projects/{pid}/response-specs",
                  json={"name": "s", "doc": {"must_include": ["refund in 5 days"], "must_not_include": []}})
    assert spec.status_code == 201, spec.text
    # §8.1 structural ordering (audit P1-1): anonymize must precede analyze
    assert wait_job(c, c.post(f"/v1/projects/{pid}/seeds/anonymize").json()["id"])["status"] == "succeeded"
    job = c.post(f"/v1/projects/{pid}/lexicon").json()
    assert wait_job(c, job["id"])["status"] == "succeeded"
    # no job-level keys at all: project settings (count=3) must drive the job
    job = c.post(f"/v1/projects/{pid}/generation-jobs", json={}).json()
    assert wait_job(c, job["id"])["status"] == "succeeded"
    cases = [x for x in c.get(f"/v1/projects/{pid}/test-cases").json()
             if x["provenance"].get("job_id") == job["id"]]
    assert 0 < len(cases) <= 3, len(cases)  # default count=5 would allow more
