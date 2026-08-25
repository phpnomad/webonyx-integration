import importlib.util
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock


CONTROLLER_PATH = pathlib.Path(__file__).parents[1] / "controller.py"
SPEC = importlib.util.spec_from_file_location("controller", CONTROLLER_PATH)
assert SPEC and SPEC.loader
controller = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(controller)
SHA = "a" * 40


def exact_run():
    return {
        "path": controller.WORKFLOW_PATH,
        "workflow_id": controller.WORKFLOW_ID,
        "head_sha": SHA,
        "head_branch": controller.TRUSTED_PROOF_REF.removeprefix("refs/tags/"),
        "event": "workflow_dispatch",
        "actor": {"login": controller.EXPECTED_ACTOR},
        "triggering_actor": {"login": controller.EXPECTED_ACTOR},
    }


def exact_group():
    return {
        "visibility": "selected",
        "allows_public_repositories": True,
        "restricted_to_workflows": True,
        "selected_workflows": [f"{controller.REPOSITORY}/{controller.WORKFLOW_PATH}@{SHA}"],
    }


class RunCommandTest(unittest.TestCase):
    def test_closes_standard_input_when_no_text_is_intended(self):
        arguments = [
            "lxc",
            "init",
            "phpnomad-jit-base",
            "phpnomad-jit-1-1",
            "--vm",
            "--profile",
            "phpnomad-jit",
        ]
        completed = subprocess.CompletedProcess(arguments, 0, "", "")
        with mock.patch.object(controller.subprocess, "run", return_value=completed) as run:
            result = controller.run_command(arguments, timeout=300)

        self.assertIs(result, completed)
        run.assert_called_once_with(
            arguments,
            stdin=subprocess.DEVNULL,
            text=True,
            capture_output=True,
            check=True,
            timeout=300,
        )

    def test_supplies_only_explicit_text_when_input_is_intended(self):
        arguments = [
            "lxc",
            "exec",
            "phpnomad-jit-1-1",
            "--",
            "sh",
            "-c",
            "umask 077; tee /run/phpnomad-jitconfig >/dev/null",
        ]
        completed = subprocess.CompletedProcess(arguments, 0, "", "")
        with mock.patch.object(controller.subprocess, "run", return_value=completed) as run:
            result = controller.run_command(arguments, input_text="one-use-jit-config", timeout=30)

        self.assertIs(result, completed)
        run.assert_called_once_with(
            arguments,
            input="one-use-jit-config",
            text=True,
            capture_output=True,
            check=True,
            timeout=30,
        )


class ValidateRunTest(unittest.TestCase):
    def test_accepts_exact_manual_run(self):
        controller.validate_run(exact_run(), SHA)

    def test_rejects_push_even_at_the_exact_path_and_commit(self):
        run = exact_run()
        run["event"] = "push"
        with self.assertRaisesRegex(controller.ControllerError, "not trusted"):
            controller.validate_run(run, SHA)

    def test_rejects_another_workflow(self):
        run = exact_run()
        run["path"] = ".github/workflows/phpstan.yml"
        with self.assertRaises(controller.ControllerError):
            controller.validate_run(run, SHA)

    def test_rejects_another_commit(self):
        run = exact_run()
        run["head_sha"] = "b" * 40
        with self.assertRaises(controller.ControllerError):
            controller.validate_run(run, SHA)

    def test_rejects_another_workflow_id(self):
        run = exact_run()
        run["workflow_id"] = controller.WORKFLOW_ID + 1
        with self.assertRaisesRegex(controller.ControllerError, "workflow ID"):
            controller.validate_run(run, SHA)

    def test_rejects_another_proof_ref(self):
        run = exact_run()
        run["head_branch"] = "bounty/2339-public-runner-isolation"
        with self.assertRaisesRegex(controller.ControllerError, "expected tag"):
            controller.validate_run(run, SHA)

    def test_rejects_another_actor(self):
        run = exact_run()
        run["actor"] = {"login": "public-contributor"}
        with self.assertRaisesRegex(controller.ControllerError, "expected operator"):
            controller.validate_run(run, SHA)

    def test_rejects_another_triggering_actor(self):
        run = exact_run()
        run["triggering_actor"] = {"login": "public-contributor"}
        with self.assertRaisesRegex(controller.ControllerError, "triggering actor"):
            controller.validate_run(run, SHA)


