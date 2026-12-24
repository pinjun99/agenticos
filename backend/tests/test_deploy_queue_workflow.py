"""Production approvals are independent and approved deploys share a host lock."""

import json
import os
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


class TestDeployApproval:
    def test_each_release_can_reach_production_approval(self, deploy: dict[str, Any]) -> None:
        assert "concurrency" not in deploy
        assert all("concurrency" not in job for job in deploy["jobs"].values())
        assert deploy["jobs"]["deploy"]["environment"]["name"] == "production"
        assert deploy["jobs"]["deploy"]["needs"] == "resolve"


class TestTheWatcherRunsIndependently:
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
        script = watcher["jobs"]["queue"]["steps"][0]["with"]["script"]
        assert "runsOf('waiting')" in script
        assert "cancelWorkflowRun" in script
        # It neither answers the gate nor starts a deploy of its own.
        assert "reviewPendingDeploymentsForRun" not in script
        assert "createWorkflowDispatch" not in script

    def test_it_re_reads_the_run_before_cancelling_it(self, watcher: dict[str, Any]) -> None:
        """A reviewer can approve the deploy between the list and get requests."""
        script = watcher["jobs"]["queue"]["steps"][0]["with"]["script"]
        assert "getWorkflowRun" in script
        assert "current.status !== 'waiting'" in script

    def test_staleness_is_measured_from_the_gate_not_from_the_merge(
        self, watcher: dict[str, Any]
    ) -> None:
        """Time spent resolving the commit should not count against the reviewer."""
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


class TestApprovedDeploy:
    def test_legacy_ssh_secret_cannot_enable_the_locked_workflow(
        self, deploy: dict[str, Any], tmp_path: Path
    ) -> None:
        steps = deploy["jobs"]["deploy"]["steps"]
        authorize = next(step for step in steps if step.get("name") == "Authorize")
        assert authorize["env"]["DEPLOY_SSH_KEY"] == "${{ secrets.DEPLOY_LOCKED_SSH_KEY }}"
        result = subprocess.run(
            ["/bin/bash", "-c", authorize["run"]],
            env={**os.environ, "HOME": str(tmp_path), "DEPLOY_SSH_KEY": ""},
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode != 0
        assert "Complete the locked deploy SSH key cutover" in result.stderr
        assert not (tmp_path / ".ssh").exists()

    def test_release_deploys_and_public_checks_share_the_host_lock(
        self, deploy: dict[str, Any], tmp_path: Path
    ) -> None:
        flock = shutil.which("flock")
        git_path = shutil.which("git")
        if flock is None or git_path is None:
            pytest.skip("flock and git are required")

        steps = deploy["jobs"]["deploy"]["steps"]
        script = next(step["run"] for step in steps if step.get("name") == "Deploy")
        binaries = tmp_path / "bin"
        binaries.mkdir()
        check_lock = 'if flock --nonblock "$HOME/.agenticos-deploy.lock" true; then exit 1; fi\n'
        for name, body in {
            "ssh": '#!/bin/bash\ncd "$HOME" || exit 1\nIN_SSH=1 exec bash -c "${!#}"\n',
            "curl": (
                '#!/bin/bash\n[ -z "${IN_SSH:-}" ] || exit 1\n'
                + check_lock
                + 'printf "%s\\n" "${!#}" >> "$HOME/probes"\n'
                '[[ "${!#}" != https://unreachable.test ]] || exit 22\n'
                'echo \'{"status":"ok"}\'\n'
            ),
            "df": "#!/bin/bash\nprintf 'Filesystem Total Used Available\nstore 99999999 0 10485760\n'\n",
            "docker": (
                "#!/bin/bash\n" + check_lock + 'printf "%s\\n" "$*" >> "$HOME/docker-calls"\n'
                'case "$1 $2" in\n'
                '  "info --format") echo /docker-store ;;\n'
                '  "inspect -f") echo healthy ;;\n'
                '  "image inspect") echo test-image ;;\n'
                '  "compose --env-file") [[ " $* " != *" ps "* ]] || echo test-container ;;\n'
                "esac\n"
            ),
        }.items():
            executable = binaries / name
            executable.write_text(body)
            executable.chmod(0o755)

        origin = tmp_path / "origin"
        origin.mkdir()

        def git(directory: Path, *args: str) -> str:
            return subprocess.check_output(
                [git_path, "-C", str(directory), *args], text=True, timeout=10
            ).strip()

        git(origin, "init", "-q")
        git(origin, "config", "user.name", "Deploy test")
        git(origin, "config", "user.email", "deploy@example.test")
        git(origin, "commit", "--allow-empty", "-qm", "older release")
        older = git(origin, "rev-parse", "HEAD")
        app = tmp_path / "app"
        git(tmp_path, "clone", "-q", str(origin), str(app))
        git(origin, "commit", "--allow-empty", "-qm", "newer release")
        newer = git(origin, "rev-parse", "HEAD")
        (app / "backend").mkdir()
        (app / "backend/.env").write_text("SUBSCRIPTION_GATEWAY_TOKEN=\n")
        docker_calls = tmp_path / "docker-calls"
        probes = tmp_path / "probes"

        def run(
            sha: str, run_id: str, *, forward_only: str = "true", site: str = "https://site.test"
        ) -> subprocess.CompletedProcess[str]:
            result = subprocess.run(
                ["/bin/bash", "-c", script],
                cwd=REPO_ROOT,
                env={
                    **os.environ,
                    "PATH": f"{binaries}:{os.environ['PATH']}",
                    "HOME": str(tmp_path),
                    "DEPLOY_HOST": "test",
                    "DEPLOY_USER": "test",
                    "APP_DIR": str(app),
                    "SHA": sha,
                    "GITHUB_RUN_ID": run_id,
                    "GITHUB_RUN_ATTEMPT": "1",
                    "FORWARD_ONLY": forward_only,
                    "API_URL": "https://api.test",
                    "SITE_URL": site,
                },
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert not (tmp_path / f".agenticos-deploy.{run_id}.1.sh").exists()
            return result

        result = run(newer, "104")
        assert result.returncode == 0, result.stderr
        assert probes.read_text().splitlines() == [
            "https://api.test/api/v1/health/ready",
            "https://site.test",
        ]

        deployed_calls = docker_calls.read_text()
        result = run(older, "103")
        assert result.returncode != 0
        assert "Refusing release" in result.stderr
        assert git(app, "rev-parse", "HEAD") == newer
        assert docker_calls.read_text() == deployed_calls
        assert len(probes.read_text().splitlines()) == 2

        # A failed probe still fails the job and releases the lock.
        result = run(newer, "105", site="https://unreachable.test")
        assert result.returncode != 0
        assert probes.read_text().splitlines()[-1] == "https://unreachable.test"
        subprocess.run(
            [flock, "--nonblock", str(tmp_path / ".agenticos-deploy.lock"), "true"],
            check=True,
            timeout=10,
        )

        # A manual dispatch can still deliberately roll back.
        result = run(older, "106", forward_only="false")
        assert result.returncode == 0, result.stderr
        assert git(app, "rev-parse", "HEAD") == older

    def test_the_ssh_session_keeps_itself_alive(self, deploy: dict[str, Any]) -> None:
        """`deploy.sh` waits up to twenty minutes for a merge's images and prints
        nothing meanwhile; an idle session was dropped four minutes in and failed
        the 1.1.1 deploy with exit 255."""
        steps = deploy["jobs"]["deploy"]["steps"]
        script = next(step["run"] for step in steps if step.get("name") == "Deploy")

        assert "ServerAliveInterval=" in script
        assert "ServerAliveCountMax=" in script
