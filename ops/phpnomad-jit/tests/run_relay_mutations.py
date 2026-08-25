#!/usr/bin/env python3
"""Prove the private-relay guard tests kill representative hostile mutations."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys


ROOT = pathlib.Path(__file__).parents[3]
CONTROLLER = ROOT / "ops/phpnomad-jit/controller.py"
MUTATED = ROOT / "ops/phpnomad-jit/controller.mutation.py"
TEST_FILE = ROOT / "ops/phpnomad-jit/tests/test_controller.py"

MUTATIONS = [
    (
        "relay privacy guard removed",
        '    if repository.get("private") is not True or repository.get("visibility") != "private":\n'
        '        raise ControllerError("Relay repository is not private")',
        '    if False:\n        raise ControllerError("Relay repository is not private")',
        "RelayRepositoryAndWorkflowTest.test_rejects_every_repository_identity_or_privacy_drift",
    ),
    (
        "workflow ID guard removed",
        '    if workflow.get("id") != RELAY_WORKFLOW_ID:\n'
        '        raise ControllerError("Relay workflow ID is not exact")',
        '    if False:\n        raise ControllerError("Relay workflow ID is not exact")',
        "RelayRepositoryAndWorkflowTest.test_rejects_every_workflow_identity_or_state_drift",
    ),
    (
        "relay workflow commit guard removed",
        '    if run.get("head_sha") != trusted_workflow_sha:\n'
        '        raise ControllerError("Relay run head does not match the trusted workflow commit")',
        '    if False:\n        raise ControllerError("Relay run head does not match the trusted workflow commit")',
        "RelayRunIdentityTest.test_rejects_another_workflow_commit",
    ),
    (
        "relay proof ref guard removed",
        '    if run.get("head_branch") != RELAY_TRUSTED_REF.removeprefix("refs/tags/"):\n'
        '        raise ControllerError("Relay run ref is not the exact trusted proof tag")',
        '    if False:\n        raise ControllerError("Relay run ref is not the exact trusted proof tag")',
        "RelayRunIdentityTest.test_rejects_another_workflow_ref",
    ),
    (
        "manual event guard removed",
        '    if run.get("event") != "workflow_dispatch":\n'
        '        raise ControllerError("Relay run event is not workflow_dispatch")',
        '    if False:\n        raise ControllerError("Relay run event is not workflow_dispatch")',
        "RelayRunIdentityTest.test_rejects_a_nonmanual_event",
    ),
    (
        "trusted actor guard removed",
        '    if (run.get("actor") or {}).get("login") != EXPECTED_ACTOR:\n'
        '        raise ControllerError("Relay run actor is not the trusted operator")',
        '    if False:\n        raise ControllerError("Relay run actor is not the trusted operator")',
        "RelayRunIdentityTest.test_rejects_another_actor",
    ),
    (
        "exact input guard removed",
        '    if run.get("display_title") != relay_display_title(source_sha, graphql_sha):\n'
        '        raise ControllerError("Relay run does not contain the exact source and sibling inputs")',
        '    if False:\n        raise ControllerError("Relay run does not contain the exact source and sibling inputs")',
        "RelayRunIdentityTest.test_rejects_any_input_drift",
    ),
    (
        "pre-JIT run readback replaced with stale input",
        "    current_run = github.run(run_id)",
        "    current_run = run",
        "RelayHostileControlTest.test_relay_identity_drift_on_the_immediate_readback_stops_before_jit",
    ),
    (
        "repository JIT changed to organization JIT",
        '            f"repos/{RELAY_REPOSITORY}/actions/runners/generate-jitconfig",',
        '            f"orgs/{ORGANIZATION}/actions/runners/generate-jitconfig",',
        "RelayApiScopeTest.test_uses_repository_scoped_jit_without_a_runner_group",
    ),
    (
        "repository runner membership guard removed",
        "    if len(matching) != 1:",
        "    if False:",
        "RelayApiScopeTest.test_rejects_an_assigned_runner_absent_from_the_relay_repository_set",
    ),
    (
        "observed group evidence fabricated",
        '        "runner_group_id": job["runner_group_id"],\n'
        '        "runner_group_name": job["runner_group_name"],',
        '        "runner_group_id": 0,\n'
        '        "runner_group_name": "",',
        "RelayApiScopeTest.test_preserves_the_real_group_fields_as_observation_not_scope_evidence",
    ),
    (
        "credential repository scope guard removed",
        '    if observed != [{"id": expected_id, "full_name": expected_repository}]:',
        "    if False:",
        "CredentialEvidenceTest.test_live_repository_readback_must_contain_only_the_named_repository",
    ),
    (
        "credential reuse guard removed",
        '    if relay_handle["token"] == public_handle["token"]:',
        "    if False:",
        "CredentialEvidenceTest.test_prepare_rejects_token_value_reuse_across_distinct_files",
    ),
    (
        "outer credential cleanup boundary removed",
        "    with RelayCredentialCleanup(log_root) as cleanup:\n"
        "        state = prepare_relay_credentials(request, log_root, cleanup, now=now)\n"
        "        return operation(state)",
        "    cleanup = RelayCredentialCleanup(log_root)\n"
        "    state = prepare_relay_credentials(request, log_root, cleanup, now=now)\n"
        "    return operation(state)",
        "CredentialEvidenceTest.test_outer_boundary_revokes_after_invalid_second_expiry",
    ),
    (
        "public client receives relay administration credential",
        '    public_github = PublicGitHub(public_credential["token"])',
        '    public_github = PublicGitHub(relay_credential["token"])',
        "CredentialEvidenceTest.test_prepare_builds_distinct_clients_and_preserves_safe_readbacks",
    ),
    (
        "public hostile assignment check removed",
        '    if any(\n        job.get(field) not in {None, 0, ""}\n'
        '        for field in ("runner_id", "runner_name", "runner_group_id", "runner_group_name")\n'
        '    ):\n        raise ControllerError("The hostile proof job acquired a runner or group assignment")',
        '    if False:\n        raise ControllerError("The hostile proof job acquired a runner or group assignment")',
        "RelayHostileControlTest.test_public_assignment_stops_before_repository_jit",
    ),
    (
        "status cleanup guard removed",
        '    if record.get("guest_destroyed") is not True or record.get("registration_removed") is not True:',
        '    if False:',
        "RelayStatusEvidenceTest.test_rejects_status_publication_before_cleanup_is_proven",
    ),
    (
        "status redirected away from the exact source repository",
        '            f"repos/{REPOSITORY}/statuses/{source_sha}",',
        '            f"repos/{RELAY_REPOSITORY}/statuses/{source_sha}",',
        "RelayApiScopeTest.test_creates_a_status_only_on_the_exact_public_source_commit",
    ),
    (
        "status response readback guard removed",
        "    if (\n        status.get(\"state\") != \"success\"",
        "    if False and (\n        status.get(\"state\") != \"success\"",
        "RelayStatusEvidenceTest.test_rejects_a_status_readback_that_does_not_match_the_exact_result",
    ),
]


def run_test(test_name: str, controller_path: pathlib.Path) -> subprocess.CompletedProcess[str]:
    environment = dict(os.environ)
    environment["PHPNOMAD_CONTROLLER_PATH"] = str(controller_path)
    return subprocess.run(
        [sys.executable, str(TEST_FILE), test_name],
        cwd=ROOT,
        env=environment,
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )


def main() -> int:
    source = CONTROLLER.read_text(encoding="utf-8")
    control = run_test(
        "RelayRunIdentityTest.test_accepts_exact_workflow_revision_ref_actors_inputs_and_attempt",
        CONTROLLER,
    )
    if control.returncode != 0:
        print(control.stdout + control.stderr, file=sys.stderr)
        return 1
    print(json.dumps({"control": "unmutated relay contract passes"}, sort_keys=True))

    try:
        MUTATED.write_text("def malformed(:\n", encoding="utf-8")
        malformed = run_test(
            "RelayRunIdentityTest.test_accepts_exact_workflow_revision_ref_actors_inputs_and_attempt",
            MUTATED,
        )
        if malformed.returncode == 0:
            print("Malformed-controller control unexpectedly passed", file=sys.stderr)
            return 1
        print(json.dumps({"control": "malformed controller is rejected"}, sort_keys=True))

        for name, old, new, test_name in MUTATIONS:
            if source.count(old) != 1:
                print(f"Mutation anchor is not unique: {name}", file=sys.stderr)
                return 1
            MUTATED.write_text(source.replace(old, new, 1), encoding="utf-8")
            result = run_test(test_name, MUTATED)
            if result.returncode == 0:
                print(f"Mutation survived: {name}", file=sys.stderr)
                return 1
            print(json.dumps({"mutation": name, "rejected_by": test_name}, sort_keys=True))
    finally:
        MUTATED.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
