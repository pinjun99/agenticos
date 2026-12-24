"""A blocked deploy queue has to be noticed by something that is not a person.

`deploy.yml` serializes on `deploy-production` and never cancels a run in
flight, which is right: half a deploy is a stack whose API has been rebuilt and
whose migrations have not. The cost is that a run parked at the `production`
environment's approval gate counts as in flight and holds that group, so every
later run sits `pending` with no jobs and is cancelled by the next one. Thirteen
days of merges went that way with no failed run, no notification and a
production host a fortnight behind `main` (#1832).

`deploy-queue.yml` is the mechanism that breaks the silence. What it must not
become is another thing that deploys: it cancels and it reports, and the
properties below are the ones whose loss would put it back where it started -
joining the group it watches, or being able to approve what it found.
"""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"


def _workflow(name: str) -> dict[str, Any]:
    with (WORKFLOWS / name).open() as handle:
        loaded: dict[str, Any] = yaml.safe_load(handle)
    return loaded


@pytest.fixture(scope="module")
def watcher() -> dict[str, Any]:
    return _workflow("deploy-queue.yml")


@pytest.fixture(scope="module")
def deploy() -> dict[str, Any]:
    return _workflow("deploy.yml")


@pytest.fixture(scope="module")
def triggers(watcher: dict[str, Any]) -> dict[str, Any]:
    """The `on:` block - keyed by `True`, because PyYAML reads a bare `on` as a boolean."""
    block: dict[str, Any] = watcher[True]
    return block


class TestTheQueueIsWatchedFromOutsideIt:
    def test_the_watcher_does_not_join_the_group_it_watches(
        self, watcher: dict[str, Any], deploy: dict[str, Any]
    ) -> None:
        """Sharing the group would make the watcher queue behind the run it exists
        to cancel, which is the deadlock it was written to break."""
        assert deploy["concurrency"]["group"] == "deploy-production"
        assert watcher["concurrency"]["group"] != deploy["concurrency"]["group"]

    def test_the_deploy_still_refuses_to_cancel_one_in_flight(self, deploy: dict[str, Any]) -> None:
        """The serialization is correct and is not what #1832 asks to change."""
        assert deploy["concurrency"]["cancel-in-progress"] is False

    def test_the_watcher_is_not_superseded_mid_sequence(self, watcher: dict[str, Any]) -> None:
        """It cancels a deploy and then reports that it did; a second
        invocation superseding it between the two would leave the cancellation
        with nothing saying so - the silence this exists to end."""
        assert watcher["concurrency"]["cancel-in-progress"] is False

    def test_it_runs_on_a_schedule_and_by_hand(self, triggers: dict[str, Any]) -> None:
        assert "schedule" in triggers
        assert "workflow_dispatch" in triggers
        assert "push" not in triggers