class GuardedJitConfigurationTest(unittest.TestCase):
    def github(self):
        github = mock.Mock(spec=controller.GitHub)
        github.runner_group.return_value = exact_group()
        github.selected_repositories.return_value = [{"id": controller.REPOSITORY_ID}]
        github.jit_config.return_value = "one-use-config"
        return github

    def assert_rejected_before_jit(self, field, value):
        run = exact_run()
        run[field] = value
        github = self.github()

        with self.assertRaises(controller.ControllerError):
            controller.guarded_jit_config(github, run, SHA, "phpnomad-jit-1-1", ["self-hosted"])

        github.jit_config.assert_not_called()

    def test_exact_identity_can_request_one_jit_configuration(self):
        github = self.github()

        result = controller.guarded_jit_config(
            github, exact_run(), SHA, "phpnomad-jit-1-1", ["self-hosted"]
        )

        self.assertEqual(result, "one-use-config")
        github.jit_config.assert_called_once_with("phpnomad-jit-1-1", ["self-hosted"])

    def test_wrong_workflow_id_stops_before_jit_configuration(self):
        self.assert_rejected_before_jit("workflow_id", controller.WORKFLOW_ID + 1)

    def test_wrong_head_stops_before_jit_configuration(self):
        self.assert_rejected_before_jit("head_sha", "b" * 40)

    def test_wrong_ref_stops_before_jit_configuration(self):
        self.assert_rejected_before_jit("head_branch", "bounty/2339-public-runner-isolation")

    def test_wrong_event_stops_before_jit_configuration(self):
        self.assert_rejected_before_jit("event", "push")

    def test_wrong_actor_stops_before_jit_configuration(self):
        self.assert_rejected_before_jit("actor", {"login": "public-contributor"})

    def test_wrong_triggering_actor_stops_before_jit_configuration(self):
        self.assert_rejected_before_jit("triggering_actor", {"login": "public-contributor"})


class AssignmentObservationTest(unittest.TestCase):
    def test_observes_an_unassigned_job_for_ten_minutes(self):
        github = mock.Mock(spec=controller.GitHub)
        github.job.return_value = {"id": 9, "status": "queued", "runner_id": 0}

        with mock.patch.object(controller.time, "monotonic", side_effect=[10, 609, 610]), mock.patch.object(
            controller.time, "sleep"
        ):
            with self.assertRaisesRegex(controller.ControllerError, "within 600 seconds"):
                controller.wait_for_job_assignment(github, 9, 4, "phpnomad-jit-2-1")

        github.job.assert_called_once_with(9)


class ValidateRunnerGroupTest(unittest.TestCase):
    def test_accepts_only_the_exact_policy(self):
        controller.validate_runner_group(exact_group(), [{"id": controller.REPOSITORY_ID}], SHA)

    def test_rejects_a_different_workflow_commit(self):
        group = exact_group()
        group["selected_workflows"] = [f"{controller.REPOSITORY}/{controller.WORKFLOW_PATH}@{'b' * 40}"]
        with self.assertRaisesRegex(controller.ControllerError, "exact trusted workflow"):
            controller.validate_runner_group(group, [{"id": controller.REPOSITORY_ID}], SHA)

    def test_rejects_an_extra_repository(self):
        with self.assertRaisesRegex(controller.ControllerError, "exact trusted repository"):
            controller.validate_runner_group(exact_group(), [{"id": controller.REPOSITORY_ID}, {"id": 2}], SHA)


class ValidateJobsTest(unittest.TestCase):
    def jobs(self):
        return [
            {"id": index, "name": name, "run_attempt": 1}
            for index, name in enumerate(controller.EXPECTED_JOBS, start=1)
        ]

    def test_accepts_only_the_complete_job_set(self):
        controller.validate_jobs(self.jobs(), 1)

    def test_rejects_a_missing_job(self):
        with self.assertRaises(controller.ControllerError):
            controller.validate_jobs(self.jobs()[1:], 1)

    def test_rejects_duplicate_job_ids(self):
        jobs = self.jobs()
        jobs[1]["id"] = jobs[0]["id"]
        with self.assertRaisesRegex(controller.ControllerError, "distinct numeric IDs"):
            controller.validate_jobs(jobs, 1)

    def test_rejects_a_duplicate_named_job(self):
        jobs = self.jobs()
        jobs[-1]["name"] = jobs[0]["name"]
        with self.assertRaisesRegex(controller.ControllerError, "Unexpected job set"):
            controller.validate_jobs(jobs, 1)

    def test_rejects_a_stale_rerun_job(self):
        jobs = self.jobs()
        jobs[-1]["run_attempt"] = 2
        with self.assertRaisesRegex(controller.ControllerError, "stale or unexpected"):
            controller.validate_jobs(jobs, 1)


