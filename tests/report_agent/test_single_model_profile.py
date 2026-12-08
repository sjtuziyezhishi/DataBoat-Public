"""The supported C branch rejects alternate architectures before side effects."""
import json
from pathlib import Path
from unittest.mock import patch
import pytest
from report_agent.orchestration.single_model import SingleModelFactory, require_single_model
from report_agent.orchestration.variants import ArchitectureVariant
from report_agent.migration.generation_job import generate_report
from report_agent.evaluation.catalog_batch import run_batch
from report_agent.evaluation.parallel_catalog import run_parallel

@pytest.mark.parametrize("variant", ["pipeline_a", "supervisor_b", "unknown", None])
def test_policy_rejects_non_c(variant):
    with pytest.raises(ValueError,match="only monolithic_c"):
        require_single_model(variant)

def test_c_is_canonical_and_factory_delegates_same_client():
    assert require_single_model("monolithic_c") is ArchitectureVariant.MONOLITHIC_C
    factory=SingleModelFactory(object(),object())
    with patch("report_agent.orchestration.codex_factory.CodexVariantFactory.build",return_value="runner") as parent:
        assert factory.build(ArchitectureVariant.MONOLITHIC_C)=="runner"
        parent.assert_called_once_with(ArchitectureVariant.MONOLITHIC_C,initial_spec=None)

@pytest.mark.parametrize("variant", [ArchitectureVariant.PIPELINE_A,ArchitectureVariant.SUPERVISOR_B])
def test_factory_rejects_before_constructing_agents(variant):
    with patch("report_agent.orchestration.codex_factory.CodexVariantFactory.build") as parent:
        with pytest.raises(ValueError,match="only monolithic_c"):
            SingleModelFactory(object(),object()).build(variant)
        parent.assert_not_called()

@pytest.mark.parametrize("variant", ["pipeline_a","supervisor_b"])
def test_generation_rejects_before_source_or_auth_read(tmp_path,variant):
    job=dict(report_id="r",source_cpt="missing.cpt",source_sha256="a"*64,
        evidence_index="missing.json",output="run",target_connection="U9",
        codex_home="missing-auth",architecture=variant,preparation="planner_direct",
        model="test-model",reasoning="medium",max_rows=10,retrieval_budget=20)
    p=tmp_path/"job.json";p.write_text(json.dumps(job))
    with patch("report_agent.migration.generation_job.CodexVariantFactory") as factory:
        with pytest.raises(ValueError,match="only monolithic_c"):generate_report(p,live=True)
        factory.assert_not_called()
    assert not (tmp_path/"run").exists()

@pytest.mark.parametrize("entry", [run_batch,run_parallel])
@pytest.mark.parametrize("variant", ["pipeline_a","supervisor_b"])
def test_catalog_rejects_before_transport_or_output(tmp_path,entry,variant):
    p=tmp_path/"batch.json";p.write_text(json.dumps(dict(output=str(tmp_path/"out"),
        runtime={"architecture":variant},cases=[{"case_id":"case"}],transport_config="missing.json")))
    with pytest.raises(ValueError,match="only monolithic_c"):entry(p)
    assert not (tmp_path/"out").exists()


def test_public_generation_examples_are_c_only():
    root=Path(__file__).resolve().parents[2]/"examples/report-generation"
    for path in root.glob("*.json"):
        assert json.loads(path.read_text())["architecture"]=="monolithic_c"