class TestItCancelsAndReportsAndNothingElse:
    def test_it_may_cancel_a_run_and_open_an_issue(self, watcher: dict[str, Any]) -> None:
        job = watcher["jobs"]["queue"]
        assert job["permissions"]["actions"] == "write"
        assert job["permissions"]["issues"] == "write"

    def test_it_cannot_write_to_the_repository(self, watcher: dict[str, Any]) -> None:
        """An approval is a person deciding to change a server."""
        assert watcher["permissions"]["contents"] == "read"
        assert watcher["jobs"]["queue"]["permissions"]["contents"] == "read"

    def test_it_bounds_its_own_runtime(self, watcher: dict[str, Any]) -> None:
        """The default is six hours, and this one runs every six (#364)."""
        assert watcher["jobs"]["queue"]["timeout-minutes"] <= 30

    def test_it_acts_only_on_a_run_that_is_waiting_for_an_approval(
        self, watcher: dict[str, Any]
    ) -> None:
        """`queued` and `pending` are the runs *behind* the block: they hold
        nothing, have no jobs, and clear themselves once the group is free."""
        script = watcher["jobs"]["queue"]["steps"][0]["with"]["script"]
        assert "runsOf('waiting')" in script
        assert "cancelWorkflowRun" in script
        # It neither answers the gate nor starts a deploy of its own.
        assert "reviewPendingDeploymentsForRun" not in script
        assert "createWorkflowDispatch" not in script

    def test_it_re_reads_the_run_before_cancelling_it(self, watcher: dict[str, Any]) -> None:
        """A reviewer answering the gate between the listing and the cancel has
        started a deploy, and cancelling a run that is changing a server is what
        `deploy.yml`'s own `cancel-in-progress: false` exists to prevent."""
        script = watcher["jobs"]["queue"]["steps"][0]["with"]["script"]
        assert "getWorkflowRun" in script
        assert "current.status !== 'waiting'" in script

    def test_staleness_is_measured_from_the_gate_not_from_the_merge(
        self, watcher: dict[str, Any]
    ) -> None:
        """A run queued behind the blocker was created whenever it was merged
        and only reached the gate when the block cleared - so measured from
        creation, draining a long-blocked queue would cancel the freed run on
        the next check."""
        script = watcher["jobs"]["queue"]["steps"][0]["with"]["script"]
        assert "Date.parse(run.updated_at)" in script
        assert "Date.parse(run.created_at)" not in script

    def test_cancelled_run_report_uses_its_last_update(self) -> None:
        node = shutil.which("node")
        if node is None:
            pytest.skip("node is not installed")

        script: str = _workflow("deploy-queue.yml")["jobs"]["queue"]["steps"][0]["with"]["script"]
        harness = """
            process.env.STALE_AFTER_HOURS = "12";
            Date.now = () => Date.parse("2026-12-23T12:00:00Z");

            const stale = {
                id: 101,
                status: "waiting",
                created_at: "2026-12-20T00:00:00Z",
                updated_at: "2026-12-22T18:00:00Z",
                head_sha: "abcdef123",
                html_url: "https://github.com/example/agenticos/actions/runs/101",
            };
            const recent = { ...stale, id: 102, updated_at: "2026-12-23T10:00:00Z" };
            const cancelled = [];
            let report = "";
            const github = {
                rest: {
                    actions: {
                        listWorkflowRuns: async ({ status }) => ({
                            data: { workflow_runs: status === "waiting" ? [stale, recent] : [] },
                        }),
                        getWorkflowRun: async ({ run_id }) => ({
                            data: [stale, recent].find((run) => run.id === run_id),
                        }),
                        cancelWorkflowRun: async ({ run_id }) => { cancelled.push(run_id); },
                    },
                    repos: {
                        getLatestRelease: async () => ({ data: { tag_name: "v1.132.0" } }),
                    },
                    issues: {
                        listForRepo: async () => ({ data: [] }),
                        createLabel: async () => {},
                        create: async ({ body }) => { report = body; },
                    },
                },
            };
            const context = {
                repo: { owner: "example", repo: "agenticos" },
                serverUrl: "https://github.com",
                runId: 103,
            };
            const core = { info: () => {}, warning: () => {} };
        """
        result = subprocess.run(
            [node, "--input-type=commonjs", "-"],
            input=f"{harness}\n(async () => {{\n{script}\n}})()"
            ".then(() => console.log(JSON.stringify([cancelled, report])));",
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        cancelled: list[int]
        report: str
        cancelled, report = json.loads(result.stdout)
        assert cancelled == [101]
        assert (
            "- [`abcdef1`](https://github.com/example/agenticos/actions/runs/101)"
            " - last updated at 2026-12-22T18:00:00Z"
        ) in report.splitlines()

    def test_drift_is_measured_against_a_release_rather_than_a_dispatch(
        self, watcher: dict[str, Any]
    ) -> None:
        """A `workflow_dispatch` deploys the commit its `ref` input names, which
        is not the run's own `head_sha` - so comparing against it would report a
        rollback as no drift at all."""
        script = watcher["jobs"]["queue"]["steps"][0]["with"]["script"]
        assert "lastSuccess?.event === 'release'" in script
        assert "getLatestRelease" in script
        assert "${latest.tag_name}" in script

    def test_it_creates_the_label_its_own_dedup_reads(self, watcher: dict[str, Any]) -> None:
        """Nothing else sets `deploy-queue`, and an issue that could not be
        filed is the silence this workflow exists to end."""
        script = watcher["jobs"]["queue"]["steps"][0]["with"]["script"]
        assert "createLabel" in script

    def test_the_threshold_comes_from_the_environment(self, watcher: dict[str, Any]) -> None:
        """A `${{ }}` is substituted into the source before Node parses it."""
        step = watcher["jobs"]["queue"]["steps"][0]
        assert "STALE_AFTER_HOURS" in step["env"]
        assert "${{" not in step["with"]["script"]


class TestTheDeployConnectionOutlivesTheWait:
    def test_the_ssh_session_keeps_itself_alive(self, deploy: dict[str, Any]) -> None:
        """`deploy.sh` waits up to twenty minutes for a merge's images and prints
        nothing meanwhile; an idle session was dropped four minutes in and failed
        the 1.1.1 deploy with exit 255."""
        steps = deploy["jobs"]["deploy"]["steps"]
        script = next(step["run"] for step in steps if step.get("name") == "Deploy")

        assert "ServerAliveInterval=" in script
        assert "ServerAliveCountMax=" in script
