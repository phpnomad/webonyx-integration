#!/usr/bin/env python3
"""Run one scoped JIT runner in one disposable LXD VM per trusted job."""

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
from datetime import datetime, timedelta, timezone

REPOSITORY = "phpnomad/webonyx-integration"
REPOSITORY_ID = 1172035794
RELAY_REPOSITORY = "phpnomad/jit-relay"
RELAY_REPOSITORY_ID = 1346438262
RELAY_WORKFLOW_PATH = ".github/workflows/phpnomad-proof.yml"
RELAY_WORKFLOW_ID = 342306073
RELAY_WORKFLOW_NAME = "PHPNomad repository-scoped JIT proof"
RELAY_TRUSTED_REF = "refs/tags/phpnomad-jit-relay-proof-2339-v1"
PUBLIC_HOSTILE_SHA = "74248f2799561d66e5418d5c883db2ecf4cca4c6"
ORGANIZATION = "phpnomad"
RUNNER_GROUP_ID = 1
RUNNER_GROUP_NAME = "Default"
WORKFLOW_PATH = ".github/workflows/phpunit.yml"
WORKFLOW_ID = 241185941
HOSTILE_WORKFLOW_PATH = ".github/workflows/phpstan.yml"
HOSTILE_WORKFLOW_ID = 241185940
HOSTILE_JOB_NAME = "Unselected matching-label claim"
TRUSTED_PROOF_REF = "refs/tags/phpnomad-jit-proof-2339-identity-v1"
EXPECTED_ACTOR = "alexstandiford"
ASSIGNMENT_OBSERVATION_SECONDS = 600
REGISTRATION_SETTLEMENT_SECONDS = 30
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
SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
STATUS_CONTEXTS = {
    "phpunit / PHP 8.2 / current": "phpnomad-uat/phpunit-8.2-current",
    "phpunit / PHP 8.2 / lowest": "phpnomad-uat/phpunit-8.2-lowest",
    "phpunit / PHP 8.3 / current": "phpnomad-uat/phpunit-8.3-current",
    "phpunit / PHP 8.3 / lowest": "phpnomad-uat/phpunit-8.3-lowest",
    "phpstan / PHP 8.2 / current": "phpnomad-uat/phpstan-8.2-current",
    "phpstan / PHP 8.2 / lowest": "phpnomad-uat/phpstan-8.2-lowest",
    "phpstan / PHP 8.3 / current": "phpnomad-uat/phpstan-8.3-current",
    "phpstan / PHP 8.3 / lowest": "phpnomad-uat/phpstan-8.3-lowest",
}
RELAY_CREDENTIAL_PERMISSIONS = {
    "actions": "read",
    "administration": "write",
    "metadata": "read",
}
PUBLIC_CREDENTIAL_PERMISSIONS = {
    "actions": "read",
    "metadata": "read",
    "statuses": "write",
}
CREDENTIAL_TYPE = "github_app_installation_token"
CREDENTIAL_REVOCATION = {
    "method": "DELETE",
    "path": "/installation/token",
    "verification_path": "/installation/repositories",
    "expected_status": 401,
}
MIN_CREDENTIAL_LIFETIME = timedelta(minutes=45)
MAX_CREDENTIAL_LIFETIME = timedelta(minutes=65)


class ControllerError(RuntimeError):
    pass


