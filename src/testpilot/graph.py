import fcntl
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TypedDict
from uuid import UUID, uuid4

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from testpilot.codegen import generate_scripts
from testpilot.contracts import Case, Contract, TestPoint
from testpilot.model import ModelClient
from testpilot.planning import design_points, expected_cancel, generate_cases
from testpilot.storage import write_json, write_text
from testpilot.ui import Manifest, run_ui


class State(TypedDict, total=False):
    requirement: str | dict
    contract: dict
    points: list[dict]
    cases: list[dict]
    scripts: dict
    events: list[dict]
    review: bool
    variant: str
    manifest: dict
    status: str
    execution: dict


def build_graph(checkpointer=None, *, root: Path | None = None, model: ModelClient | None = None):
    def step(state, name, started, **updates):
        event = {"stage": name, "elapsed_ms": round((time.monotonic() - started) * 1000, 3)}
        return {**updates, "events": [*state.get("events", []), event]}

    def parse(state: State):
        started = time.monotonic()
        requirement = state["requirement"]
        if isinstance(requirement, str):
            if model is None:
                raise ValueError("Natural language input requires a configured model")
            contract = model.parse(requirement)
        else:
            contract = Contract.model_validate(requirement)
        return step(state, "requirements", started, contract=contract.model_dump())

    def design(state: State):
        started = time.monotonic()
        points = design_points(Contract.model_validate(state["contract"]))
        return step(state, "test_design", started, points=[point.model_dump() for point in points])

    def cases(state: State):
        started = time.monotonic()
        contract = Contract.model_validate(state["contract"])
        generated = generate_cases(
            contract, [TestPoint.model_validate(point) for point in state["points"]]
        )
        return step(
            state, "case_generation", started, cases=[case.model_dump() for case in generated]
        )

    def gate(state: State):
        if not state.get("review"):
            return {}
        answer = interrupt(
            {
                "message": "Approve the contract and mapped cases before execution",
                "contract": state["contract"],
                "cases": state["cases"],
            }
        )
        if type(answer) is not bool:
            raise ValueError("Review answer must be boolean")
        return {"status": "approved" if answer else "rejected"}

    def scripts(state: State):
        started = time.monotonic()
        output = generate_scripts(
            root / "generated",
            Contract.model_validate(state["contract"]),
            [Case.model_validate(case) for case in state["cases"]],
        )
        return step(state, "script_generation", started, scripts=output)

    def execute(state: State):
        started = time.monotonic()
        env = {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
        try:
            process = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", state["scripts"]["unit"]],
                env=env,
                capture_output=True,
                text=True,
                timeout=45,
            )
            unit = {"exit_code": process.returncode, "passed": process.returncode == 0}
            write_text(root / "unit-pytest.log", process.stdout + process.stderr)
        except subprocess.TimeoutExpired:
            unit = {"exit_code": None, "passed": False, "reason": "timeout"}
            write_text(root / "unit-pytest.log", "pytest timed out after 45 seconds\n")
        expected = expected_cancel(Contract.model_validate(state["contract"]), "confirmed")
        ui = run_ui(
            state["variant"],
            root / "ui",
            expected=expected,
            model=model,
            manifest=Manifest.model_validate(state.get("manifest", {})),
        )
        status = "completed" if unit["passed"] and ui.status != "failed" else "failed"
        return step(
            state,
            "execute_reflect",
            started,
            status=status,
            execution={"unit": unit, "ui": ui.model_dump(mode="json")},
        )

    graph = StateGraph(State)
    graph.add_node("parse", parse)
    graph.add_node("design", design)
    graph.add_node("cases", cases)
    graph.add_edge(START, "parse")
    graph.add_edge("parse", "design")
    graph.add_edge("design", "cases")
    if root is None:
        graph.add_edge("cases", END)
    else:
        graph.add_node("review", gate)
        graph.add_node("scripts", scripts)
        graph.add_node("execute", execute)
        graph.add_edge("cases", "review")
        graph.add_conditional_edges(
            "review",
            lambda state: "stop" if state.get("status") == "rejected" else "continue",
            {"stop": END, "continue": "scripts"},
        )
        graph.add_edge("scripts", "execute")
        graph.add_edge("execute", END)
    return graph.compile(checkpointer=checkpointer)


def plan(requirement: str | dict, model: ModelClient | None = None) -> dict:
    result = build_graph(model=model).invoke({"requirement": requirement})
    return {key: result[key] for key in ("contract", "points", "cases", "events")}


def run_path(base: Path, run_id: str) -> Path:
    return base.resolve() / str(UUID(run_id))


@contextmanager
def locked_run(root: Path):
    with (root / ".run.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def invoke(root, run_id, model, initial=None, approval=None) -> dict:
    config = {"configurable": {"thread_id": run_id}}
    with locked_run(root), SqliteSaver.from_conn_string(str(root / "checkpoint.sqlite")) as saver:
        graph = build_graph(saver, root=root, model=model)
        if initial is not None:
            state = graph.invoke(initial, config)
        else:
            snapshot = graph.get_state(config)
            if not snapshot.values:
                raise ValueError("No checkpoint for this run")
            task_interrupts = [item for task in snapshot.tasks for item in task.interrupts]
            if task_interrupts:
                state = graph.invoke(Command(resume=approval), config)
            elif snapshot.next:
                state = graph.invoke(None, config)
            else:
                state = snapshot.values
        report = {
            key: value
            for key, value in state.items()
            if key not in ("__interrupt__", "requirement")
        }
        if state.get("__interrupt__"):
            report["status"] = "awaiting_review"
        report["run_id"] = run_id
        write_json(root / "report.json", report)
        return report


def start(base: Path, requirement, variant, review, model=None, manifest=None) -> dict:
    run_id = str(uuid4())
    root = run_path(base, run_id)
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    initial = {
        "requirement": requirement,
        "variant": variant,
        "review": review,
        "manifest": (manifest or Manifest()).model_dump(),
    }
    return invoke(root, run_id, model, initial=initial)


def resume(base: Path, run_id: str, approved: bool, model=None) -> dict:
    root = run_path(base, run_id)
    if not (root / "checkpoint.sqlite").is_file():
        raise ValueError("Run has no persisted checkpoint")
    return invoke(root, str(UUID(run_id)), model, approval=approved)