class AssignmentTest(unittest.TestCase):
    def test_accepts_exact_runner_and_group(self):
        controller.validate_job_assignment(
            {"id": 9, "runner_id": 4, "runner_name": "phpnomad-jit-2-1", "runner_group_id": 1},
            4,
            "phpnomad-jit-2-1",
        )

    def test_rejects_another_runner(self):
        with self.assertRaisesRegex(controller.ControllerError, "runner ID"):
            controller.validate_job_assignment(
                {"id": 9, "runner_id": 5, "runner_name": "phpnomad-jit-2-1", "runner_group_id": 1},
                4,
                "phpnomad-jit-2-1",
            )

    def test_rejects_another_group(self):
        with self.assertRaisesRegex(controller.ControllerError, "runner group"):
            controller.validate_job_assignment(
                {"id": 9, "runner_id": 4, "runner_name": "phpnomad-jit-2-1", "runner_group_id": 7},
                4,
                "phpnomad-jit-2-1",
            )

    def test_rejects_registered_label_drift(self):
        with self.assertRaisesRegex(controller.ControllerError, "labels differ"):
            controller.validate_runner_labels(
                {"name": "phpnomad-jit-2-1", "labels": [{"name": "self-hosted"}]},
                ["self-hosted", "phpnomad-run-2", "phpnomad-job-phpunit-8-2-current"],
            )

    def test_accepts_the_exact_registered_labels(self):
        labels = ["self-hosted", "Linux", "X64", "uat", "phpnomad-run-2"]
        controller.validate_runner_labels(
            {"name": "phpnomad-jit-2-1", "labels": [{"name": label} for label in labels]}, labels
        )


class TokenAndLockTest(unittest.TestCase):
    def test_rejects_group_readable_token(self):
        with tempfile.TemporaryDirectory() as directory:
            token = pathlib.Path(directory) / "token"
            token.write_text("secret\n", encoding="utf-8")
            token.chmod(0o640)
            with self.assertRaisesRegex(controller.ControllerError, "group or other"):
                controller.read_token(token)

    def test_accepts_operator_only_token(self):
        with tempfile.TemporaryDirectory() as directory:
            token = pathlib.Path(directory) / "token"
            token.write_text("secret\n", encoding="utf-8")
            token.chmod(0o600)
            self.assertEqual(controller.read_token(token), "secret")

    def test_fixed_lock_rejects_a_second_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = pathlib.Path(directory) / "controller.lock"
            lock_path.touch(mode=0o644)
            with mock.patch.object(controller, "LOCK_PATH", lock_path):
                first = controller.acquire_lock()
                try:
                    with self.assertRaisesRegex(controller.ControllerError, "Another controller"):
                        controller.acquire_lock()
                finally:
                    first.close()


class CleanupTest(unittest.TestCase):
    def test_destroy_guest_requires_absence_readback(self):
        completed = subprocess.CompletedProcess(["lxc"], 0, "", "")
        with mock.patch.object(controller, "instance_exists", side_effect=[True, False]), mock.patch.object(
            controller.subprocess, "run", return_value=completed
        ) as run:
            controller.destroy_guest("phpnomad-jit-1-1")
        run.assert_called_once()

    def test_instance_readback_error_is_not_absence(self):
        failed = subprocess.CompletedProcess(["lxc"], 1, "", "connection refused")
        with mock.patch.object(controller.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(controller.ControllerError, "Could not read back"):
                controller.instance_exists("phpnomad-jit-1-1")

    def test_instance_not_found_is_confirmed_absence(self):
        missing = subprocess.CompletedProcess(["lxc"], 1, "", "Error: Instance not found")
        with mock.patch.object(controller.subprocess, "run", return_value=missing):
            self.assertFalse(controller.instance_exists("phpnomad-jit-1-1"))

    def test_reconcile_cleans_only_matching_resources(self):
        listing = subprocess.CompletedProcess(
            ["lxc"],
            0,
            '[{"name":"phpnomad-jit-1-1"},{"name":"siren-preserved"}]',
            "",
        )

        class FakeGitHub:
            def runners(self):
                return [{"name": "phpnomad-jit-1-2"}, {"name": "worker-phpnomad"}]

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
            controller, "run_command", return_value=listing
        ), mock.patch.object(controller, "collect_diagnostics", return_value=True) as diagnostics, mock.patch.object(
            controller, "destroy_guest"
        ) as destroy, mock.patch.object(controller, "remove_registration") as remove:
            controller.reconcile(FakeGitHub(), pathlib.Path(directory))
        diagnostics.assert_called_once()
        destroy.assert_called_once_with("phpnomad-jit-1-1")
        remove.assert_called_once_with(mock.ANY, "phpnomad-jit-1-2")


if __name__ == "__main__":
    unittest.main()