class GitHubTransport:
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

    def request_status(self, method: str, path: str) -> int:
        request = urllib.request.Request(
            f"https://api.github.com/{path.lstrip('/')}",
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
                response.read()
                return response.status
        except urllib.error.HTTPError as error:
            error.read()
            raise ControllerError(
                f"GitHub API {method} {path} failed with {error.code}"
            ) from error

    def installation_repositories(self) -> list[dict]:
        payload = self.request("GET", "installation/repositories?per_page=100")
        return payload["repositories"]

    def revoke_and_verify(self) -> dict:
        delete_status = self.request_status("DELETE", "installation/token")
        if delete_status != 204:
            raise ControllerError(
                f"Credential revocation returned unexpected status {delete_status}"
            )
        request = urllib.request.Request(
            "https://api.github.com/installation/repositories?per_page=100",
            method="GET",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "phpnomad-jit-controller/1",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                response.read()
        except urllib.error.HTTPError as error:
            error.read()
            if error.code == CREDENTIAL_REVOCATION["expected_status"]:
                return {
                    "delete_status": delete_status,
                    "verification_status": error.code,
                }
            raise ControllerError(
                f"Revoked credential returned unexpected status {error.code}"
            ) from error
        raise ControllerError("Credential remained valid after its revocation request")


class RelayCredentialCleanup:
    """Own every token from its first safe read through final revocation."""

    def __init__(self, log_root: pathlib.Path) -> None:
        self.log_root = log_root
        self.handles: list[dict] = []
        self.cleaned = False

    def __enter__(self) -> "RelayCredentialCleanup":
        return self

    def __exit__(self, _error_type, primary_error, _traceback) -> bool:
        try:
            self.cleanup()
        except BaseException as cleanup_error:
            if primary_error is not None:
                raise ControllerError(
                    f"{primary_error}; credential cleanup also failed: {cleanup_error}"
                ) from cleanup_error
            raise
        return False

    def register_token(self, role: str, path: pathlib.Path) -> dict:
        token_text, file_readback = secure_file_readback(path, f"{role} token file")
        token = token_text.strip()
        handle = {
            "role": role,
            "token": token,
            "token_path": path,
            "token_file": file_readback,
            "revoker": None,
            "memory_targets": [],
        }
        self.handles.append(handle)
        handle["revoker"] = GitHubTransport(token)
        handle["memory_targets"].append(handle["revoker"])
        return handle

    @staticmethod
    def attach_memory_target(handle: dict, target: object) -> None:
        handle["memory_targets"].append(target)

    def cleanup(self) -> None:
        if self.cleaned:
            return
        self.cleaned = True
        errors: list[str] = []
        revocations: dict[str, dict] = {}
        for handle in self.handles:
            token = handle["token"]
            group = revocations.setdefault(
                token,
                {
                    "handles": [],
                    "revoker": handle["revoker"] or GitHubTransport(token),
                    "readback": None,
                    "error": None,
                },
            )
            group["handles"].append(handle)

        for group in revocations.values():
            roles = sorted({handle["role"] for handle in group["handles"]})
            try:
                group["readback"] = group["revoker"].revoke_and_verify()
            except BaseException as error:
                group["error"] = str(error)
                errors.append(f"revocation for roles {roles}: {error}")

        for handle in self.handles:
            handle["token"] = ""
            for target in handle["memory_targets"]:
                if isinstance(target, dict):
                    target["token"] = ""
                else:
                    target.token = ""

        token_paths: dict[str, pathlib.Path] = {}
        for handle in self.handles:
            token_paths.setdefault(os.path.abspath(handle["token_path"]), handle["token_path"])
        for path in token_paths.values():
            try:
                path.unlink(missing_ok=True)
                if path.exists():
                    raise ControllerError(f"Token file {path} survived cleanup")
            except BaseException as error:
                errors.append(f"token file {path}: {error}")

        for group in revocations.values():
            handles = group["handles"]
            paths = sorted({os.path.abspath(handle["token_path"]) for handle in handles})
            try:
                append_summary(
                    self.log_root / "credentials.jsonl",
                    {
                        "phase": "revoked" if group["error"] is None else "revocation_failed",
                        "roles": sorted({handle["role"] for handle in handles}),
                        "revocation": group["readback"],
                        "revocation_error": group["error"],
                        "token_files": [
                            {"path": path, "absent": not pathlib.Path(path).exists()}
                            for path in paths
                        ],
                    },
                )
            except BaseException as error:
                errors.append(f"credential cleanup evidence: {error}")
        if errors:
            raise ControllerError(f"Credential revocation or cleanup failed: {errors}")


class GitHub(GitHubTransport):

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


class RelayGitHub(GitHubTransport):
    """Use only repository-scoped runner endpoints for the private relay."""

    def repository(self) -> dict:
        return self.request("GET", f"repos/{RELAY_REPOSITORY}")

    def workflow(self) -> dict:
        return self.request("GET", f"repos/{RELAY_REPOSITORY}/actions/workflows/{RELAY_WORKFLOW_ID}")

    def run(self, run_id: int) -> dict:
        return self.request("GET", f"repos/{RELAY_REPOSITORY}/actions/runs/{run_id}")

    def jobs(self, run_id: int) -> list[dict]:
        payload = self.request(
            "GET", f"repos/{RELAY_REPOSITORY}/actions/runs/{run_id}/jobs?filter=all&per_page=100"
        )
        return payload["jobs"]

    def job(self, job_id: int) -> dict:
        return self.request("GET", f"repos/{RELAY_REPOSITORY}/actions/jobs/{job_id}")

    def jit_config(self, runner_name: str, labels: list[str]) -> str:
        payload = self.request(
            "POST",
            f"repos/{RELAY_REPOSITORY}/actions/runners/generate-jitconfig",
            {"name": runner_name, "work_folder": "_work", "labels": labels},
        )
        return payload["encoded_jit_config"]

    def runners(self) -> list[dict]:
        payload = self.request("GET", f"repos/{RELAY_REPOSITORY}/actions/runners?per_page=100")
        return payload["runners"]

    def remove_runner(self, runner_id: int) -> None:
        self.request("DELETE", f"repos/{RELAY_REPOSITORY}/actions/runners/{runner_id}")

class PublicGitHub(GitHubTransport):
    """Read public proof state and write only public commit statuses."""

    def run(self, run_id: int) -> dict:
        return self.request("GET", f"repos/{REPOSITORY}/actions/runs/{run_id}")

    def job(self, job_id: int) -> dict:
        return self.request("GET", f"repos/{REPOSITORY}/actions/jobs/{job_id}")

    def create_status(
        self, source_sha: str, context: str, target_url: str, description: str
    ) -> dict:
        return self.request(
            "POST",
            f"repos/{REPOSITORY}/statuses/{source_sha}",
            {
                "state": "success",
                "context": context,
                "target_url": target_url,
                "description": description,
            },
        )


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


def validate_proof_run(run: dict, trusted_workflow_sha: str, workflow_path: str, workflow_id: int) -> None:
    if run.get("path") != workflow_path:
        raise ControllerError(f"Run path is {run.get('path')!r}, expected {workflow_path!r}")
    if run.get("workflow_id") != workflow_id:
        raise ControllerError(f"Run workflow ID is {run.get('workflow_id')!r}, expected {workflow_id}")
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


def validate_run(run: dict, trusted_workflow_sha: str) -> None:
    validate_proof_run(run, trusted_workflow_sha, WORKFLOW_PATH, WORKFLOW_ID)


def validate_hostile_run(run: dict, trusted_workflow_sha: str) -> int:
    validate_proof_run(run, trusted_workflow_sha, HOSTILE_WORKFLOW_PATH, HOSTILE_WORKFLOW_ID)
    run_attempt = run.get("run_attempt")
    if type(run_attempt) is not int or run_attempt < 1:
        raise ControllerError("Hostile run has no positive numeric run attempt")
    return run_attempt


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


def validate_sha(value: str, field: str) -> None:
    if not SHA_PATTERN.fullmatch(value):
        raise ControllerError(f"{field} must be 40 lowercase hexadecimal characters")


def relay_display_title(source_sha: str, graphql_sha: str) -> str:
    return f"PHPNomad JIT proof source={source_sha} sibling={graphql_sha}"


def validate_relay_repository(repository: dict) -> None:
    if repository.get("id") != RELAY_REPOSITORY_ID or repository.get("full_name") != RELAY_REPOSITORY:
        raise ControllerError("Relay repository identity is not exact")
    if repository.get("private") is not True or repository.get("visibility") != "private":
        raise ControllerError("Relay repository is not private")
    if (repository.get("owner") or {}).get("login") != ORGANIZATION:
        raise ControllerError("Relay repository is not owned by the PHPNomad organization")
    if repository.get("archived") is not False or repository.get("disabled") is not False:
        raise ControllerError("Relay repository is archived or disabled")
    if repository.get("default_branch") != "main":
        raise ControllerError("Relay repository default branch is not main")


def validate_relay_workflow(workflow: dict) -> None:
    if workflow.get("id") != RELAY_WORKFLOW_ID:
        raise ControllerError("Relay workflow ID is not exact")
    if workflow.get("path") != RELAY_WORKFLOW_PATH:
        raise ControllerError("Relay workflow path is not exact")
    if workflow.get("name") != RELAY_WORKFLOW_NAME:
        raise ControllerError("Relay workflow name is not exact")
    if workflow.get("state") != "active":
        raise ControllerError("Relay workflow is not active")


def validate_relay_run(
    run: dict, trusted_workflow_sha: str, source_sha: str, graphql_sha: str
) -> int:
    validate_sha(trusted_workflow_sha, "Trusted relay workflow SHA")
    validate_sha(source_sha, "Source SHA")
    validate_sha(graphql_sha, "Sibling GraphQL SHA")
    if run.get("path") != RELAY_WORKFLOW_PATH:
        raise ControllerError("Relay run path is not exact")
    if run.get("workflow_id") != RELAY_WORKFLOW_ID:
        raise ControllerError("Relay run workflow ID is not exact")
    if run.get("head_sha") != trusted_workflow_sha:
        raise ControllerError("Relay run head does not match the trusted workflow commit")
    if run.get("head_branch") != RELAY_TRUSTED_REF.removeprefix("refs/tags/"):
        raise ControllerError("Relay run ref is not the exact trusted proof tag")
    if run.get("event") != "workflow_dispatch":
        raise ControllerError("Relay run event is not workflow_dispatch")
    if (run.get("actor") or {}).get("login") != EXPECTED_ACTOR:
        raise ControllerError("Relay run actor is not the trusted operator")
    if (run.get("triggering_actor") or {}).get("login") != EXPECTED_ACTOR:
        raise ControllerError("Relay run triggering actor is not the trusted operator")
    if (run.get("repository") or {}).get("full_name") != RELAY_REPOSITORY:
        raise ControllerError("Relay run belongs to another repository")
    if run.get("display_title") != relay_display_title(source_sha, graphql_sha):
        raise ControllerError("Relay run does not contain the exact source and sibling inputs")
    run_attempt = run.get("run_attempt")
    if type(run_attempt) is not int or run_attempt < 1:
        raise ControllerError("Relay run has no positive numeric run attempt")
    return run_attempt


def validate_jobs(jobs: list[dict], run_id: int, expected_attempt: int) -> None:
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
    label_sets: list[frozenset[str]] = []
    for job in jobs:
        expected_labels = expected_job_labels(run_id, expected_attempt, EXPECTED_JOBS[job["name"]])
        actual_labels = job.get("labels", [])
        if len(actual_labels) != len(expected_labels) or set(actual_labels) != set(expected_labels):
            raise ControllerError(f"Trusted job {job['name']!r} does not request its exact attempt-scoped labels")
        label_sets.append(frozenset(actual_labels))
    if len(label_sets) != len(set(label_sets)):
        raise ControllerError("Trusted jobs do not have ten unique label sets")


def expected_job_labels(run_id: int, run_attempt: int, job_label: str) -> list[str]:
    return RUNNER_LABELS + [f"phpnomad-run-{run_id}", f"phpnomad-attempt-{run_attempt}", job_label]


def validate_trusted_denial_state(
    trusted_run: dict,
    trusted_jobs: list[dict],
    trusted_run_id: int,
    trusted_attempt: int,
    trusted_sha: str,
    job_label: str,
) -> tuple[dict, list[str]]:
    validate_run(trusted_run, trusted_sha)
    if trusted_run.get("id") != trusted_run_id or trusted_run.get("run_attempt") != trusted_attempt:
        raise ControllerError("Trusted run identity or attempt changed during denial proof")
    matching_names = [name for name, label in EXPECTED_JOBS.items() if label == job_label]
    if len(matching_names) != 1:
        raise ControllerError(f"Denial control job label {job_label!r} is not an exact trusted job label")
    validate_jobs(trusted_jobs, trusted_run_id, trusted_attempt)
    trusted_job = next(job for job in trusted_jobs if job["name"] == matching_names[0])
    labels = expected_job_labels(trusted_run_id, trusted_attempt, job_label)
    if trusted_job.get("status") != "completed" or trusted_job.get("conclusion") != "success":
        raise ControllerError("The matching trusted job has not completed successfully")
    if any(job.get("status") == "queued" and set(job.get("labels", [])) == set(labels) for job in trusted_jobs):
        raise ControllerError("A trusted job with the denial-control labels is still queued")
    return trusted_job, labels


def validate_hostile_denial_state(
    hostile_run: dict,
    hostile_job: dict,
    hostile_run_id: int,
    hostile_attempt: int,
    hostile_job_id: int,
    trusted_sha: str,
    labels: list[str],
) -> None:
    observed_attempt = validate_hostile_run(hostile_run, trusted_sha)
    if hostile_run.get("id") != hostile_run_id or observed_attempt != hostile_attempt:
        raise ControllerError("The hostile proof run identity or attempt changed")
    if hostile_job.get("id") != hostile_job_id or hostile_job.get("run_id") != hostile_run_id:
        raise ControllerError("The hostile job does not belong to the hostile proof run")
    if hostile_job.get("run_attempt") != hostile_attempt:
        raise ControllerError("The hostile job does not belong to the exact hostile run attempt")
    if hostile_job.get("name") != HOSTILE_JOB_NAME:
        raise ControllerError("The hostile job name is not the exact proof control")
    validate_hostile_unassigned(hostile_job, hostile_job_id)
    actual_labels = hostile_job.get("labels", [])
    if len(actual_labels) != len(labels) or set(actual_labels) != set(labels):
        raise ControllerError("The hostile proof job does not request the exact denial-control labels")


def validate_denial_control(
    trusted_run: dict,
    trusted_jobs: list[dict],
    hostile_run: dict,
    hostile_job: dict,
    trusted_run_id: int,
    trusted_attempt: int,
    hostile_run_id: int,
    hostile_job_id: int,
    trusted_sha: str,
    job_label: str,
) -> tuple[dict, list[str]]:
    trusted_job, labels = validate_trusted_denial_state(
        trusted_run, trusted_jobs, trusted_run_id, trusted_attempt, trusted_sha, job_label
    )
    hostile_attempt = validate_hostile_run(hostile_run, trusted_sha)
    validate_hostile_denial_state(
        hostile_run,
        hostile_job,
        hostile_run_id,
        hostile_attempt,
        hostile_job_id,
        trusted_sha,
        labels,
    )
    return trusted_job, labels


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


def validate_job_identity(job: dict, runner_id: int, runner_name: str) -> None:
    if job.get("runner_id") != runner_id:
        raise ControllerError(f"Job {job.get('id')} used runner ID {job.get('runner_id')}, expected {runner_id}")
    if job.get("runner_name") != runner_name:
        raise ControllerError(f"Job {job.get('id')} used runner {job.get('runner_name')!r}, expected {runner_name!r}")


def validate_job_assignment(job: dict, runner_id: int, runner_name: str) -> None:
    validate_job_identity(job, runner_id, runner_name)
    if job.get("runner_group_id") != RUNNER_GROUP_ID:
        raise ControllerError(
            f"Job {job.get('id')} used runner group {job.get('runner_group_id')}, expected {RUNNER_GROUP_ID}"
        )
    if job.get("runner_group_name") != RUNNER_GROUP_NAME:
        raise ControllerError(
            f"Job {job.get('id')} used runner group name {job.get('runner_group_name')!r}, expected {RUNNER_GROUP_NAME!r}"
        )


def validate_relay_job_assignment(
    job: dict, runner_id: int, runner_name: str, repository_runners: list[dict]
) -> dict:
    validate_job_identity(job, runner_id, runner_name)
    matching = [
        runner
        for runner in repository_runners
        if runner.get("id") == runner_id and runner.get("name") == runner_name
    ]
    if len(matching) != 1:
        raise ControllerError(
            f"Runner {runner_id} named {runner_name!r} is not an exact member of {RELAY_REPOSITORY}"
        )
    return matching[0]


def observed_runner_group(job: dict) -> dict:
    if "runner_group_id" not in job or "runner_group_name" not in job:
        raise ControllerError(f"Job {job.get('id')} has no complete runner-group readback")
    return {
        "runner_group_id": job["runner_group_id"],
        "runner_group_name": job["runner_group_name"],
    }


def validate_runner_labels(runner: dict, expected_labels: list[str]) -> None:
    actual = {label.get("name") for label in runner.get("labels", [])}
    if len(runner.get("labels", [])) != len(expected_labels) or actual != set(expected_labels):
        raise ControllerError(f"Runner {runner.get('name')} labels differ from the exact job binding")


def wait_for_job_assignment(
    github: GitHub,
    job_id: int,
    runner_id: int,
    runner_name: str,
) -> dict:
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


def validate_online_idle_runner(runner: dict | None, runner_id: int, runner_name: str, labels: list[str]) -> None:
    if runner is None or runner.get("id") != runner_id or runner.get("name") != runner_name:
        raise ControllerError("The denial-control runner registration changed during observation")
    validate_runner_labels(runner, labels)
    if runner.get("status") != "online" or runner.get("busy") is not False:
        raise ControllerError("The denial-control runner is not online and idle")


def validate_hostile_unassigned(job: dict, hostile_job_id: int) -> None:
    if job.get("id") != hostile_job_id or job.get("status") != "queued" or job.get("conclusion") is not None:
        raise ControllerError("The hostile proof job left its queued state")
    if any(
        job.get(field) not in {None, 0, ""}
        for field in ("runner_id", "runner_name", "runner_group_id", "runner_group_name")
    ):
        raise ControllerError("The hostile proof job acquired a runner or group assignment")


def observe_denied_assignment(
    github: GitHub,
    trusted_run_id: int,
    trusted_attempt: int,
    trusted_sha: str,
    job_label: str,
    hostile_run_id: int,
    hostile_attempt: int,
    hostile_job_id: int,
    runner_id: int,
    runner_name: str,
    labels: list[str],
    runner_process: subprocess.Popen,
) -> dict:
    deadline = time.monotonic() + ASSIGNMENT_OBSERVATION_SECONDS
    last_job: dict = {}
    while time.monotonic() < deadline:
        trusted_run = github.run(trusted_run_id)
        trusted_jobs = github.jobs(trusted_run_id)
        _trusted_job, current_labels = validate_trusted_denial_state(
            trusted_run, trusted_jobs, trusted_run_id, trusted_attempt, trusted_sha, job_label
        )
        if current_labels != labels:
            raise ControllerError("Trusted denial-control labels changed during observation")
        hostile_run = github.run(hostile_run_id)
        last_job = github.job(hostile_job_id)
        validate_hostile_denial_state(
            hostile_run, last_job, hostile_run_id, hostile_attempt, hostile_job_id, trusted_sha, labels
        )
        validate_online_idle_runner(runner_record(github, runner_name), runner_id, runner_name, labels)
        if runner_process.poll() is not None:
            raise ControllerError("The denial-control listener exited before the observation window ended")
        time.sleep(2)
    trusted_run = github.run(trusted_run_id)
    trusted_jobs = github.jobs(trusted_run_id)
    _trusted_job, current_labels = validate_trusted_denial_state(
        trusted_run, trusted_jobs, trusted_run_id, trusted_attempt, trusted_sha, job_label
    )
    if current_labels != labels:
        raise ControllerError("Trusted denial-control labels changed during observation")
    hostile_run = github.run(hostile_run_id)
    last_job = github.job(hostile_job_id)
    validate_hostile_denial_state(
        hostile_run, last_job, hostile_run_id, hostile_attempt, hostile_job_id, trusted_sha, labels
    )
    validate_online_idle_runner(runner_record(github, runner_name), runner_id, runner_name, labels)
    if runner_process.poll() is not None:
        raise ControllerError("The denial-control listener exited before the observation window ended")
    return last_job


def stop_runner_process(runner_process: subprocess.Popen) -> None:
    if runner_process.poll() is not None:
        return
    runner_process.terminate()
    try:
        runner_process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        runner_process.kill()
        runner_process.wait(timeout=15)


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


def validate_public_hostile_control(
    hostile_run: dict,
    hostile_job: dict,
    relay_run_id: int,
    relay_attempt: int,
    hostile_run_id: int,
    hostile_job_id: int,
    job_label: str,
) -> None:
    hostile_attempt = validate_hostile_run(hostile_run, PUBLIC_HOSTILE_SHA)
    labels = expected_job_labels(relay_run_id, relay_attempt, job_label)
    validate_hostile_denial_state(
        hostile_run,
        hostile_job,
        hostile_run_id,
        hostile_attempt,
        hostile_job_id,
        PUBLIC_HOSTILE_SHA,
        labels,
    )


def validate_relay_control(
    github: RelayGitHub,
    public_github: PublicGitHub,
    run: dict,
    trusted_sha: str,
    source_sha: str,
    graphql_sha: str,
    hostile: dict,
) -> int:
    validate_relay_repository(github.repository())
    validate_relay_workflow(github.workflow())
    run_id = run.get("id")
    if type(run_id) is not int:
        raise ControllerError("Relay run has no numeric ID")
    current_run = github.run(run_id)
    relay_attempt = validate_relay_run(current_run, trusted_sha, source_sha, graphql_sha)
    if current_run.get("id") != run_id or current_run.get("run_attempt") != run.get("run_attempt"):
        raise ControllerError("Relay run identity or attempt changed before JIT generation")
    validate_jobs(github.jobs(run_id), run_id, relay_attempt)
    validate_public_hostile_control(
        public_github.run(hostile["run_id"]),
        public_github.job(hostile["job_id"]),
        run_id,
        relay_attempt,
        hostile["run_id"],
        hostile["job_id"],
        hostile["job_label"],
    )
    return relay_attempt


def guarded_relay_jit_config(
    github: RelayGitHub,
    public_github: PublicGitHub,
    run: dict,
    trusted_sha: str,
    source_sha: str,
    graphql_sha: str,
    hostile: dict,
    runner_name: str,
    labels: list[str],
) -> str:
    validate_relay_control(
        github, public_github, run, trusted_sha, source_sha, graphql_sha, hostile
    )
    return github.jit_config(runner_name, labels)


def wait_for_relay_assignment(
    github: RelayGitHub,
    public_github: PublicGitHub,
    run: dict,
    job_id: int,
    runner_id: int,
    runner_name: str,
    trusted_sha: str,
    source_sha: str,
    graphql_sha: str,
    hostile: dict,
) -> tuple[dict, dict]:
    deadline = time.monotonic() + ASSIGNMENT_OBSERVATION_SECONDS
    while time.monotonic() < deadline:
        validate_relay_run(github.run(run["id"]), trusted_sha, source_sha, graphql_sha)
        validate_public_hostile_control(
            public_github.run(hostile["run_id"]),
            public_github.job(hostile["job_id"]),
            run["id"],
            run["run_attempt"],
            hostile["run_id"],
            hostile["job_id"],
            hostile["job_label"],
        )
        job = github.job(job_id)
        if job.get("runner_id") == runner_id:
            repository_runner = validate_relay_job_assignment(
                job, runner_id, runner_name, github.runners()
            )
            return job, repository_runner
        if job.get("status") == "completed":
            raise ControllerError(f"Relay job {job_id} completed without the expected runner")
        time.sleep(2)
    raise ControllerError(
        f"Relay job {job_id} did not claim runner {runner_id} within {ASSIGNMENT_OBSERVATION_SECONDS} seconds"
    )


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


def settle_late_registration(github: GitHub, runner_name: str) -> int | None:
    deadline = time.monotonic() + REGISTRATION_SETTLEMENT_SECONDS
    removed_id: int | None = None
    while time.monotonic() < deadline:
        runner = runner_record(github, runner_name)
        if runner is not None:
            removed_id = runner["id"]
            github.remove_runner(removed_id)
            wait_for_runner(github, runner_name, present=False, timeout=30)
        time.sleep(2)
    runner = runner_record(github, runner_name)
    if runner is not None:
        removed_id = runner["id"]
        github.remove_runner(removed_id)
        wait_for_runner(github, runner_name, present=False, timeout=30)
    if runner_record(github, runner_name) is not None:
        raise ControllerError(
            f"Runner registration {runner_name} survived the {REGISTRATION_SETTLEMENT_SECONDS}-second settlement window"
        )
    return removed_id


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
    github: GitHub | RelayGitHub,
    run: dict,
    run_id: int,
    sequence: int,
    job: dict | None,
    trusted_sha: str,
    log_root: pathlib.Path,
    timeout: int,
    denial: dict | None = None,
    relay: dict | None = None,
    public_github: PublicGitHub | None = None,
) -> dict:
    if denial is not None and relay is not None:
        raise ControllerError("Public denial mode and private relay mode cannot be combined")
    if relay is not None and public_github is None:
        raise ControllerError("Private relay mode requires its separate public client")
    runner_name = f"phpnomad-jit-{run_id}-{sequence}"
    if not RUNNER_NAME.fullmatch(runner_name):
        raise ControllerError("Generated runner name failed its own contract")
    if denial is None:
        if job is None or job.get("status") != "queued" or job.get("runner_id", 0) not in {0, None}:
            raise ControllerError(f"Job {None if job is None else job.get('id')} is not an unclaimed queued job")
        run_attempt = run.get("run_attempt")
        if type(run_attempt) is not int or run_attempt < 1:
            raise ControllerError("Trusted run has no positive numeric run attempt")
        labels = expected_job_labels(run_id, run_attempt, EXPECTED_JOBS[job["name"]])
        observed_job = job
    else:
        run_attempt = run.get("run_attempt")
        if type(run_attempt) is not int or run_attempt < 1:
            raise ControllerError("Trusted run has no positive numeric run attempt")
        trusted_jobs = github.jobs(run_id)
        validate_jobs(trusted_jobs, run_id, run_attempt)
        hostile_run = github.run(denial["run_id"])
        hostile_job = github.job(denial["job_id"])
        hostile_attempt = validate_hostile_run(hostile_run, trusted_sha)
        job, labels = validate_denial_control(
            run,
            trusted_jobs,
            hostile_run,
            hostile_job,
            run_id,
            run_attempt,
            denial["run_id"],
            denial["job_id"],
            trusted_sha,
            denial["job_label"],
        )
        observed_job = hostile_job
    guest_name = runner_name
    guest_logs = log_root / guest_name
    if guest_logs.exists():
        guest_logs = log_root / f"{guest_name}-retry-{int(time.time())}"
    guest_logs.mkdir(parents=True, exist_ok=False)
    encoded_config = ""
    runner_id = None
    started = time.time()
    diagnostics_pulled = False
    work_error: BaseException | None = None
    cleanup_errors: list[str] = []
    runner_process: subprocess.Popen | None = None
    jit_request_started = False
    jit_response_received = False
    assignment_job: dict | None = None
    repository_runner: dict | None = None
    finished_job: dict | None = None

    try:
        jit_request_started = True
        if relay is None:
            encoded_config = guarded_jit_config(github, run, trusted_sha, runner_name, labels)
        else:
            encoded_config = guarded_relay_jit_config(
                github,
                public_github,
                run,
                trusted_sha,
                relay["source_sha"],
                relay["graphql_sha"],
                relay["hostile"],
                runner_name,
                labels,
            )
        jit_response_received = True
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
            if denial is None:
                validate_runner_labels(runner, labels)
                if relay is None:
                    assignment_job = wait_for_job_assignment(
                        github, job["id"], runner_id, runner_name
                    )
                else:
                    assignment_job, repository_runner = wait_for_relay_assignment(
                        github,
                        public_github,
                        run,
                        job["id"],
                        runner_id,
                        runner_name,
                        trusted_sha,
                        relay["source_sha"],
                        relay["graphql_sha"],
                        relay["hostile"],
                    )
                try:
                    exit_code = runner_process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    stop_runner_process(runner_process)
                    raise ControllerError(f"Guest {guest_name} exceeded its {timeout}-second timeout")
                if exit_code != 0:
                    raise ControllerError(f"Runner process in {guest_name} exited {exit_code}")
                finished_job = github.job(job["id"])
                if relay is None:
                    validate_job_assignment(finished_job, runner_id, runner_name)
                else:
                    validate_job_identity(finished_job, runner_id, runner_name)
                if finished_job.get("conclusion") != "success":
                    raise ControllerError(f"Job {job['name']} concluded {finished_job.get('conclusion')}")
                if relay is not None:
                    validate_public_hostile_control(
                        public_github.run(relay["hostile"]["run_id"]),
                        public_github.job(relay["hostile"]["job_id"]),
                        run_id,
                        run_attempt,
                        relay["hostile"]["run_id"],
                        relay["hostile"]["job_id"],
                        relay["hostile"]["job_label"],
                    )
            else:
                validate_online_idle_runner(runner, runner_id, runner_name, labels)
                observe_denied_assignment(
                    github,
                    run_id,
                    run_attempt,
                    trusted_sha,
                    denial["job_label"],
                    denial["run_id"],
                    hostile_attempt,
                    observed_job["id"],
                    runner_id,
                    runner_name,
                    labels,
                    runner_process,
                )
                stop_runner_process(runner_process)
    except BaseException as error:
        work_error = error
    finally:
        encoded_config = ""
        if runner_process is not None:
            try:
                stop_runner_process(runner_process)
            except Exception as error:
                cleanup_errors.append(f"listener: {error}")
        try:
            diagnostics_pulled = collect_diagnostics(guest_name, guest_logs)
        except Exception as error:
            cleanup_errors.append(f"diagnostics: {error}")
        try:
            destroy_guest(guest_name)
        except Exception as error:
            cleanup_errors.append(f"guest: {error}")
        try:
            if jit_request_started and not jit_response_received:
                removed_id = settle_late_registration(github, runner_name)
            else:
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
    if relay is not None and repository_runner is None:
        raise ControllerError("Relay scope evidence was not preserved from the repository runner set")
    evidence_job = finished_job or assignment_job or observed_job
    group_readback = observed_runner_group(evidence_job)
    record = {
        "guest": guest_name, "job_id": observed_job["id"], "job_name": observed_job["name"],
        "runner_group_id": group_readback["runner_group_id"],
        "runner_group_name": group_readback["runner_group_name"],
        "runner_id": runner_id, "runner_name": runner_name,
        "started_at": started, "finished_at": time.time(), "guest_destroyed": True,
        "registration_removed": True,
    }
    if relay is not None:
        record["runner_scope"] = RELAY_REPOSITORY
        record["runner_scope_evidence"] = {
            "jit_endpoint": f"repos/{RELAY_REPOSITORY}/actions/runners/generate-jitconfig",
            "repository_id": RELAY_REPOSITORY_ID,
            "repository_runner_id": repository_runner["id"],
            "repository_runner_name": repository_runner["name"],
        }
    if denial is not None:
        record["hostile_unassigned_for_seconds"] = ASSIGNMENT_OBSERVATION_SECONDS
    return record


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--trusted-workflow-sha", required=True)
    parser.add_argument("--token-file", type=pathlib.Path)
    parser.add_argument("--relay-token-file", type=pathlib.Path)
    parser.add_argument("--relay-credential-evidence", type=pathlib.Path)
    parser.add_argument("--public-token-file", type=pathlib.Path)
    parser.add_argument("--public-credential-evidence", type=pathlib.Path)
    parser.add_argument("--log-root", required=True, type=pathlib.Path)
    parser.add_argument("--runner-timeout", type=int, default=2400)
    parser.add_argument("--denial-hostile-run-id", type=int)
    parser.add_argument("--denial-hostile-job-id", type=int)
    parser.add_argument("--denial-job-label", choices=sorted(EXPECTED_JOBS.values()))
    parser.add_argument("--relay", action="store_true")
    parser.add_argument("--source-sha")
    parser.add_argument("--graphql-sha")
    parser.add_argument("--public-hostile-run-id", type=int)
    parser.add_argument("--public-hostile-job-id", type=int)
    parser.add_argument("--public-hostile-job-label", choices=sorted(EXPECTED_JOBS.values()))
    return parser.parse_args()


def denial_request(args: argparse.Namespace) -> dict | None:
    values = (args.denial_hostile_run_id, args.denial_hostile_job_id, args.denial_job_label)
    if any(value is not None for value in values) and not all(value is not None for value in values):
        raise ControllerError("Denial-only mode requires the hostile run ID, hostile job ID, and trusted job label")
    if all(value is not None for value in values):
        return {"run_id": values[0], "job_id": values[1], "job_label": values[2]}
    return None


def relay_request(args: argparse.Namespace) -> dict | None:
    values = (
        args.source_sha,
        args.graphql_sha,
        args.public_hostile_run_id,
        args.public_hostile_job_id,
        args.public_hostile_job_label,
    )
    if args.relay is False:
        if any(value is not None for value in values):
            raise ControllerError("Private relay options require --relay")
        return None
    if not all(value is not None for value in values):
        raise ControllerError(
            "Private relay mode requires source SHA, sibling SHA, and the complete public hostile control"
        )
    validate_sha(args.source_sha, "Source SHA")
    validate_sha(args.graphql_sha, "Sibling GraphQL SHA")
    return {
        "source_sha": args.source_sha,
        "graphql_sha": args.graphql_sha,
        "hostile": {
            "run_id": args.public_hostile_run_id,
            "job_id": args.public_hostile_job_id,
            "job_label": args.public_hostile_job_label,
        },
    }


def credential_request(args: argparse.Namespace, relay: dict | None) -> dict | None:
    relay_values = (
        args.relay_token_file,
        args.relay_credential_evidence,
        args.public_token_file,
        args.public_credential_evidence,
    )
    if relay is None:
        if args.token_file is None:
            raise ControllerError("Organization runner mode requires --token-file")
        if any(value is not None for value in relay_values):
            raise ControllerError("Private credential options require --relay")
        return None
    if args.token_file is not None:
        raise ControllerError("Private relay mode rejects the shared --token-file authority")
    if not all(value is not None for value in relay_values):
        raise ControllerError(
            "Private relay mode requires distinct relay and public token and evidence files"
        )
    return {
        "relay_token_file": args.relay_token_file,
        "relay_evidence_file": args.relay_credential_evidence,
        "public_token_file": args.public_token_file,
        "public_evidence_file": args.public_credential_evidence,
    }


def publish_relay_status(
    github: PublicGitHub, relay: dict, job: dict, record: dict, status_path: pathlib.Path
) -> dict | None:
    context = STATUS_CONTEXTS.get(job["name"])
    if context is None:
        return None
    if record.get("guest_destroyed") is not True or record.get("registration_removed") is not True:
        raise ControllerError("Relay cleanup is not proven, so a success status cannot be published")
    target_url = job.get("html_url")
    if not isinstance(target_url, str) or not target_url.startswith(
        f"https://github.com/{RELAY_REPOSITORY}/actions/runs/"
    ):
        raise ControllerError(f"Relay job {job.get('id')} has no exact private evidence URL")
    description = f"GraphQL {relay['graphql_sha'][:12]}, relay job {job['id']}"
    status = github.create_status(
        relay["source_sha"], context, target_url, description
    )
    if (
        status.get("state") != "success"
        or status.get("context") != context
        or status.get("target_url") != target_url
        or status.get("description") != description
        or status.get("sha") != relay["source_sha"]
        or type(status.get("id")) is not int
    ):
        raise ControllerError(f"GitHub did not read back the exact success status for {context}")
    append_summary(
        status_path,
        {
            "context": context,
            "description": description,
            "job_id": job["id"],
            "runner_id": record["runner_id"],
            "source_sha": relay["source_sha"],
            "graphql_sha": relay["graphql_sha"],
            "state": status.get("state"),
            "status_id": status.get("id"),
            "target_url": target_url,
        },
    )
    return status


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


def secure_file_readback(path: pathlib.Path, label: str) -> tuple[str, dict]:
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode):
        raise ControllerError(f"{label} path is not a regular file")
    if metadata.st_uid != os.getuid():
        raise ControllerError(f"{label} is not owned by the controller user")
    mode = stat.S_IMODE(metadata.st_mode)
    if mode != 0o600:
        raise ControllerError(f"{label} must have exact mode 0600")
    content = path.read_text(encoding="utf-8")
    if not content.strip():
        raise ControllerError(f"{label} is empty")
    return content, {
        "path": str(path),
        "mode": "0600",
        "owner_uid": metadata.st_uid,
        "regular_file": True,
        "device": metadata.st_dev,
        "inode": metadata.st_ino,
    }


