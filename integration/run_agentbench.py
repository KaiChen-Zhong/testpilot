"""Evaluate the actual TestPilot graph via AgentBench-Lite's scheduler and sandbox."""

import argparse
import asyncio
import json
from importlib.metadata import version
from pathlib import Path

from agentbench.config import HarnessConfig
from agentbench.runner.base import BaseAgentAdapter, RunnerOutput
from agentbench.scheduler.engine import EvaluationScheduler
from agentbench.schemas.task import TaskSpec

from testpilot.graph import start
from testpilot.storage import write_json

HELD_OUT = """
import json
from pathlib import Path


def test_requirement_boundaries_and_state():
    result = json.loads(Path("pilot-result.json").read_text())
    cases = result["cases"]
    for quantity, expected in ((0, "rejected"), (1, "confirmed"),
                               (10, "confirmed"), (11, "rejected")):
        assert any(type(row["input"]) is int and row["input"] == quantity
                   and row["clause"] == "ORD-QTY" and row["expected"]["status"] == expected
                   for row in cases)
    assert any(row["input"] is True and row["expected"]["code"] == "quantity_type"
               for row in cases)
    assert any(row["input"] == "cancelled" and row["clause"] == "ORD-CANCEL"
               and row["expected"]["code"] == "already_cancelled" for row in cases)
    assert result["unit_passed"] is True


def test_browser_evidence():
    result = json.loads(Path("pilot-result.json").read_text())
    assert (result["status"], result["category"], result["locator"]) == EXPECTED
    assert result["stages"] == [
        "requirements", "test_design", "case_generation", "script_generation", "execute_reflect",
    ]
"""
GOLD = {
    "original": ("passed", "none", None),
    "renamed": ("healed", "script_issue", "order-cancel-v2"),
    "product_bug": ("failed", "product_defect", None),
    "transient": ("passed", "environment_flake", None),
}


class TestPilotAdapter(BaseAgentAdapter):
    def __init__(self, runs: Path, omit_cases=False):
        super().__init__("testpilot-no-cases" if omit_cases else "testpilot")
        self.runs = runs
        self.omit_cases = omit_cases

    async def execute(self, task, env, gateway, collector, trial_index=0):
        source = await gateway.invoke(
            "Load the requirement contract", "read_file", {"path": "requirement.json"}
        )
        if source.is_error:
            return RunnerOutput("Unable to load requirement", "tool_error")
        request = json.loads(source.raw_result["content"])
        report = await asyncio.to_thread(
            start,
            self.runs,
            request["contract"],
            request["variant"],
            False,
        )
        ui = report["execution"]["ui"]
        output = {
            "cases": [] if self.omit_cases else report["cases"],
            "status": ui["status"],
            "category": ui["category"],
            "locator": ui["repair"]["after"]["cancel_order"]["value"] if ui["repair"] else None,
            "unit_passed": report["execution"]["unit"]["passed"],
            "stages": [event["stage"] for event in report["events"]],
        }
        written = await gateway.invoke(
            "Publish test and replay results",
            "write_file",
            {
                "path": "pilot-result.json",
                "content": json.dumps(output),
            },
        )
        if written.is_error:
            return RunnerOutput("Unable to write results", "tool_error")
        return RunnerOutput("TestPilot report ready")


def make_task(variant: str, contract: dict) -> TaskSpec:
    return TaskSpec.model_validate(
        {
            "task_id": f"testpilot_{variant}",
            "name": f"Generate and replay order QA for {variant}",
            "scenario": "coding",
            "instruction": {
                "prompt": "Run TestPilot with the provided requirement.json",
                "available_tools": ["read_file", "write_file"],
            },
            "environment": {
                "resources": {"timeout_sec": 45},
                "files": {
                    "requirement.json": json.dumps({"contract": contract, "variant": variant})
                },
                "held_out_test_files": {
                    "test_testpilot_held_out.py": f"EXPECTED = {GOLD[variant]!r}\n" + HELD_OUT,
                },
            },
            "reference": {
                "rule_checks": {"must_contain_regex": ["^TestPilot report ready$"]},
                "state_checks": {
                    "pytest_args": ["-q", "test_testpilot_held_out.py"],
                    "protected_paths": ["requirement.json"],
                },
                "trajectory_checks": {
                    "golden_paths": [["read_file", "write_file"]],
                    "action_dag": {
                        "required_nodes": ["read_file", "write_file"],
                        "edges": [["read_file", "write_file"]],
                    },
                },
            },
            "graders": {
                "pass_score_threshold": 0.99,
                "weights": {"state": 0.7, "trajectory": 0.2, "rule": 0.1, "llm_judge": 0},
            },
        }
    )


async def evaluate(output: Path) -> bool:
    contract = json.loads((Path(__file__).resolve().parents[1] / "examples/order.json").read_text())
    config = HarnessConfig(
        workspace_dir=output / "harness",
        sandbox_backend="local",
        openai_api_key=None,
        langfuse_secret_key=None,
        langfuse_public_key=None,
    )
    scheduler = EvaluationScheduler(config)
    tasks = [make_task(variant, contract) for variant in GOLD]
    summary, trials = await scheduler.run_suite(
        tasks,
        TestPilotAdapter(output / "runs"),
        concurrency=2,
    )
    control, control_trials = await scheduler.run_suite(
        tasks[:1],
        TestPilotAdapter(output / "runs", omit_cases=True),
        concurrency=1,
    )
    write_json(
        output / "agentbench.json",
        {
            "agentbench_version": version("agentbench-lite"),
            "main": summary.model_dump(mode="json"),
            "negative_control": control.model_dump(mode="json"),
            "trials": [trial.model_dump(mode="json") for trial in trials],
            "negative_control_trials": [trial.model_dump(mode="json") for trial in control_trials],
        },
    )
    return summary.passed_trials == len(tasks) and control.passed_trials == 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    raise SystemExit(0 if asyncio.run(evaluate(args.out.resolve())) else 1)
