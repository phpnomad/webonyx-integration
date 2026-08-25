#!/usr/bin/env python3
"""Run one organization JIT runner in one disposable LXD VM per trusted job."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import pathlib
import re
import signal
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request

REPOSITORY = "phpnomad/webonyx-integration"
REPOSITORY_ID = 1172035794
ORGANIZATION = "phpnomad"
RUNNER_GROUP_ID = 1
WORKFLOW_PATH = ".github/workflows/phpunit.yml"
WORKFLOW_ID = 241185941
TRUSTED_PROOF_REF = "refs/tags/phpnomad-jit-proof-2339-identity-v1"
EXPECTED_ACTOR = "alexstandiford"
ASSIGNMENT_OBSERVATION_SECONDS = 600
LOCK_PATH = pathlib.Path("/var/lib/phpnomad-jit/controller.lock")
EXPECTED_JOBS = {
    "phpunit / PHP 8.2 / current": "phpnomad-job-phpunit-8-2-current",
    "phpunit / PHP 8.2 / lowest": "phpnomad-job-phpunit-8-2-lowest",
    "phpunit / PHP 8.3 / current": "phpnomad-job-phpunit-8-3-current",
    "phpunit / PHP 8.3 / lowest": "phpnomad-job-phpunit-8-3-lowest",
    "phpstan / PHP 8.2 / current": "phpnomad-job-phpstan-8-2-current",
    "phpstan / PHP 8.2 / lowest": "phpnomad-job-phpstan-8-2-lowest",
    "phpstan / PHP 8.3 / current": "phpnomad-job-phpstan-8-3-current",
    "phpstan / PHP 8.3 / lowest": "phpnomad-job-phpstan-8-3-lowest",
    "Missing sibling fails, then clean checkout passes": "phpnomad-job-missing-sibling-contract",
    "New static error fails, then clean checkout passes": "phpnomad-job-unrelated-static-error-contract",
}
RUNNER_LABELS = ["self-hosted", "Linux", "X64", "uat", "homelab", "phpnomad-jit"]
RUNNER_NAME = re.compile(r"^phpnomad-jit-[0-9]+-[0-9]+$")


class ControllerError(RuntimeError):
    pass


class GitHub:
    def __init__(self, token: str) -> None:
        self.token = token

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            f"https://api.github.com/{path.lstrip('/')}",
            data=data,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "phpnomad-jit-controller/1",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = response.read()
        except urllib.error.HTTPError as error:
            message = error.read().decode(errors="replace")
            raise ControllerError(f"GitHub API {method} {path} failed with {error.code}: {message}") from error
        return {} if not payload else json.loads(payload)

    def run(self, run_id: int) -> dict:
        return self.request("GET", f"repos/{REPOSITORY}/actions/runs/{run_id}")

    def jobs(self, run_id: int) -> list[dict]:
        payload = self.request("GET", f"repos/{REPOSITORY}/actions/runs/{run_id}/jobs?filter=all&per_page=100")
        return payload["jobs"]

    def job(self, job_id: int) -> dict:
        return self.request("GET", f"repos/{REPOSITORY}/actions/jobs/{job_id}")

    def runner_group(self) -> dict:
        return self.request("GET", f"orgs/{ORGANIZATION}/actions/runner-groups/{RUNNER_GROUP_ID}")

    def selected_repositories(self) -> list[dict]:
        payload = self.request("GET", f"orgs/{ORGANIZATION}/actions/runner-groups/{RUNNER_GROUP_ID}/repositories?per_page=100")
        return payload["repositories"]

    def jit_config(self, runner_name: str, labels: list[str]) -> str:
        payload = self.request(
            "POST",
            f"orgs/{ORGANIZATION}/actions/runners/generate-jitconfig",
            {"name": runner_name, "runner_group_id": RUNNER_GROUP_ID, "work_folder": "_work", "labels": labels},
        )
        return payload["encoded_jit_config"]

    def runners(self) -> list[dict]:
        payload = self.request("GET", f"orgs/{ORGANIZATION}/actions/runner-groups/{RUNNER_GROUP_ID}/runners?per_page=100")
        return payload["runners"]

    def remove_runner(self, runner_id: int) -> None:
        self.request("DELETE", f"orgs/{ORGANIZATION}/actions/runners/{runner_id}")


def run_command(
    arguments: list[str], *, input_text: str | None = None, timeout: int | None = None
) -> subprocess.CompletedProcess[str]:
    if input_text is None:
        return subprocess.run(
            arguments,
            stdin=subprocess.DEVNULL,
            text=True,
            capture_output=True,
            check=True,
            timeout=timeout,
        )
    return subprocess.run(
        arguments,
        input=input_text,
        text=True,
        capture_output=True,
        check=True,
        timeout=timeout,
    )


def validate_run(run: dict, trusted_workflow_sha: str) -> None:
    if run.get("path") != WORKFLOW_PATH:
        raise ControllerError(f"Run path is {run.get('path')!r}, expected {WORKFLOW_PATH!r}")
    if run.get("workflow_id") != WORKFLOW_ID:
        raise ControllerError(f"Run workflow ID is {run.get('workflow_id')!r}, expected {WORKFLOW_ID}")
    if run.get("head_sha") != trusted_workflow_sha:
        raise ControllerError("Run head does not match the trusted workflow commit")
    if run.get("head_branch") != TRUSTED_PROOF_REF.removeprefix("refs/tags/"):
        raise ControllerError(f"Run ref is {run.get('head_branch')!r}, expected tag {TRUSTED_PROOF_REF!r}")
    if run.get("event") != "workflow_dispatch":
        raise ControllerError(f"Run event {run.get('event')!r} is not trusted")
    if (run.get("actor") or {}).get("login") != EXPECTED_ACTOR:
        raise ControllerError(f"Run actor is not the expected operator {EXPECTED_ACTOR!r}")
    if (run.get("triggering_actor") or {}).get("login") != EXPECTED_ACTOR:
        raise ControllerError(f"Run triggering actor is not the expected operator {EXPECTED_ACTOR!r}")


def validate_runner_group(group: dict, repositories: list[dict], trusted_sha: str) -> None:
    expected_workflow = f"{REPOSITORY}/{WORKFLOW_PATH}@{trusted_sha}"
    if group.get("visibility") != "selected":
        raise ControllerError("Runner group visibility is not selected")
    if group.get("allows_public_repositories") is not True:
        raise ControllerError("Runner group does not allow its selected public repository")
    if group.get("restricted_to_workflows") is not True:
        raise ControllerError("Runner group is not restricted to selected workflows")
    if {repo.get("id") for repo in repositories} != {REPOSITORY_ID}:
        raise ControllerError("Runner group repository selection is not the exact trusted repository")
    if set(group.get("selected_workflows", [])) != {expected_workflow}:
        raise ControllerError("Runner group workflow selection is not the exact trusted workflow commit")


def validate_jobs(jobs: list[dict], expected_attempt: int) -> None:
    names = {job["name"] for job in jobs}
    if len(jobs) != len(EXPECTED_JOBS) or len(names) != len(jobs) or names != set(EXPECTED_JOBS):
        missing = sorted(set(EXPECTED_JOBS) - names)
        extra = sorted(names - set(EXPECTED_JOBS))
        raise ControllerError(f"Unexpected job set. Missing={missing}, extra={extra}")
    if any(job.get("run_attempt") != expected_attempt for job in jobs):
        raise ControllerError("Trusted jobs contain a stale or unexpected run attempt")
    job_ids = [job.get("id") for job in jobs]
    if any(not isinstance(job_id, int) for job_id in job_ids) or len(job_ids) != len(set(job_ids)):
        raise ControllerError("Trusted jobs do not have ten distinct numeric IDs")


def runner_record(github: GitHub, runner_name: str) -> dict | None:
    return next((runner for runner in github.runners() if runner["name"] == runner_name), None)


def wait_for_runner(github: GitHub, runner_name: str, *, present: bool, timeout: int) -> dict | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        runner = runner_record(github, runner_name)
        if (runner is not None) == present:
            return runner
        time.sleep(2)
    state = "appear" if present else "disappear"
    raise ControllerError(f"Runner {runner_name} did not {state} within {timeout} seconds")


def validate_job_assignment(job: dict, runner_id: int, runner_name: str) -> None:
    if job.get("runner_id") != runner_id:
        raise ControllerError(f"Job {job.get('id')} used runner ID {job.get('runner_id')}, expected {runner_id}")
    if job.get("runner_name") != runner_name:
        raise ControllerError(f"Job {job.get('id')} used runner {job.get('runner_name')!r}, expected {runner_name!r}")
    if job.get("runner_group_id") != RUNNER_GROUP_ID:
        raise ControllerError(f"Job {job.get('id')} used runner group {job.get('runner_group_id')}, expected {RUNNER_GROUP_ID}")


def validate_runner_labels(runner: dict, expected_labels: list[str]) -> None:
    actual = {label.get("name") for label in runner.get("labels", [])}
    if actual != set(expected_labels):
        raise ControllerError(f"Runner {runner.get('name')} labels differ from the exact job binding")


def wait_for_job_assignment(github: GitHub, job_id: int, runner_id: int, runner_name: str) -> dict:
    deadline = time.monotonic() + ASSIGNMENT_OBSERVATION_SECONDS
    while time.monotonic() < deadline:
        job = github.job(job_id)
        if job.get("runner_id") == runner_id:
            validate_job_assignment(job, runner_id, runner_name)
            return job
        if job.get("status") == "completed":
            raise ControllerError(f"Job {job_id} completed without the expected runner")
        time.sleep(2)
    raise ControllerError(
        f"Job {job_id} did not claim runner {runner_id} within {ASSIGNMENT_OBSERVATION_SECONDS} seconds"
    )


def guarded_jit_config(
    github: GitHub,
    run: dict,
    trusted_sha: str,
    runner_name: str,
    labels: list[str],
) -> str:
    validate_run(run, trusted_sha)
    validate_runner_group(github.runner_group(), github.selected_repositories(), trusted_sha)
    return github.jit_config(runner_name, labels)


def append_summary(path: pathlib.Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, sort_keys=True) + "\n")


def acquire_lock():
    if not LOCK_PATH.is_file():
        raise ControllerError(f"Host provisioner has not created the lock at {LOCK_PATH}")
    stream = LOCK_PATH.open("r+", encoding="utf-8")
    try:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        stream.close()
        raise ControllerError("Another controller or provisioner owns the host lock") from error
    stream.seek(0)
    stream.truncate()
    stream.write(f"controller {os.getpid()}\n")
    stream.flush()
    return stream


def instance_exists(guest_name: str) -> bool:
    result = subprocess.run(["lxc", "info", guest_name], text=True, capture_output=True, check=False, timeout=30)
    if result.returncode == 0:
        return True
    if "not found" in (result.stdout + result.stderr).lower():
        return False
    raise ControllerError(f"Could not read back guest {guest_name}: {(result.stdout + result.stderr).strip()}")


def validate_guest_config(guest_name: str) -> None:
    payload = json.loads(run_command(["lxc", "query", f"/1.0/instances/{guest_name}"], timeout=30).stdout)
    expected_devices = {
        "eth0": {
            "name": "eth0",
            "network": "phpnomad-jit0",
            "security.ipv4_filtering": "true",
            "security.mac_filtering": "true",
            "security.port_isolation": "true",
            "type": "nic",
        },
        "root": {"path": "/", "pool": "phpnomad-jit", "size": "24GiB", "type": "disk"},
    }
    if payload.get("type") != "virtual-machine" or payload.get("profiles") != ["phpnomad-jit"]:
        raise ControllerError(f"Guest {guest_name} is not the exact profile-backed virtual machine")
    if payload.get("devices") != {} or payload.get("expanded_devices") != expected_devices:
        raise ControllerError(f"Guest {guest_name} has an unexpected device or host mount")


def collect_diagnostics(guest_name: str, guest_logs: pathlib.Path) -> bool:
    guest_logs.mkdir(parents=True, exist_ok=True)
    if not instance_exists(guest_name):
        (guest_logs / "guest-not-created.log").write_text("The guest did not exist when cleanup began.\n", encoding="utf-8")
        return True
    pulled = subprocess.run(
        ["lxc", "file", "pull", "-r", f"{guest_name}/opt/actions-runner/_diag", str(guest_logs)],
        text=True, capture_output=True, check=False, timeout=120,
    )
    info = subprocess.run(
        ["lxc", "info", guest_name, "--show-log"], text=True, capture_output=True, check=False, timeout=30
    )
    (guest_logs / "lxd-info.log").write_text(info.stdout + info.stderr, encoding="utf-8")
    if pulled.returncode != 0:
        (guest_logs / "diagnostic-pull-error.log").write_text(pulled.stdout + pulled.stderr, encoding="utf-8")
    return pulled.returncode == 0


def destroy_guest(guest_name: str) -> None:
    errors: list[str] = []
    for _attempt in range(3):
        if not instance_exists(guest_name):
            return
        result = subprocess.run(
            ["lxc", "delete", "--force", guest_name], text=True, capture_output=True, check=False, timeout=120
        )
        if result.returncode != 0:
            errors.append(result.stderr.strip())
        time.sleep(2)
    if instance_exists(guest_name):
        raise ControllerError(f"Guest {guest_name} still exists after cleanup: {errors}")


def remove_registration(github: GitHub, runner_name: str) -> int | None:
    runner = runner_record(github, runner_name)
    if runner is None:
        return None
    runner_id = runner["id"]
    last_error: Exception | None = None
    for _attempt in range(3):
        try:
            github.remove_runner(runner_id)
            wait_for_runner(github, runner_name, present=False, timeout=30)
            return runner_id
        except Exception as error:
            last_error = error
            time.sleep(2)
    raise ControllerError(f"Runner registration {runner_name} survived cleanup: {last_error}")


def wait_for_guest_agent(guest_name: str, timeout: int = 120) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = subprocess.run(["lxc", "exec", guest_name, "--", "true"], text=True, capture_output=True, check=False)
        if result.returncode == 0:
            return
        time.sleep(2)
    raise ControllerError(f"LXD agent in {guest_name} did not start within {timeout} seconds")


def reconcile(github: GitHub, log_root: pathlib.Path) -> None:
    result = run_command(["lxc", "list", "--format", "json"], timeout=30)
    for instance in json.loads(result.stdout):
        name = instance.get("name", "")
        if RUNNER_NAME.fullmatch(name):
            guest_logs = log_root / f"reconciled-{name}-{int(time.time())}"
            diagnostics_pulled = collect_diagnostics(name, guest_logs)
            destroy_guest(name)
            if not diagnostics_pulled:
                raise ControllerError(f"Could not preserve diagnostics from stale guest {name}")
    for runner in github.runners():
        if RUNNER_NAME.fullmatch(runner.get("name", "")):
            remove_registration(github, runner["name"])


def run_guest(
    github: GitHub,
    run: dict,
    run_id: int,
    sequence: int,
    job: dict,
    trusted_sha: str,
    log_root: pathlib.Path,
    timeout: int,
) -> dict:
    runner_name = f"phpnomad-jit-{run_id}-{sequence}"
    if not RUNNER_NAME.fullmatch(runner_name):
        raise ControllerError("Generated runner name failed its own contract")
    if job.get("status") != "queued" or job.get("runner_id", 0) not in {0, None}:
        raise ControllerError(f"Job {job.get('id')} is not an unclaimed queued job")
    guest_name = runner_name
    guest_logs = log_root / guest_name
    if guest_logs.exists():
        guest_logs = log_root / f"{guest_name}-retry-{int(time.time())}"
    guest_logs.mkdir(parents=True, exist_ok=False)
    labels = RUNNER_LABELS + [f"phpnomad-run-{run_id}", EXPECTED_JOBS[job["name"]]]
    encoded_config = guarded_jit_config(github, run, trusted_sha, runner_name, labels)
    runner_id = None
    started = time.time()
    diagnostics_pulled = False
    work_error: BaseException | None = None
    cleanup_errors: list[str] = []

    try:
        run_command(
            ["lxc", "init", "phpnomad-jit-base", guest_name, "--vm", "--profile", "phpnomad-jit"],
            timeout=300,
        )
        validate_guest_config(guest_name)
        run_command(["lxc", "start", guest_name], timeout=120)
        wait_for_guest_agent(guest_name)
        run_command(["lxc", "exec", guest_name, "--", "cloud-init", "status", "--wait"], timeout=300)
        run_command(
            ["lxc", "exec", guest_name, "--", "sh", "-c", "umask 077; tee /run/phpnomad-jitconfig >/dev/null"],
            input_text=encoded_config, timeout=30,
        )
        encoded_config = ""
        with (guest_logs / "runner.stdout.log").open("w", encoding="utf-8") as stdout_log, (guest_logs / "runner.stderr.log").open("w", encoding="utf-8") as stderr_log:
            runner_process = subprocess.Popen(
                ["lxc", "exec", guest_name, "--", "sh", "-c", "cd /opt/actions-runner && config=$(cat /run/phpnomad-jitconfig) && rm -f /run/phpnomad-jitconfig && exec su runner -s /bin/bash -c './run.sh --jitconfig \"$0\"' \"$config\""],
                text=True, stdout=stdout_log, stderr=stderr_log,
            )
            runner = wait_for_runner(github, runner_name, present=True, timeout=120)
            if runner is None:
                raise ControllerError(f"Runner {runner_name} did not register")
            runner_id = runner["id"]
            validate_runner_labels(runner, labels)
            wait_for_job_assignment(github, job["id"], runner_id, runner_name)
            try:
                exit_code = runner_process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                runner_process.terminate()
                try:
                    runner_process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    runner_process.kill()
                    runner_process.wait(timeout=15)
                raise ControllerError(f"Guest {guest_name} exceeded its {timeout}-second timeout")
            if exit_code != 0:
                raise ControllerError(f"Runner process in {guest_name} exited {exit_code}")
            finished_job = github.job(job["id"])
            validate_job_assignment(finished_job, runner_id, runner_name)
            if finished_job.get("conclusion") != "success":
                raise ControllerError(f"Job {job['name']} concluded {finished_job.get('conclusion')}")
    except BaseException as error:
        work_error = error
    finally:
        encoded_config = ""
        try:
            diagnostics_pulled = collect_diagnostics(guest_name, guest_logs)
        except Exception as error:
            cleanup_errors.append(f"diagnostics: {error}")
        try:
            destroy_guest(guest_name)
        except Exception as error:
            cleanup_errors.append(f"guest: {error}")
        try:
            removed_id = remove_registration(github, runner_name)
            if runner_id is None:
                runner_id = removed_id
        except Exception as error:
            cleanup_errors.append(f"registration: {error}")

    if instance_exists(guest_name):
        cleanup_errors.append("guest destruction readback failed")
    try:
        wait_for_runner(github, runner_name, present=False, timeout=30)
    except Exception as error:
        cleanup_errors.append(f"registration readback: {error}")
    if not diagnostics_pulled:
        cleanup_errors.append("runner diagnostics were not preserved")
    if cleanup_errors:
        raise ControllerError(f"Cleanup failed for {guest_name}: {cleanup_errors}")
    if work_error is not None:
        raise work_error
    return {
        "guest": guest_name, "job_id": job["id"], "job_name": job["name"],
        "runner_group_id": RUNNER_GROUP_ID, "runner_id": runner_id, "runner_name": runner_name,
        "started_at": started, "finished_at": time.time(), "guest_destroyed": True,
        "registration_removed": True,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--trusted-workflow-sha", required=True)
    parser.add_argument("--token-file", required=True, type=pathlib.Path)
    parser.add_argument("--log-root", required=True, type=pathlib.Path)
    parser.add_argument("--runner-timeout", type=int, default=2400)
    return parser.parse_args()


def read_token(path: pathlib.Path) -> str:
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode):
        raise ControllerError("Token path is not a regular file")
    if metadata.st_uid != os.getuid():
        raise ControllerError("Token file is not owned by the controller user")
    if stat.S_IMODE(metadata.st_mode) & 0o077:
        raise ControllerError("Token file is accessible by its group or other users")
    token = path.read_text(encoding="utf-8").strip()
    if not token:
        raise ControllerError("Token file is empty")
    return token


def main() -> int:
    args = parse_args()
    lock = acquire_lock()
    try:
        if not re.fullmatch(r"[0-9a-f]{40}", args.trusted_workflow_sha):
            raise ControllerError("Trusted workflow SHA must be 40 lowercase hexadecimal characters")
        token = read_token(args.token_file)
        github = GitHub(token)
        validate_runner_group(github.runner_group(), github.selected_repositories(), args.trusted_workflow_sha)
        reconcile(github, args.log_root)
        run = github.run(args.run_id)
        validate_run(run, args.trusted_workflow_sha)
        run_attempt = run.get("run_attempt")
        if not isinstance(run_attempt, int):
            raise ControllerError("Trusted run has no numeric run attempt")
        deadline = time.monotonic() + 180
        jobs: list[dict] = []
        while time.monotonic() < deadline:
            jobs = github.jobs(args.run_id)
            if len(jobs) == len(EXPECTED_JOBS):
                break
            time.sleep(2)
        validate_jobs(jobs, run_attempt)
        summary_path = args.log_root / "runners.jsonl"
        for sequence, job in enumerate(sorted(jobs, key=lambda item: item["name"]), start=1):
            record = run_guest(
                github,
                run,
                args.run_id,
                sequence,
                github.job(job["id"]),
                args.trusted_workflow_sha,
                args.log_root,
                args.runner_timeout,
            )
            append_summary(summary_path, record)
            print(json.dumps(record, sort_keys=True), flush=True)
        final_jobs = github.jobs(args.run_id)
        validate_jobs(final_jobs, run_attempt)
        incomplete = [job for job in final_jobs if job.get("conclusion") != "success"]
        if incomplete:
            raise ControllerError(f"Trusted jobs did not all pass: {[job['name'] for job in incomplete]}")
        return 0
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda _signum, _frame: sys.exit(143))
    try:
        raise SystemExit(main())
    except ControllerError as error:
        print(f"controller error: {error}", file=sys.stderr)
        raise SystemExit(1)