def contains_credential_secret(value) -> bool:
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).lower() in {"authorization", "encoded_jit_config", "token"}:
                return True
            if contains_credential_secret(child):
                return True
    elif isinstance(value, list):
        return any(contains_credential_secret(child) for child in value)
    return False


def parse_credential_expiry(value: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ControllerError("Credential expiry must be an exact UTC timestamp ending in Z")
    try:
        expiry = datetime.fromisoformat(value.removesuffix("Z") + "+00:00")
    except ValueError as error:
        raise ControllerError("Credential expiry is not a valid timestamp") from error
    if expiry.tzinfo is None:
        raise ControllerError("Credential expiry has no timezone")
    return expiry.astimezone(timezone.utc)


def load_credential(
    role: str,
    token_handle: dict,
    evidence_text: str,
    evidence_file: dict,
    repository: str,
    repository_id: int,
    permissions: dict,
    *,
    now: datetime | None = None,
) -> dict:
    try:
        evidence = json.loads(evidence_text)
    except json.JSONDecodeError as error:
        raise ControllerError(f"{role} credential evidence is not valid JSON") from error
    if contains_credential_secret(evidence):
        raise ControllerError(f"{role} credential evidence contains a secret field")
    if evidence.get("credential_type") != CREDENTIAL_TYPE:
        raise ControllerError(f"{role} credential is not a GitHub App installation token")
    creation = evidence.get("creation_response")
    if not isinstance(creation, dict):
        raise ControllerError(f"{role} credential has no sanitized creation response")
    repositories = creation.get("repositories")
    if not isinstance(repositories, list) or [
        (item.get("id"), item.get("full_name")) for item in repositories
    ] != [(repository_id, repository)]:
        raise ControllerError(f"{role} credential is not scoped to only {repository}")
    if creation.get("permissions") != permissions:
        raise ControllerError(f"{role} credential permissions are not exact")
    if evidence.get("revocation") != CREDENTIAL_REVOCATION:
        raise ControllerError(f"{role} credential has no exact revocation contract")
    expires_at = creation.get("expires_at")
    expiry = parse_credential_expiry(expires_at)
    current = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    remaining = expiry - current
    if remaining < MIN_CREDENTIAL_LIFETIME or remaining > MAX_CREDENTIAL_LIFETIME:
        raise ControllerError(
            f"{role} credential expiry is outside the 45-to-65-minute temporary window"
        )
    return {
        "role": role,
        "token": token_handle["token"],
        "token_path": token_handle["token_path"],
        "repository": repository,
        "repository_id": repository_id,
        "permissions": permissions,
        "expires_at": expires_at,
        "token_file": token_handle["token_file"],
        "evidence_file": evidence_file,
        "revocation": CREDENTIAL_REVOCATION,
    }


def validate_credential_repository_readback(
    role: str, repositories: list[dict], expected_repository: str, expected_id: int
) -> list[dict]:
    observed = [
        {"id": repository.get("id"), "full_name": repository.get("full_name")}
        for repository in repositories
    ]
    if observed != [{"id": expected_id, "full_name": expected_repository}]:
        raise ControllerError(
            f"{role} credential live repository readback is not only {expected_repository}"
        )
    return observed


def prepare_relay_credentials(
    request: dict,
    log_root: pathlib.Path,
    cleanup: RelayCredentialCleanup,
    *,
    now: datetime | None = None,
) -> dict:
    relay_handle = cleanup.register_token("relay", request["relay_token_file"])
    public_handle = cleanup.register_token("public", request["public_token_file"])
    relay_evidence_text, relay_evidence_file = secure_file_readback(
        request["relay_evidence_file"], "relay credential evidence file"
    )
    public_evidence_text, public_evidence_file = secure_file_readback(
        request["public_evidence_file"], "public credential evidence file"
    )
    if (relay_handle["token_file"]["device"], relay_handle["token_file"]["inode"]) == (
        public_handle["token_file"]["device"],
        public_handle["token_file"]["inode"],
    ):
        raise ControllerError("Relay and public credentials reuse one token file")
    if (relay_evidence_file["device"], relay_evidence_file["inode"]) == (
        public_evidence_file["device"],
        public_evidence_file["inode"],
    ):
        raise ControllerError("Relay and public credentials reuse one evidence file")
    if relay_handle["token"] == public_handle["token"]:
        raise ControllerError("Relay and public credentials reuse one token value")
    relay_credential = load_credential(
        "relay",
        relay_handle,
        relay_evidence_text,
        relay_evidence_file,
        RELAY_REPOSITORY,
        RELAY_REPOSITORY_ID,
        RELAY_CREDENTIAL_PERMISSIONS,
        now=now,
    )
    cleanup.attach_memory_target(relay_handle, relay_credential)
    public_credential = load_credential(
        "public",
        public_handle,
        public_evidence_text,
        public_evidence_file,
        REPOSITORY,
        REPOSITORY_ID,
        PUBLIC_CREDENTIAL_PERMISSIONS,
        now=now,
    )
    cleanup.attach_memory_target(public_handle, public_credential)
    relay_github = RelayGitHub(relay_credential["token"])
    public_github = PublicGitHub(public_credential["token"])
    cleanup.attach_memory_target(relay_handle, relay_github)
    cleanup.attach_memory_target(public_handle, public_github)
    state = {
        "relay": relay_credential,
        "public": public_credential,
        "relay_github": relay_github,
        "public_github": public_github,
    }
    for credential, github in (
        (relay_credential, relay_github),
        (public_credential, public_github),
    ):
        live_repositories = validate_credential_repository_readback(
            credential["role"],
            github.installation_repositories(),
            credential["repository"],
            credential["repository_id"],
        )
        append_summary(
            log_root / "credentials.jsonl",
            {
                "phase": "preflight",
                "role": credential["role"],
                "credential_type": CREDENTIAL_TYPE,
                "repository_readback": live_repositories,
                "permissions": credential["permissions"],
                "expires_at": credential["expires_at"],
                "token_file": credential["token_file"],
                "evidence_file": credential["evidence_file"],
                "revocation": credential["revocation"],
            },
        )
    return state


def run_relay_with_cleanup(
    request: dict,
    log_root: pathlib.Path,
    operation,
    *,
    now: datetime | None = None,
):
    with RelayCredentialCleanup(log_root) as cleanup:
        state = prepare_relay_credentials(request, log_root, cleanup, now=now)
        return operation(state)


def execute_controller(
    args: argparse.Namespace,
    denial: dict | None,
    relay: dict | None,
    github: GitHub | RelayGitHub,
    public_github: PublicGitHub | None,
) -> int:
    validate_sha(args.trusted_workflow_sha, "Trusted workflow SHA")
    if relay is None:
        validate_runner_group(
            github.runner_group(), github.selected_repositories(), args.trusted_workflow_sha
        )
    else:
        validate_relay_repository(github.repository())
        validate_relay_workflow(github.workflow())
    reconcile(github, args.log_root)
    run = github.run(args.run_id)
    if relay is None:
        validate_run(run, args.trusted_workflow_sha)
        run_attempt = run.get("run_attempt")
        if not isinstance(run_attempt, int):
            raise ControllerError("Trusted run has no numeric run attempt")
    else:
        run_attempt = validate_relay_run(
            run, args.trusted_workflow_sha, relay["source_sha"], relay["graphql_sha"]
        )
    deadline = time.monotonic() + 180
    jobs: list[dict] = []
    while time.monotonic() < deadline:
        jobs = github.jobs(args.run_id)
        if len(jobs) == len(EXPECTED_JOBS):
            break
        time.sleep(2)
    validate_jobs(jobs, args.run_id, run_attempt)
    summary_path = args.log_root / "runners.jsonl"
    if denial is not None:
        record = run_guest(
            github,
            run,
            args.run_id,
            len(EXPECTED_JOBS) + 1,
            None,
            args.trusted_workflow_sha,
            args.log_root,
            args.runner_timeout,
            denial,
        )
        append_summary(summary_path, record)
        print(json.dumps(record, sort_keys=True), flush=True)
        return 0
    for sequence, job in enumerate(sorted(jobs, key=lambda item: item["name"]), start=1):
        current_job = github.job(job["id"])
        record = run_guest(
            github,
            run,
            args.run_id,
            sequence,
            current_job,
            args.trusted_workflow_sha,
            args.log_root,
            args.runner_timeout,
            relay=relay,
            public_github=public_github,
        )
        append_summary(summary_path, record)
        if relay is not None:
            publish_relay_status(
                public_github,
                relay,
                current_job,
                record,
                args.log_root / "statuses.jsonl",
            )
        print(json.dumps(record, sort_keys=True), flush=True)
    final_jobs = github.jobs(args.run_id)
    validate_jobs(final_jobs, args.run_id, run_attempt)
    incomplete = [job for job in final_jobs if job.get("conclusion") != "success"]
    if incomplete:
        raise ControllerError(f"Trusted jobs did not all pass: {[job['name'] for job in incomplete]}")
    if relay is not None:
        validate_relay_control(
            github,
            public_github,
            github.run(args.run_id),
            args.trusted_workflow_sha,
            relay["source_sha"],
            relay["graphql_sha"],
            relay["hostile"],
        )
    return 0


def main() -> int:
    args = parse_args()
    denial = denial_request(args)
    relay = relay_request(args)
    credential_files = credential_request(args, relay)
    if denial is not None and relay is not None:
        raise ControllerError("Public denial mode and private relay mode cannot be combined")
    lock = acquire_lock()
    try:
        if relay is None:
            return execute_controller(
                args, denial, relay, GitHub(read_token(args.token_file)), None
            )
        return run_relay_with_cleanup(
            credential_files,
            args.log_root,
            lambda state: execute_controller(
                args,
                denial,
                relay,
                state["relay_github"],
                state["public_github"],
            ),
        )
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
