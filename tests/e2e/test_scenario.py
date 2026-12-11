"""End-to-end: the scripted license scenario matches the ground truth in scenario.yaml (UC3 to UC5)."""
import yaml

from plumbline.demo import DEMO_DIR, compare, run_scenario


def quiet(_):
    pass


def test_license_scenario_matches_ground_truth(tmp_path):
    result = run_scenario(workdir=tmp_path / "run", say=quiet)
    expected = yaml.safe_load((DEMO_DIR / "scenario.yaml").read_text())["expected"]
    assert compare(result, expected) == []
    assert result["redone"] == ["t_dbx_deploy", "t_dbx_schema"]       # only the reopened work
    assert result["why_at_reopen"][-1] == "docs/dbx/LICENSE.md"        # UC: why -> changed file
    assert result["why_at_reopen"][:5] == ["t_dbx_deploy", "d_rec", "d_eval_dbx", "a_dbx_oss", "f_dbx_license"]


def test_scenario_is_deterministic(tmp_path):
    a = run_scenario(workdir=tmp_path / "a", say=quiet)
    b = run_scenario(workdir=tmp_path / "b", say=quiet)
    assert a["fingerprint"] == b["fingerprint"]
    assert a["log"] == b["log"]


def test_final_state_after_redo(tmp_path):
    from plumbline import Plumbline

    result = run_scenario(workdir=tmp_path / "run", say=quiet)
    ids = result["ids"]
    rx = Plumbline(result["store"], root=tmp_path / "run")
    try:
        assert rx.get(ids["d_rec"])["status"] == "superseded"
        assert rx.get(ids["d_rec_v2"])["status"] == "valid"
        assert all(rx.get(ids[t])["status"] == "done" for t in
                   ["t_dbx_deploy", "t_dbx_schema", "t_k8s_ns", "t_backup"])
        assert rx.check()["changed_sources"] == []
        # outputs of the redone tasks: the old ones superseded, the new ones valid
        hits = {h["text"]: h["status"] for h in rx.recall("Helm values DBX", 10)}
        assert hits["Done: Write the DBX Helm values for Atlas"] == "superseded"
        assert rx.next_step("anyone")["action"] == "idle"
    finally:
        rx.close()


def test_research_scenario_matches_ground_truth(tmp_path):
    path = DEMO_DIR / "research" / "scenario.yaml"
    result = run_scenario(path, workdir=tmp_path / "research", say=quiet)
    expected = yaml.safe_load(path.read_text())["expected"]
    assert compare(result, expected) == []
    assert result["redone"] == ["t_thermal_report", "t_bms_limits"]
    assert result["why_at_reopen"] == ["t_thermal_report", "d_rec", "d_eval_kestrel",
                                       "a_kestrel_thermal", "f_kestrel_thermal",
                                       "docs/kestrel-thermal.md"]
    assert result["untouched"] == ["t_cost_model", "t_supply_plan", "t_cutoff",
                                   "t_validation", "t_recycle", "t_ferrite_notes"]


def test_research_scenario_is_deterministic(tmp_path):
    path = DEMO_DIR / "research" / "scenario.yaml"
    a = run_scenario(path, workdir=tmp_path / "a", say=quiet)
    b = run_scenario(path, workdir=tmp_path / "b", say=quiet)
    assert a["fingerprint"] == b["fingerprint"]
    assert a["log"] == b["log"]


def test_software_scenario_matches_ground_truth(tmp_path):
    path = DEMO_DIR / "software" / "scenario.yaml"
    result = run_scenario(path, workdir=tmp_path / "software", say=quiet)
    expected = yaml.safe_load(path.read_text())["expected"]
    assert compare(result, expected) == []
    assert result["redone"] == ["t_router", "t_contract"]
    assert result["why_at_reopen"] == ["t_router", "d_rec", "a_routing_api", "f_routing",
                                       "docs/routely-api.md"]
    assert result["untouched"] == ["t_auth", "t_ratelimit", "t_migrate", "t_repo",
                                   "t_docker", "t_openapi"]


def test_software_scenario_is_deterministic(tmp_path):
    path = DEMO_DIR / "software" / "scenario.yaml"
    a = run_scenario(path, workdir=tmp_path / "a", say=quiet)
    b = run_scenario(path, workdir=tmp_path / "b", say=quiet)
    assert a["fingerprint"] == b["fingerprint"]
    assert a["log"] == b["log"]


def test_replan_can_rest_on_an_assumption_through_the_agent_harness(tmp_path):
    import asyncio

    from plumbline.agents.harness import run_agents
    from plumbline.agents.rule import RuleLLM
    from plumbline.demo import load_scenario

    path = DEMO_DIR / "software" / "scenario.yaml"
    scenario = load_scenario(path)
    result = asyncio.run(run_agents(RuleLLM(scenario), path, tmp_path / "agents", say=quiet))
    assert compare(result, scenario["expected"]) == []
    assert result["why_at_reopen"] == ["t_contract", "d_rec", "a_routing_api", "f_routing",
                                       "docs/routely-api.md"]
    from plumbline import Plumbline
    rx = Plumbline(result["store"], read_only=True)
    try:
        new = rx.store.q("MATCH (d:Decision) WHERE d.text STARTS WITH 'Migrate the Ledger' "
                         "RETURN d.id AS id, d.status AS status")
        assert new and new[0]["status"] == "valid"
        upstream = rx.upstream([new[0]["id"]])[0]
        assert rx.store.q("MATCH (a:Assumption {text: 'Ledger must stay on a supported routing framework'}) "
                          "RETURN a.id AS id")[0]["id"] in upstream
    finally:
        rx.close()
