import importlib.util
import io
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock


CONTROLLER_PATH = pathlib.Path(
    os.environ.get("PHPNOMAD_CONTROLLER_PATH", pathlib.Path(__file__).parents[1] / "controller.py")
)
SPEC = importlib.util.spec_from_file_location("controller", CONTROLLER_PATH)
assert SPEC and SPEC.loader
controller = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(controller)
SHA = "a" * 40


def exact_run():
    return {
        "id": 7,
        "run_attempt": 1,
        "path": controller.WORKFLOW_PATH,
        "workflow_id": controller.WORKFLOW_ID,
        "head_sha": SHA,
        "head_branch": controller.TRUSTED_PROOF_REF.removeprefix("refs/tags/"),
        "event": "workflow_dispatch",
        "actor": {"login": controller.EXPECTED_ACTOR},
        "triggering_actor": {"login": controller.EXPECTED_ACTOR},
    }


def exact_hostile_run():
    run = exact_run()
    run.update(
        {
            "id": 12,
            "path": controller.HOSTILE_WORKFLOW_PATH,
            "workflow_id": controller.HOSTILE_WORKFLOW_ID,
        }
    )
    return run


def completed_jobs(run_id=7, run_attempt=1):
    return [
        {
            "id": index,
            "name": name,
            "run_attempt": run_attempt,
            "status": "completed",
            "conclusion": "success",
            "labels": controller.expected_job_labels(run_id, run_attempt, label),
        }
        for index, (name, label) in enumerate(controller.EXPECTED_JOBS.items(), start=1)
    ]


def exact_hostile_job(run_id=7, trusted_attempt=1, hostile_attempt=1):
    label = controller.EXPECTED_JOBS["Missing sibling fails, then clean checkout passes"]
    return {
        "id": 90,
        "run_id": 12,
        "run_attempt": hostile_attempt,
        "name": controller.HOSTILE_JOB_NAME,
        "status": "queued",
        "conclusion": None,
        "runner_id": 0,
        "runner_name": "",
        "runner_group_id": 0,
        "runner_group_name": "",
        "labels": controller.expected_job_labels(run_id, trusted_attempt, label),
    }


def exact_group():
    return {
        "visibility": "selected",
        "allows_public_repositories": True,
        "restricted_to_workflows": True,
        "selected_workflows": [f"{controller.REPOSITORY}/{controller.WORKFLOW_PATH}@{SHA}"],
    }


SOURCE_SHA = "1" * 40
GRAPHQL_SHA = "2" * 40
RELAY_SHA = "3" * 40


def exact_relay_repository():
    return {
        "id": controller.RELAY_REPOSITORY_ID,
        "full_name": controller.RELAY_REPOSITORY,
        "private": True,
        "visibility": "private",
        "owner": {"login": controller.ORGANIZATION},
        "archived": False,
        "disabled": False,
        "default_branch": "main",
    }


def exact_relay_workflow():
    return {
        "id": controller.RELAY_WORKFLOW_ID,
        "path": controller.RELAY_WORKFLOW_PATH,
        "name": controller.RELAY_WORKFLOW_NAME,
        "state": "active",
    }


def exact_relay_run():
    return {
        "id": 77,
        "run_attempt": 2,
        "path": controller.RELAY_WORKFLOW_PATH,
        "workflow_id": controller.RELAY_WORKFLOW_ID,
        "head_sha": RELAY_SHA,
        "head_branch": controller.RELAY_TRUSTED_REF.removeprefix("refs/tags/"),
        "event": "workflow_dispatch",
        "actor": {"login": controller.EXPECTED_ACTOR},
        "triggering_actor": {"login": controller.EXPECTED_ACTOR},
        "repository": {"full_name": controller.RELAY_REPOSITORY},
        "display_title": controller.relay_display_title(SOURCE_SHA, GRAPHQL_SHA),
    }


def relay_jobs(status="queued", conclusion=None):
    return [
        {
            "id": index,
            "name": name,
            "run_attempt": 2,
            "status": status,
            "conclusion": conclusion,
            "labels": controller.expected_job_labels(77, 2, label),
        }
        for index, (name, label) in enumerate(controller.EXPECTED_JOBS.items(), start=1)
    ]


def exact_public_hostile_for_relay():
    run = exact_hostile_run()
    run.update(
        {
            "id": 88,
            "head_sha": controller.PUBLIC_HOSTILE_SHA,
            "run_attempt": 1,
        }
    )
    return run


def exact_public_hostile_job_for_relay():
    label = controller.EXPECTED_JOBS["Missing sibling fails, then clean checkout passes"]
    job = exact_hostile_job(77, 2, 1)
    job.update({"id": 99, "run_id": 88})
    job["labels"] = controller.expected_job_labels(77, 2, label)
    return job


def exact_relay_runner(runner_id=44, runner_name="phpnomad-jit-77-1"):
    label = controller.EXPECTED_JOBS["Missing sibling fails, then clean checkout passes"]
    return {
        "id": runner_id,
        "name": runner_name,
        "status": "online",
        "busy": True,
        "labels": [
            {"name": value}
            for value in controller.expected_job_labels(77, 2, label)
        ],
    }


def real_repository_scoped_job_fixture():
    return {
        "id": 97801627845,
        "status": "completed",
        "conclusion": "success",
        "runner_id": 21,
        "runner_name": "worker-phpnomad",
        "runner_group_id": 1,
        "runner_group_name": "Default",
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


class ValidateHostileRunTest(unittest.TestCase):
    def test_accepts_the_exact_unselected_control_at_the_proof_identity(self):
        controller.validate_hostile_run(exact_hostile_run(), SHA)

    def test_rejects_another_hostile_workflow_path(self):
        run = exact_hostile_run()
        run["path"] = controller.WORKFLOW_PATH
        with self.assertRaisesRegex(controller.ControllerError, "Run path"):
            controller.validate_hostile_run(run, SHA)

    def test_rejects_another_hostile_workflow_id(self):
        run = exact_hostile_run()
        run["workflow_id"] = controller.WORKFLOW_ID
        with self.assertRaisesRegex(controller.ControllerError, "workflow ID"):
            controller.validate_hostile_run(run, SHA)

    def test_rejects_a_hostile_run_at_another_head(self):
        run = exact_hostile_run()
        run["head_sha"] = "b" * 40
        with self.assertRaisesRegex(controller.ControllerError, "trusted workflow commit"):
            controller.validate_hostile_run(run, SHA)

    def test_rejects_a_hostile_run_from_another_ref(self):
        run = exact_hostile_run()
        run["head_branch"] = "public-contributor"
        with self.assertRaisesRegex(controller.ControllerError, "expected tag"):
            controller.validate_hostile_run(run, SHA)

    def test_rejects_a_nonmanual_hostile_run(self):
        run = exact_hostile_run()
        run["event"] = "push"
        with self.assertRaisesRegex(controller.ControllerError, "not trusted"):
            controller.validate_hostile_run(run, SHA)

    def test_rejects_a_hostile_run_from_another_actor(self):
        run = exact_hostile_run()
        run["actor"] = {"login": "public-contributor"}
        with self.assertRaisesRegex(controller.ControllerError, "expected operator"):
            controller.validate_hostile_run(run, SHA)

    def test_rejects_a_hostile_run_triggered_by_another_actor(self):
        run = exact_hostile_run()
        run["triggering_actor"] = {"login": "public-contributor"}
        with self.assertRaisesRegex(controller.ControllerError, "triggering actor"):
            controller.validate_hostile_run(run, SHA)

    def test_rejects_a_hostile_run_without_an_attempt(self):
        run = exact_hostile_run()
        del run["run_attempt"]
        with self.assertRaisesRegex(controller.ControllerError, "numeric run attempt"):
            controller.validate_hostile_run(run, SHA)

    def test_rejects_a_nonpositive_hostile_run_attempt(self):
        run = exact_hostile_run()
        run["run_attempt"] = 0
        with self.assertRaisesRegex(controller.ControllerError, "numeric run attempt"):
            controller.validate_hostile_run(run, SHA)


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

    def test_wrong_workflow_path_stops_before_jit_configuration(self):
        self.assert_rejected_before_jit("path", controller.HOSTILE_WORKFLOW_PATH)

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


class DenialObservationTest(unittest.TestCase):
    LABELS = controller.expected_job_labels(7, 1, "phpnomad-job-missing-sibling-contract")
    RUNNER_NAME = "phpnomad-jit-7-11"

    def runner(self, **changes):
        runner = {
            "id": 44,
            "name": self.RUNNER_NAME,
            "status": "online",
            "busy": False,
            "labels": [{"name": label} for label in self.LABELS],
        }
        runner.update(changes)
        return runner

    def github(self, job=None, runner=None, trusted_run=None, trusted_jobs=None, hostile_run=None):
        github = mock.Mock(spec=controller.GitHub)
        github.job.return_value = exact_hostile_job() if job is None else job
        github.run.side_effect = lambda run_id: (
            exact_run() if trusted_run is None else trusted_run
        ) if run_id == 7 else (exact_hostile_run() if hostile_run is None else hostile_run)
        github.jobs.return_value = completed_jobs() if trusted_jobs is None else trusted_jobs
        github.runners.return_value = [self.runner() if runner is None else runner]
        return github

    def process(self, exit_code=None):
        process = mock.Mock()
        process.poll.return_value = exit_code
        return process

    def test_keeps_the_exact_runner_idle_and_hostile_job_unassigned_for_the_full_window(self):
        github = self.github()
        process = self.process()

        with mock.patch.object(controller.time, "monotonic", side_effect=[10, 609, 610]), mock.patch.object(
            controller.time, "sleep"
        ):
            result = controller.observe_denied_assignment(
                github, 7, 1, SHA, "phpnomad-job-missing-sibling-contract", 12, 1,
                90, 44, self.RUNNER_NAME, self.LABELS, process
            )

        self.assertEqual(result["id"], 90)
        self.assertEqual(github.job.call_count, 2)
        self.assertEqual(github.run.call_count, 4)
        self.assertEqual(github.jobs.call_count, 2)
        self.assertEqual(github.runners.call_count, 2)
        self.assertEqual(process.poll.call_count, 2)

    def test_rejects_every_hostile_runner_or_group_assignment(self):
        for field, value in {
            "runner_id": 44,
            "runner_name": self.RUNNER_NAME,
            "runner_group_id": 1,
            "runner_group_name": "Default",
        }.items():
            with self.subTest(field=field):
                job = exact_hostile_job()
                job[field] = value
                with self.assertRaisesRegex(controller.ControllerError, "acquired a runner"):
                    controller.validate_hostile_unassigned(job, 90)

    def test_rejects_a_hostile_job_that_leaves_the_queue(self):
        job = exact_hostile_job()
        job["status"] = "completed"
        with self.assertRaisesRegex(controller.ControllerError, "left its queued state"):
            controller.validate_hostile_unassigned(job, 90)

    def test_rejects_a_hostile_job_with_a_conclusion_during_observation(self):
        job = exact_hostile_job()
        job["conclusion"] = "failure"
        with self.assertRaisesRegex(controller.ControllerError, "left its queued state"):
            controller.validate_hostile_unassigned(job, 90)

    def test_rejects_another_hostile_job(self):
        job = exact_hostile_job()
        job["id"] = 91
        with self.assertRaisesRegex(controller.ControllerError, "left its queued state"):
            controller.validate_hostile_unassigned(job, 90)

    def test_rejects_a_runner_that_is_not_online(self):
        with self.assertRaisesRegex(controller.ControllerError, "not online and idle"):
            controller.validate_online_idle_runner(
                self.runner(status="offline"), 44, self.RUNNER_NAME, self.LABELS
            )

    def test_rejects_a_runner_that_becomes_busy(self):
        with self.assertRaisesRegex(controller.ControllerError, "not online and idle"):
            controller.validate_online_idle_runner(self.runner(busy=True), 44, self.RUNNER_NAME, self.LABELS)

    def test_rejects_a_changed_runner_registration(self):
        with self.assertRaisesRegex(controller.ControllerError, "registration changed"):
            controller.validate_online_idle_runner(self.runner(id=45), 44, self.RUNNER_NAME, self.LABELS)

    def test_rejects_a_missing_runner_registration(self):
        with self.assertRaisesRegex(controller.ControllerError, "registration changed"):
            controller.validate_online_idle_runner(None, 44, self.RUNNER_NAME, self.LABELS)

    def test_rejects_another_runner_name(self):
        with self.assertRaisesRegex(controller.ControllerError, "registration changed"):
            controller.validate_online_idle_runner(
                self.runner(name="phpnomad-jit-7-12"), 44, self.RUNNER_NAME, self.LABELS
            )

    def test_rejects_denial_runner_label_drift(self):
        with self.assertRaisesRegex(controller.ControllerError, "labels differ"):
            controller.validate_online_idle_runner(
                self.runner(labels=[{"name": "self-hosted"}]), 44, self.RUNNER_NAME, self.LABELS
            )

    def test_rejects_listener_exit_before_the_window_ends(self):
        github = self.github()
        process = self.process(exit_code=0)
        with mock.patch.object(controller.time, "monotonic", side_effect=[10, 609, 610]):
            with self.assertRaisesRegex(controller.ControllerError, "listener exited"):
                controller.observe_denied_assignment(
                    github, 7, 1, SHA, "phpnomad-job-missing-sibling-contract", 12, 1,
                    90, 44, self.RUNNER_NAME, self.LABELS, process
                )

    def test_rejects_assignment_during_the_window(self):
        job = exact_hostile_job()
        job["runner_id"] = 44
        github = self.github(job=job)
        with mock.patch.object(controller.time, "monotonic", side_effect=[10, 609]):
            with self.assertRaisesRegex(controller.ControllerError, "acquired a runner"):
                controller.observe_denied_assignment(
                    github, 7, 1, SHA, "phpnomad-job-missing-sibling-contract", 12, 1,
                    90, 44, self.RUNNER_NAME, self.LABELS, self.process()
                )

    def test_rejects_trusted_run_attempt_drift_during_observation(self):
        trusted_run = exact_run()
        trusted_run["run_attempt"] = 2
        github = self.github(trusted_run=trusted_run)
        with mock.patch.object(controller.time, "monotonic", side_effect=[10, 609]):
            with self.assertRaisesRegex(controller.ControllerError, "attempt changed"):
                controller.observe_denied_assignment(
                    github, 7, 1, SHA, "phpnomad-job-missing-sibling-contract", 12, 1,
                    90, 44, self.RUNNER_NAME, self.LABELS, self.process()
                )

    def test_rejects_a_trusted_rerun_job_during_observation(self):
        jobs = completed_jobs()
        rerun = dict(jobs[0])
        rerun.update({"id": 99, "run_attempt": 2, "status": "queued", "conclusion": None})
        jobs.append(rerun)
        github = self.github(trusted_jobs=jobs)
        with mock.patch.object(controller.time, "monotonic", side_effect=[10, 609]):
            with self.assertRaisesRegex(controller.ControllerError, "Unexpected job set"):
                controller.observe_denied_assignment(
                    github, 7, 1, SHA, "phpnomad-job-missing-sibling-contract", 12, 1,
                    90, 44, self.RUNNER_NAME, self.LABELS, self.process()
                )

    def test_rejects_hostile_attempt_drift_during_observation(self):
        hostile_run = exact_hostile_run()
        hostile_run["run_attempt"] = 2
        github = self.github(hostile_run=hostile_run)
        with mock.patch.object(controller.time, "monotonic", side_effect=[10, 609]):
            with self.assertRaisesRegex(controller.ControllerError, "attempt changed"):
                controller.observe_denied_assignment(
                    github, 7, 1, SHA, "phpnomad-job-missing-sibling-contract", 12, 1,
                    90, 44, self.RUNNER_NAME, self.LABELS, self.process()
                )

    def test_hostile_attempt_guard_rejects_drift_directly(self):
        hostile_run = exact_hostile_run()
        hostile_run["run_attempt"] = 2
        with self.assertRaisesRegex(controller.ControllerError, "attempt changed"):
            controller.validate_hostile_denial_state(
                hostile_run,
                exact_hostile_job(),
                12,
                1,
                90,
                SHA,
                self.LABELS,
            )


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
            {
                "id": index,
                "name": name,
                "run_attempt": 1,
                "labels": controller.expected_job_labels(7, 1, controller.EXPECTED_JOBS[name]),
            }
            for index, name in enumerate(controller.EXPECTED_JOBS, start=1)
        ]

    def test_accepts_only_the_complete_job_set(self):
        controller.validate_jobs(self.jobs(), 7, 1)

    def test_rejects_a_missing_job(self):
        with self.assertRaises(controller.ControllerError):
            controller.validate_jobs(self.jobs()[1:], 7, 1)

    def test_rejects_duplicate_job_ids(self):
        jobs = self.jobs()
        jobs[1]["id"] = jobs[0]["id"]
        with self.assertRaisesRegex(controller.ControllerError, "distinct numeric IDs"):
            controller.validate_jobs(jobs, 7, 1)

    def test_rejects_a_duplicate_named_job(self):
        jobs = self.jobs()
        jobs[-1]["name"] = jobs[0]["name"]
        with self.assertRaisesRegex(controller.ControllerError, "Unexpected job set"):
            controller.validate_jobs(jobs, 7, 1)

    def test_rejects_a_stale_rerun_job(self):
        jobs = self.jobs()
        jobs[-1]["run_attempt"] = 2
        with self.assertRaisesRegex(controller.ControllerError, "stale or unexpected"):
            controller.validate_jobs(jobs, 7, 1)

    def test_rejects_an_omitted_attempt_label(self):
        jobs = self.jobs()
        jobs[0]["labels"].remove("phpnomad-attempt-1")
        with self.assertRaisesRegex(controller.ControllerError, "attempt-scoped labels"):
            controller.validate_jobs(jobs, 7, 1)

    def test_rejects_a_mismatched_attempt_label(self):
        jobs = self.jobs()
        jobs[0]["labels"].remove("phpnomad-attempt-1")
        jobs[0]["labels"].append("phpnomad-attempt-2")
        with self.assertRaisesRegex(controller.ControllerError, "attempt-scoped labels"):
            controller.validate_jobs(jobs, 7, 1)

    def test_rejects_duplicate_completed_trusted_label_sets(self):
        jobs = self.jobs()
        jobs[1]["labels"] = list(jobs[0]["labels"])
        with self.assertRaisesRegex(controller.ControllerError, "attempt-scoped labels"):
            controller.validate_jobs(jobs, 7, 1)


class DenialRequestTest(unittest.TestCase):
    def args(self, run_id=None, job_id=None, label=None):
        return type(
            "Args",
            (),
            {
                "denial_hostile_run_id": run_id,
                "denial_hostile_job_id": job_id,
                "denial_job_label": label,
            },
        )()

    def test_regular_mode_has_no_denial_request(self):
        self.assertIsNone(controller.denial_request(self.args()))

    def test_accepts_only_the_complete_denial_request(self):
        request = controller.denial_request(self.args(12, 90, "phpnomad-job-missing-sibling-contract"))
        self.assertEqual(
            request,
            {"run_id": 12, "job_id": 90, "job_label": "phpnomad-job-missing-sibling-contract"},
        )

    def test_rejects_a_partial_denial_request(self):
        with self.assertRaisesRegex(controller.ControllerError, "requires the hostile run ID"):
            controller.denial_request(self.args(12, 90))


class RelayRequestTest(unittest.TestCase):
    def args(self, relay=False, **changes):
        values = {
            "relay": relay,
            "source_sha": None,
            "graphql_sha": None,
            "public_hostile_run_id": None,
            "public_hostile_job_id": None,
            "public_hostile_job_label": None,
        }
        values.update(changes)
        return type("Args", (), values)()

    def exact_args(self):
        return self.args(
            True,
            source_sha=SOURCE_SHA,
            graphql_sha=GRAPHQL_SHA,
            public_hostile_run_id=88,
            public_hostile_job_id=99,
            public_hostile_job_label=controller.EXPECTED_JOBS[
                "Missing sibling fails, then clean checkout passes"
            ],
        )

    def test_regular_mode_has_no_relay_request(self):
        self.assertIsNone(controller.relay_request(self.args()))

    def test_accepts_only_the_complete_relay_request(self):
        request = controller.relay_request(self.exact_args())
        self.assertEqual(request["source_sha"], SOURCE_SHA)
        self.assertEqual(request["graphql_sha"], GRAPHQL_SHA)
        self.assertEqual(request["hostile"]["run_id"], 88)

    def test_rejects_relay_options_without_the_explicit_mode(self):
        with self.assertRaisesRegex(controller.ControllerError, "require --relay"):
            controller.relay_request(self.args(source_sha=SOURCE_SHA))

    def test_rejects_every_incomplete_relay_request(self):
        for field in (
            "source_sha",
            "graphql_sha",
            "public_hostile_run_id",
            "public_hostile_job_id",
            "public_hostile_job_label",
        ):
            with self.subTest(field=field):
                args = self.exact_args()
                setattr(args, field, None)
                with self.assertRaisesRegex(controller.ControllerError, "complete public hostile control"):
                    controller.relay_request(args)


class ValidateDenialControlTest(unittest.TestCase):
    LABEL = controller.EXPECTED_JOBS["Missing sibling fails, then clean checkout passes"]

    def validate(self, jobs=None, hostile_run=None, hostile_job=None, label=None, trusted_run=None):
        return controller.validate_denial_control(
            exact_run() if trusted_run is None else trusted_run,
            completed_jobs() if jobs is None else jobs,
            exact_hostile_run() if hostile_run is None else hostile_run,
            exact_hostile_job() if hostile_job is None else hostile_job,
            7,
            1,
            12,
            90,
            SHA,
            self.LABEL if label is None else label,
        )

    def target(self, jobs):
        return next(job for job in jobs if controller.EXPECTED_JOBS[job["name"]] == self.LABEL)

    def test_accepts_a_completed_trusted_job_and_exact_queued_hostile_job(self):
        trusted_job, labels = self.validate()
        self.assertEqual(trusted_job["conclusion"], "success")
        self.assertEqual(labels, controller.expected_job_labels(7, 1, self.LABEL))

    def test_rejects_an_unknown_target_label(self):
        with self.assertRaisesRegex(controller.ControllerError, "not an exact trusted job label"):
            self.validate(label="phpnomad-job-unknown")

    def test_rejects_an_ambiguous_target_label(self):
        jobs = completed_jobs()
        with mock.patch.dict(controller.EXPECTED_JOBS, {"Duplicate trusted proof": self.LABEL}):
            with self.assertRaisesRegex(controller.ControllerError, "not an exact trusted job label"):
                self.validate(jobs=jobs)

    def test_rejects_a_matching_trusted_job_that_has_not_completed(self):
        jobs = completed_jobs()
        self.target(jobs)["status"] = "in_progress"
        with self.assertRaisesRegex(controller.ControllerError, "not completed successfully"):
            self.validate(jobs=jobs)

    def test_rejects_trusted_run_attempt_drift_at_entry(self):
        run = exact_run()
        run["run_attempt"] = 2
        with self.assertRaisesRegex(controller.ControllerError, "attempt changed"):
            self.validate(trusted_run=run)

    def test_rejects_a_matching_trusted_job_that_failed(self):
        jobs = completed_jobs()
        self.target(jobs)["conclusion"] = "failure"
        with self.assertRaisesRegex(controller.ControllerError, "not completed successfully"):
            self.validate(jobs=jobs)

    def test_rejects_completed_trusted_label_drift(self):
        jobs = completed_jobs()
        self.target(jobs)["labels"] = ["self-hosted"]
        with self.assertRaisesRegex(controller.ControllerError, "exact attempt-scoped labels"):
            self.validate(jobs=jobs)

    def test_rejects_another_queued_trusted_job_with_the_same_labels(self):
        jobs = completed_jobs()
        jobs[0]["status"] = "queued"
        jobs[0]["labels"] = controller.expected_job_labels(7, 1, self.LABEL)
        with self.assertRaisesRegex(controller.ControllerError, "exact attempt-scoped labels"):
            self.validate(jobs=jobs)

    def test_rejects_a_hostile_job_from_another_run(self):
        job = exact_hostile_job()
        job["run_id"] = 13
        with self.assertRaisesRegex(controller.ControllerError, "does not belong"):
            self.validate(hostile_job=job)

    def test_rejects_a_hostile_job_without_an_attempt(self):
        job = exact_hostile_job()
        del job["run_attempt"]
        with self.assertRaisesRegex(controller.ControllerError, "exact hostile run attempt"):
            self.validate(hostile_job=job)

    def test_rejects_a_hostile_job_from_another_attempt(self):
        job = exact_hostile_job()
        job["run_attempt"] = 2
        with self.assertRaisesRegex(controller.ControllerError, "exact hostile run attempt"):
            self.validate(hostile_job=job)

    def test_rejects_hostile_run_identity_drift_at_entry(self):
        run = exact_hostile_run()
        run["workflow_id"] = controller.WORKFLOW_ID
        with self.assertRaisesRegex(controller.ControllerError, "workflow ID"):
            self.validate(hostile_run=run)

    def test_rejects_another_hostile_job_name(self):
        job = exact_hostile_job()
        job["name"] = "Another job"
        with self.assertRaisesRegex(controller.ControllerError, "exact proof control"):
            self.validate(hostile_job=job)

    def test_rejects_a_hostile_job_that_is_not_queued(self):
        job = exact_hostile_job()
        job["status"] = "in_progress"
        with self.assertRaisesRegex(controller.ControllerError, "left its queued state"):
            self.validate(hostile_job=job)

    def test_rejects_a_hostile_job_with_a_conclusion(self):
        job = exact_hostile_job()
        job["conclusion"] = "failure"
        with self.assertRaisesRegex(controller.ControllerError, "left its queued state"):
            self.validate(hostile_job=job)

    def test_rejects_every_existing_hostile_assignment_field(self):
        for field, value in {
            "runner_id": 44,
            "runner_name": "another-runner",
            "runner_group_id": 1,
            "runner_group_name": "Default",
        }.items():
            with self.subTest(field=field):
                job = exact_hostile_job()
                job[field] = value
                with self.assertRaisesRegex(controller.ControllerError, "acquired a runner"):
                    self.validate(hostile_job=job)

    def test_rejects_hostile_label_drift(self):
        job = exact_hostile_job()
        job["labels"] = ["self-hosted"]
        with self.assertRaisesRegex(controller.ControllerError, "exact denial-control labels"):
            self.validate(hostile_job=job)


class AssignmentTest(unittest.TestCase):
    def test_accepts_exact_runner_and_group(self):
        controller.validate_job_assignment(
            {
                "id": 9,
                "runner_id": 4,
                "runner_name": "phpnomad-jit-2-1",
                "runner_group_id": 1,
                "runner_group_name": controller.RUNNER_GROUP_NAME,
            },
            4,
            "phpnomad-jit-2-1",
        )

    def test_rejects_another_runner(self):
        with self.assertRaisesRegex(controller.ControllerError, "runner ID"):
            controller.validate_job_assignment(
                {"id": 9, "runner_id": 5, "runner_name": "phpnomad-jit-2-1", "runner_group_id": 1,
                 "runner_group_name": controller.RUNNER_GROUP_NAME},
                4,
                "phpnomad-jit-2-1",
            )

    def test_rejects_another_group(self):
        with self.assertRaisesRegex(controller.ControllerError, "runner group"):
            controller.validate_job_assignment(
                {"id": 9, "runner_id": 4, "runner_name": "phpnomad-jit-2-1", "runner_group_id": 7,
                 "runner_group_name": controller.RUNNER_GROUP_NAME},
                4,
                "phpnomad-jit-2-1",
            )

    def test_rejects_another_group_name(self):
        with self.assertRaisesRegex(controller.ControllerError, "group name"):
            controller.validate_job_assignment(
                {
                    "id": 9,
                    "runner_id": 4,
                    "runner_name": "phpnomad-jit-2-1",
                    "runner_group_id": controller.RUNNER_GROUP_ID,
                    "runner_group_name": "Hostile Group",
                },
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


class CredentialRequestTest(unittest.TestCase):
    def args(self, **changes):
        values = {
            "token_file": None,
            "relay_token_file": None,
            "relay_credential_evidence": None,
            "public_token_file": None,
            "public_credential_evidence": None,
        }
        values.update(changes)
        return type("Args", (), values)()

    def relay_files(self):
        return {
            "relay_token_file": pathlib.Path("relay.token"),
            "relay_credential_evidence": pathlib.Path("relay.json"),
            "public_token_file": pathlib.Path("public.token"),
            "public_credential_evidence": pathlib.Path("public.json"),
        }

    def test_organization_mode_keeps_its_one_explicit_token(self):
        args = self.args(token_file=pathlib.Path("organization.token"))
        self.assertIsNone(controller.credential_request(args, None))

    def test_relay_mode_rejects_the_shared_token_option(self):
        args = self.args(token_file=pathlib.Path("shared.token"), **self.relay_files())
        with self.assertRaisesRegex(controller.ControllerError, "rejects the shared"):
            controller.credential_request(args, {"relay": True})

    def test_relay_mode_requires_four_distinct_file_roles(self):
        for field in self.relay_files():
            with self.subTest(field=field):
                files = self.relay_files()
                files[field] = None
                with self.assertRaisesRegex(controller.ControllerError, "distinct relay and public"):
                    controller.credential_request(self.args(**files), {"relay": True})

    def test_relay_mode_returns_the_exact_split_file_roles(self):
        files = self.relay_files()
        result = controller.credential_request(self.args(**files), {"relay": True})
        self.assertEqual(result["relay_token_file"], files["relay_token_file"])
        self.assertEqual(result["public_token_file"], files["public_token_file"])


class CredentialEvidenceTest(unittest.TestCase):
    NOW = controller.datetime(2026, 8, 25, 18, 0, tzinfo=controller.timezone.utc)

    def evidence(self, repository, repository_id, permissions, minutes=60):
        expires = self.NOW + controller.timedelta(minutes=minutes)
        return {
            "credential_type": controller.CREDENTIAL_TYPE,
            "creation_response": {
                "repositories": [{"id": repository_id, "full_name": repository}],
                "permissions": permissions,
                "expires_at": expires.isoformat().replace("+00:00", "Z"),
            },
            "revocation": controller.CREDENTIAL_REVOCATION,
        }

    def files(self, directory, prefix, token, evidence):
        token_path = pathlib.Path(directory) / f"{prefix}.token"
        evidence_path = pathlib.Path(directory) / f"{prefix}.json"
        token_path.write_text(token, encoding="utf-8")
        evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
        token_path.chmod(0o600)
        evidence_path.chmod(0o600)
        return token_path, evidence_path

    def load_relay(self, token_path, evidence_path):
        cleanup = controller.RelayCredentialCleanup(evidence_path.parent)
        handle = cleanup.register_token("relay", token_path)
        evidence_text, evidence_file = controller.secure_file_readback(
            evidence_path, "relay credential evidence file"
        )
        return controller.load_credential(
            "relay",
            handle,
            evidence_text,
            evidence_file,
            controller.RELAY_REPOSITORY,
            controller.RELAY_REPOSITORY_ID,
            controller.RELAY_CREDENTIAL_PERMISSIONS,
            now=self.NOW,
        )

    def test_accepts_exact_repository_permissions_expiry_modes_and_revocation(self):
        evidence = self.evidence(
            controller.RELAY_REPOSITORY,
            controller.RELAY_REPOSITORY_ID,
            controller.RELAY_CREDENTIAL_PERMISSIONS,
        )
        with tempfile.TemporaryDirectory() as directory:
            token_path, evidence_path = self.files(directory, "relay", "relay-secret", evidence)
            credential = self.load_relay(token_path, evidence_path)

        self.assertEqual(credential["repository"], controller.RELAY_REPOSITORY)
        self.assertEqual(credential["permissions"], controller.RELAY_CREDENTIAL_PERMISSIONS)
        self.assertEqual(credential["token_file"]["mode"], "0600")
        self.assertEqual(credential["evidence_file"]["mode"], "0600")
        self.assertEqual(credential["revocation"], controller.CREDENTIAL_REVOCATION)

    def test_rejects_cross_repository_or_permission_authority(self):
        mutations = (
            (
                controller.REPOSITORY,
                controller.RELAY_REPOSITORY_ID,
                controller.RELAY_CREDENTIAL_PERMISSIONS,
            ),
            (
                controller.RELAY_REPOSITORY,
                controller.RELAY_REPOSITORY_ID,
                controller.PUBLIC_CREDENTIAL_PERMISSIONS,
            ),
        )
        for repository, repository_id, permissions in mutations:
            with self.subTest(repository=repository, permissions=permissions):
                evidence = self.evidence(repository, repository_id, permissions)
                with tempfile.TemporaryDirectory() as directory:
                    paths = self.files(directory, "relay", "relay-secret", evidence)
                    with self.assertRaises(controller.ControllerError):
                        self.load_relay(*paths)

    def test_rejects_credential_evidence_containing_the_token(self):
        evidence = self.evidence(
            controller.RELAY_REPOSITORY,
            controller.RELAY_REPOSITORY_ID,
            controller.RELAY_CREDENTIAL_PERMISSIONS,
        )
        evidence["creation_response"]["token"] = "must-not-be-preserved"
        with tempfile.TemporaryDirectory() as directory:
            paths = self.files(directory, "relay", "relay-secret", evidence)
            with self.assertRaisesRegex(controller.ControllerError, "contains a secret"):
                self.load_relay(*paths)

    def test_rejects_nonexact_file_modes(self):
        evidence = self.evidence(
            controller.RELAY_REPOSITORY,
            controller.RELAY_REPOSITORY_ID,
            controller.RELAY_CREDENTIAL_PERMISSIONS,
        )
        for target in ("token", "evidence"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as directory:
                token_path, evidence_path = self.files(directory, "relay", "relay-secret", evidence)
                (token_path if target == "token" else evidence_path).chmod(0o640)
                with self.assertRaisesRegex(controller.ControllerError, "exact mode 0600"):
                    self.load_relay(token_path, evidence_path)

    def test_rejects_expired_or_implausibly_long_installation_tokens(self):
        for minutes in (5, 120):
            with self.subTest(minutes=minutes):
                evidence = self.evidence(
                    controller.RELAY_REPOSITORY,
                    controller.RELAY_REPOSITORY_ID,
                    controller.RELAY_CREDENTIAL_PERMISSIONS,
                    minutes=minutes,
                )
                with tempfile.TemporaryDirectory() as directory:
                    paths = self.files(directory, "relay", "relay-secret", evidence)
                    with self.assertRaisesRegex(controller.ControllerError, "45-to-65-minute"):
                        self.load_relay(*paths)

    def test_live_repository_readback_must_contain_only_the_named_repository(self):
        exact = [{"id": controller.RELAY_REPOSITORY_ID, "full_name": controller.RELAY_REPOSITORY}]
        self.assertEqual(
            controller.validate_credential_repository_readback(
                "relay", exact, controller.RELAY_REPOSITORY, controller.RELAY_REPOSITORY_ID
            ),
            exact,
        )
        with self.assertRaisesRegex(controller.ControllerError, "live repository readback"):
            controller.validate_credential_repository_readback(
                "relay",
                exact + [{"id": controller.REPOSITORY_ID, "full_name": controller.REPOSITORY}],
                controller.RELAY_REPOSITORY,
                controller.RELAY_REPOSITORY_ID,
            )

    def exact_request(
        self,
        directory,
        *,
        relay_token="relay-secret",
        public_token="public-secret",
        relay_evidence=None,
        public_evidence=None,
    ):
        relay_evidence = relay_evidence or self.evidence(
            controller.RELAY_REPOSITORY,
            controller.RELAY_REPOSITORY_ID,
            controller.RELAY_CREDENTIAL_PERMISSIONS,
        )
        public_evidence = public_evidence or self.evidence(
            controller.REPOSITORY,
            controller.REPOSITORY_ID,
            controller.PUBLIC_CREDENTIAL_PERMISSIONS,
        )
        relay_path, relay_json = self.files(
            directory, "relay", relay_token, relay_evidence
        )
        public_path, public_json = self.files(
            directory, "public", public_token, public_evidence
        )
        return {
            "relay_token_file": relay_path,
            "relay_evidence_file": relay_json,
            "public_token_file": public_path,
            "public_evidence_file": public_json,
        }

    def assert_cleanup_failure(
        self,
        request,
        directory,
        message,
        expected_revocations,
        *,
        relay_repositories=None,
        public_repositories=None,
    ):
        cleanup = controller.RelayCredentialCleanup(pathlib.Path(directory))
        relay_repositories = relay_repositories or [
            {
                "id": controller.RELAY_REPOSITORY_ID,
                "full_name": controller.RELAY_REPOSITORY,
            }
        ]
        public_repositories = public_repositories or [
            {"id": controller.REPOSITORY_ID, "full_name": controller.REPOSITORY}
        ]
        with mock.patch.object(
            controller, "RelayCredentialCleanup", return_value=cleanup
        ), mock.patch.object(
            controller.GitHubTransport,
            "revoke_and_verify",
            return_value={"delete_status": 204, "verification_status": 401},
        ) as revoke, mock.patch.object(
            controller.RelayGitHub,
            "installation_repositories",
            return_value=relay_repositories,
        ), mock.patch.object(
            controller.PublicGitHub,
            "installation_repositories",
            return_value=public_repositories,
        ), self.assertRaisesRegex(controller.ControllerError, message):
            controller.run_relay_with_cleanup(
                request,
                pathlib.Path(directory),
                lambda _state: self.fail("Rejected credentials reached proof work"),
                now=self.NOW,
            )

        self.assertEqual(revoke.call_count, expected_revocations)
        for handle in cleanup.handles:
            self.assertEqual(handle["token"], "")
            self.assertEqual(handle["revoker"].token, "")
            for target in handle["memory_targets"]:
                self.assertEqual(
                    target.get("token") if isinstance(target, dict) else target.token,
                    "",
                )
        for path in {
            request["relay_token_file"], request["public_token_file"]
        }:
            self.assertFalse(path.exists())

    def test_outer_boundary_revokes_after_failure_loading_second_evidence_file(self):
        with tempfile.TemporaryDirectory() as directory:
            request = self.exact_request(directory)
            request["public_evidence_file"].chmod(0o640)
            self.assert_cleanup_failure(
                request, directory, "exact mode 0600", expected_revocations=2
            )

    def test_outer_boundary_revokes_after_invalid_second_permissions(self):
        public_evidence = self.evidence(
            controller.REPOSITORY,
            controller.REPOSITORY_ID,
            controller.RELAY_CREDENTIAL_PERMISSIONS,
        )
        with tempfile.TemporaryDirectory() as directory:
            request = self.exact_request(directory, public_evidence=public_evidence)
            self.assert_cleanup_failure(
                request, directory, "permissions are not exact", expected_revocations=2
            )

    def test_outer_boundary_revokes_after_invalid_second_expiry(self):
        public_evidence = self.evidence(
            controller.REPOSITORY,
            controller.REPOSITORY_ID,
            controller.PUBLIC_CREDENTIAL_PERMISSIONS,
            minutes=5,
        )
        with tempfile.TemporaryDirectory() as directory:
            request = self.exact_request(directory, public_evidence=public_evidence)
            self.assert_cleanup_failure(
                request, directory, "45-to-65-minute", expected_revocations=2
            )

    def test_outer_boundary_preserves_primary_rejection_and_reports_cleanup_failure(self):
        public_evidence = self.evidence(
            controller.REPOSITORY,
            controller.REPOSITORY_ID,
            controller.PUBLIC_CREDENTIAL_PERMISSIONS,
            minutes=5,
        )
        with tempfile.TemporaryDirectory() as directory:
            request = self.exact_request(directory, public_evidence=public_evidence)
            cleanup = controller.RelayCredentialCleanup(pathlib.Path(directory))
            with mock.patch.object(
                controller, "RelayCredentialCleanup", return_value=cleanup
            ), mock.patch.object(
                controller.GitHubTransport,
                "revoke_and_verify",
                side_effect=controller.ControllerError("revocation unavailable"),
            ) as revoke, self.assertRaisesRegex(
                controller.ControllerError,
                "45-to-65-minute.*credential cleanup also failed.*revocation unavailable",
            ):
                controller.run_relay_with_cleanup(
                    request,
                    pathlib.Path(directory),
                    lambda _state: self.fail("Rejected credentials reached proof work"),
                    now=self.NOW,
                )

            self.assertEqual(revoke.call_count, 2)
            self.assertFalse(request["relay_token_file"].exists())
            self.assertFalse(request["public_token_file"].exists())
            for handle in cleanup.handles:
                self.assertEqual(handle["token"], "")
                self.assertEqual(handle["revoker"].token, "")

    def test_outer_boundary_revokes_duplicate_token_path_once(self):
        with tempfile.TemporaryDirectory() as directory:
            request = self.exact_request(directory)
            request["public_token_file"] = request["relay_token_file"]
            self.assert_cleanup_failure(
                request, directory, "reuse one token file", expected_revocations=1
            )

    def test_outer_boundary_revokes_after_duplicate_evidence_path(self):
        with tempfile.TemporaryDirectory() as directory:
            request = self.exact_request(directory)
            request["public_evidence_file"] = request["relay_evidence_file"]
            self.assert_cleanup_failure(
                request, directory, "reuse one evidence file", expected_revocations=2
            )

    def test_outer_boundary_revokes_duplicate_token_value_once_and_removes_both_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            request = self.exact_request(
                directory, relay_token="same-secret", public_token="same-secret"
            )
            self.assert_cleanup_failure(
                request, directory, "reuse one token value", expected_revocations=1
            )

    def test_prepare_rejects_token_value_reuse_across_distinct_files(self):
        with tempfile.TemporaryDirectory() as directory:
            request = self.exact_request(
                directory, relay_token="same-secret", public_token="same-secret"
            )
            self.assert_cleanup_failure(
                request, directory, "reuse one token value", expected_revocations=1
            )

    def test_outer_boundary_revokes_after_either_live_repository_readback_fails(self):
        extra = {"id": 999, "full_name": "phpnomad/not-authorized"}
        for role in ("relay", "public"):
            with self.subTest(role=role), tempfile.TemporaryDirectory() as directory:
                request = self.exact_request(directory)
                relay_repositories = [
                    {
                        "id": controller.RELAY_REPOSITORY_ID,
                        "full_name": controller.RELAY_REPOSITORY,
                    }
                ]
                public_repositories = [
                    {"id": controller.REPOSITORY_ID, "full_name": controller.REPOSITORY}
                ]
                if role == "relay":
                    relay_repositories.append(extra)
                else:
                    public_repositories.append(extra)
                self.assert_cleanup_failure(
                    request,
                    directory,
                    "live repository readback",
                    expected_revocations=2,
                    relay_repositories=relay_repositories,
                    public_repositories=public_repositories,
                )

    def test_live_scope_failure_revokes_both_validated_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            request = self.exact_request(directory)
            self.assert_cleanup_failure(
                request,
                directory,
                "live repository readback",
                expected_revocations=2,
                public_repositories=[
                    {"id": controller.REPOSITORY_ID, "full_name": controller.REPOSITORY},
                    {
                        "id": controller.RELAY_REPOSITORY_ID,
                        "full_name": controller.RELAY_REPOSITORY,
                    },
                ],
            )

    def test_prepare_builds_distinct_clients_and_preserves_safe_readbacks(self):
        with tempfile.TemporaryDirectory() as directory:
            request = self.exact_request(directory)
            observed = {}

            def operation(state):
                observed["relay_type"] = type(state["relay_github"])
                observed["public_type"] = type(state["public_github"])
                observed["tokens_distinct"] = (
                    state["relay_github"].token != state["public_github"].token
                )

            with mock.patch.object(
                controller.RelayGitHub,
                "installation_repositories",
                return_value=[
                    {
                        "id": controller.RELAY_REPOSITORY_ID,
                        "full_name": controller.RELAY_REPOSITORY,
                    }
                ],
            ), mock.patch.object(
                controller.PublicGitHub,
                "installation_repositories",
                return_value=[
                    {"id": controller.REPOSITORY_ID, "full_name": controller.REPOSITORY}
                ],
            ), mock.patch.object(
                controller.GitHubTransport,
                "revoke_and_verify",
                return_value={"delete_status": 204, "verification_status": 401},
            ):
                controller.run_relay_with_cleanup(
                    request, pathlib.Path(directory), operation, now=self.NOW
                )
            audit = (pathlib.Path(directory) / "credentials.jsonl").read_text(
                encoding="utf-8"
            )

        self.assertIs(observed["relay_type"], controller.RelayGitHub)
        self.assertIs(observed["public_type"], controller.PublicGitHub)
        self.assertTrue(observed["tokens_distinct"])
        self.assertNotIn("relay-secret", audit)
        self.assertNotIn("public-secret", audit)

    def test_clients_expose_no_cross_repository_privileged_method(self):
        relay = controller.RelayGitHub("relay-secret")
        public = controller.PublicGitHub("public-secret")
        self.assertFalse(hasattr(relay, "create_status"))
        self.assertFalse(hasattr(public, "jit_config"))
        self.assertFalse(hasattr(public, "remove_runner"))

    def test_revocation_verifies_both_tokens_and_removes_both_files(self):
        with tempfile.TemporaryDirectory() as directory:
            request = self.exact_request(directory)
            cleanup = controller.RelayCredentialCleanup(pathlib.Path(directory))
            relay_handle = cleanup.register_token("relay", request["relay_token_file"])
            public_handle = cleanup.register_token("public", request["public_token_file"])
            with mock.patch.object(
                controller.GitHubTransport,
                "revoke_and_verify",
                return_value={"delete_status": 204, "verification_status": 401},
            ) as revoke:
                cleanup.cleanup()
            audit = (pathlib.Path(directory) / "credentials.jsonl").read_text(
                encoding="utf-8"
            )

            self.assertFalse(request["relay_token_file"].exists())
            self.assertFalse(request["public_token_file"].exists())
            self.assertEqual(relay_handle["token"], "")
            self.assertEqual(public_handle["token"], "")
            self.assertEqual(revoke.call_count, 2)
            self.assertEqual(audit.count('"phase": "revoked"'), 2)

    def test_transport_requires_204_revocation_and_401_invalidity_readback(self):
        deleted = mock.MagicMock()
        deleted.__enter__.return_value.status = 204
        deleted.__enter__.return_value.read.return_value = b""
        denied = controller.urllib.error.HTTPError(
            "https://api.github.com/installation/repositories",
            401,
            "Bad credentials",
            {},
            io.BytesIO(b"{}"),
        )
        github = controller.GitHubTransport("temporary-secret")

        with mock.patch.object(
            controller.urllib.request, "urlopen", side_effect=[deleted, denied]
        ) as urlopen:
            readback = github.revoke_and_verify()

        self.assertEqual(
            readback, {"delete_status": 204, "verification_status": 401}
        )
        self.assertEqual(urlopen.call_count, 2)
        denied.close()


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

    def test_denial_observation_failure_stops_listener_and_runs_exact_cleanup(self):
        github = mock.Mock(spec=controller.GitHub)
        github.jobs.return_value = completed_jobs()
        github.run.return_value = exact_hostile_run()
        github.job.return_value = exact_hostile_job()
        process = mock.Mock()
        process.poll.return_value = None
        process.wait.return_value = -15
        runner = {
            "id": 44,
            "name": "phpnomad-jit-7-11",
            "status": "online",
            "busy": False,
            "labels": [
                {"name": label}
                for label in controller.expected_job_labels(7, 1, "phpnomad-job-missing-sibling-contract")
            ],
        }
        completed = subprocess.CompletedProcess(["lxc"], 0, "", "")
        run = exact_run()
        run["run_attempt"] = 1
        denial = {
            "run_id": 12,
            "job_id": 90,
            "job_label": "phpnomad-job-missing-sibling-contract",
        }

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
            controller, "guarded_jit_config", return_value="one-use-config"
        ) as guarded, mock.patch.object(controller, "run_command", return_value=completed), mock.patch.object(
            controller, "validate_guest_config"
        ), mock.patch.object(controller, "wait_for_guest_agent"), mock.patch.object(
            controller.subprocess, "Popen", return_value=process
        ), mock.patch.object(
            controller, "wait_for_runner", side_effect=[runner, None]
        ), mock.patch.object(
            controller, "observe_denied_assignment", side_effect=controller.ControllerError("hostile assigned")
        ), mock.patch.object(
            controller, "collect_diagnostics", return_value=True
        ) as diagnostics, mock.patch.object(
            controller, "destroy_guest"
        ) as destroy, mock.patch.object(
            controller, "remove_registration", return_value=44
        ) as remove, mock.patch.object(
            controller, "instance_exists", return_value=False
        ):
            with self.assertRaisesRegex(controller.ControllerError, "hostile assigned"):
                controller.run_guest(
                    github,
                    run,
                    7,
                    11,
                    None,
                    SHA,
                    pathlib.Path(directory),
                    2400,
                    denial,
                )

        process.terminate.assert_called_once_with()
        guarded.assert_called_once_with(
            github,
            run,
            SHA,
            "phpnomad-jit-7-11",
            controller.expected_job_labels(7, 1, "phpnomad-job-missing-sibling-contract"),
        )
        diagnostics.assert_called_once_with("phpnomad-jit-7-11", mock.ANY)
        destroy.assert_called_once_with("phpnomad-jit-7-11")
        remove.assert_called_once_with(github, "phpnomad-jit-7-11")

    def test_post_side_effect_then_response_failure_removes_a_delayed_registration(self):
        github = mock.Mock(spec=controller.GitHub)
        github.runner_group.return_value = exact_group()
        github.selected_repositories.return_value = [{"id": controller.REPOSITORY_ID}]
        state = {"accepted": False, "removed": False, "queries": 0}
        runner_name = "phpnomad-jit-7-1"

        def accepted_then_response_failed(_runner_name, _labels):
            state["accepted"] = True
            raise controller.ControllerError("response decode failed after accepted POST")

        def runners():
            state["queries"] += 1
            if state["accepted"] and not state["removed"] and state["queries"] >= 2:
                return [{"id": 44, "name": runner_name}]
            return []

        def remove_runner(runner_id):
            self.assertEqual(runner_id, 44)
            state["removed"] = True

        github.jit_config.side_effect = accepted_then_response_failed
        github.runners.side_effect = runners
        github.remove_runner.side_effect = remove_runner
        run = exact_run()
        queued_job = {
            "id": 1,
            "name": "phpunit / PHP 8.2 / current",
            "status": "queued",
            "runner_id": 0,
        }

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
            controller, "REGISTRATION_SETTLEMENT_SECONDS", 1
        ), mock.patch.object(
            controller.time, "monotonic", side_effect=[0, 0, 0.5, 0.5, 1, 2, 3, 4]
        ), mock.patch.object(
            controller.time, "sleep"
        ), mock.patch.object(
            controller, "run_command"
        ) as command, mock.patch.object(
            controller, "collect_diagnostics", return_value=True
        ) as diagnostics, mock.patch.object(
            controller, "destroy_guest"
        ) as destroy, mock.patch.object(
            controller, "instance_exists", return_value=False
        ):
            with self.assertRaisesRegex(controller.ControllerError, "response decode failed"):
                controller.run_guest(
                    github,
                    run,
                    7,
                    1,
                    queued_job,
                    SHA,
                    pathlib.Path(directory),
                    2400,
                )

        command.assert_not_called()
        github.jit_config.assert_called_once_with(
            runner_name,
            controller.expected_job_labels(7, 1, controller.EXPECTED_JOBS[queued_job["name"]]),
        )
        github.remove_runner.assert_called_once_with(44)
        self.assertTrue(state["removed"])
        self.assertGreaterEqual(state["queries"], 6)
        diagnostics.assert_called_once_with(runner_name, mock.ANY)
        destroy.assert_called_once_with(runner_name)

    def test_jit_response_failure_enters_late_registration_settlement(self):
        github = mock.Mock(spec=controller.GitHub)
        queued_job = {
            "id": 1,
            "name": "phpunit / PHP 8.2 / current",
            "status": "queued",
            "runner_id": 0,
        }
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
            controller, "guarded_jit_config", side_effect=controller.ControllerError("response failed")
        ), mock.patch.object(
            controller, "collect_diagnostics", return_value=True
        ), mock.patch.object(
            controller, "destroy_guest"
        ), mock.patch.object(
            controller, "settle_late_registration", return_value=44
        ) as settle, mock.patch.object(
            controller, "remove_registration"
        ) as remove, mock.patch.object(
            controller, "instance_exists", return_value=False
        ), mock.patch.object(
            controller, "wait_for_runner", return_value=None
        ):
            with self.assertRaisesRegex(controller.ControllerError, "response failed"):
                controller.run_guest(
                    github,
                    exact_run(),
                    7,
                    1,
                    queued_job,
                    SHA,
                    pathlib.Path(directory),
                    2400,
                )

        settle.assert_called_once_with(github, "phpnomad-jit-7-1")
        remove.assert_not_called()


class RelayRepositoryAndWorkflowTest(unittest.TestCase):
    def test_accepts_the_exact_private_relay_repository(self):
        controller.validate_relay_repository(exact_relay_repository())

    def test_rejects_every_repository_identity_or_privacy_drift(self):
        mutations = {
            "id": 1,
            "full_name": "phpnomad/another-relay",
            "private": False,
            "visibility": "public",
            "owner": {"login": "another-owner"},
            "archived": True,
            "disabled": True,
            "default_branch": "develop",
        }
        for field, value in mutations.items():
            with self.subTest(field=field):
                repository = exact_relay_repository()
                repository[field] = value
                with self.assertRaises(controller.ControllerError):
                    controller.validate_relay_repository(repository)

    def test_accepts_the_exact_active_relay_workflow(self):
        controller.validate_relay_workflow(exact_relay_workflow())

    def test_rejects_every_workflow_identity_or_state_drift(self):
        mutations = {
            "id": controller.RELAY_WORKFLOW_ID + 1,
            "path": ".github/workflows/another.yml",
            "name": "Another workflow",
            "state": "disabled_manually",
        }
        for field, value in mutations.items():
            with self.subTest(field=field):
                workflow = exact_relay_workflow()
                workflow[field] = value
                with self.assertRaises(controller.ControllerError):
                    controller.validate_relay_workflow(workflow)


class RelayRunIdentityTest(unittest.TestCase):
    def assert_rejected(self, field, value):
        run = exact_relay_run()
        run[field] = value
        with self.assertRaises(controller.ControllerError):
            controller.validate_relay_run(run, RELAY_SHA, SOURCE_SHA, GRAPHQL_SHA)

    def test_accepts_exact_workflow_revision_ref_actors_inputs_and_attempt(self):
        self.assertEqual(
            controller.validate_relay_run(exact_relay_run(), RELAY_SHA, SOURCE_SHA, GRAPHQL_SHA),
            2,
        )

    def test_rejects_another_workflow_path(self):
        self.assert_rejected("path", controller.WORKFLOW_PATH)

    def test_rejects_another_workflow_id(self):
        self.assert_rejected("workflow_id", controller.RELAY_WORKFLOW_ID + 1)

    def test_rejects_another_workflow_commit(self):
        self.assert_rejected("head_sha", "4" * 40)

    def test_rejects_another_workflow_ref(self):
        self.assert_rejected("head_branch", "main")

    def test_rejects_a_nonmanual_event(self):
        self.assert_rejected("event", "push")

    def test_rejects_another_actor(self):
        self.assert_rejected("actor", {"login": "public-contributor"})

    def test_rejects_another_triggering_actor(self):
        self.assert_rejected("triggering_actor", {"login": "public-contributor"})

    def test_rejects_another_repository(self):
        self.assert_rejected("repository", {"full_name": controller.REPOSITORY})

    def test_rejects_any_input_drift(self):
        self.assert_rejected("display_title", controller.relay_display_title("4" * 40, GRAPHQL_SHA))

    def test_rejects_missing_or_nonpositive_attempt(self):
        for value in (None, 0, "2"):
            with self.subTest(value=value):
                self.assert_rejected("run_attempt", value)

    def test_rejects_malformed_expected_commit_inputs(self):
        for source, sibling in (("A" * 40, GRAPHQL_SHA), (SOURCE_SHA, "short")):
            with self.subTest(source=source, sibling=sibling):
                with self.assertRaisesRegex(controller.ControllerError, "40 lowercase"):
                    controller.validate_relay_run(exact_relay_run(), RELAY_SHA, source, sibling)


class RelayApiScopeTest(unittest.TestCase):
    def test_uses_repository_scoped_jit_without_a_runner_group(self):
        github = controller.RelayGitHub("hidden")
        with mock.patch.object(
            github, "request", return_value={"encoded_jit_config": "one-use-config"}
        ) as request:
            result = github.jit_config("phpnomad-jit-77-1", ["self-hosted"])

        self.assertEqual(result, "one-use-config")
        request.assert_called_once_with(
            "POST",
            f"repos/{controller.RELAY_REPOSITORY}/actions/runners/generate-jitconfig",
            {"name": "phpnomad-jit-77-1", "work_folder": "_work", "labels": ["self-hosted"]},
        )

    def test_lists_and_removes_only_repository_scoped_runners(self):
        github = controller.RelayGitHub("hidden")
        with mock.patch.object(
            github, "request", side_effect=[{"runners": [{"id": 3}]}, {}]
        ) as request:
            self.assertEqual(github.runners(), [{"id": 3}])
            github.remove_runner(3)

        self.assertEqual(
            request.call_args_list,
            [
                mock.call("GET", f"repos/{controller.RELAY_REPOSITORY}/actions/runners?per_page=100"),
                mock.call("DELETE", f"repos/{controller.RELAY_REPOSITORY}/actions/runners/3"),
            ],
        )

    def test_accepts_the_real_group_fields_when_repository_membership_proves_scope(self):
        job = real_repository_scoped_job_fixture()
        runner = {"id": 21, "name": "worker-phpnomad"}

        result = controller.validate_relay_job_assignment(
            job, 21, "worker-phpnomad", [runner]
        )

        self.assertIs(result, runner)
        self.assertEqual(job["runner_group_id"], 1)
        self.assertEqual(job["runner_group_name"], "Default")

    def test_rejects_an_assigned_runner_absent_from_the_relay_repository_set(self):
        job = real_repository_scoped_job_fixture()
        with self.assertRaisesRegex(controller.ControllerError, "not an exact member"):
            controller.validate_relay_job_assignment(
                job, 21, "worker-phpnomad", [{"id": 44, "name": "another-runner"}]
            )

    def test_preserves_the_real_group_fields_as_observation_not_scope_evidence(self):
        self.assertEqual(
            controller.observed_runner_group(real_repository_scoped_job_fixture()),
            {"runner_group_id": 1, "runner_group_name": "Default"},
        )

    def test_rejects_fabricated_or_incomplete_group_evidence(self):
        job = real_repository_scoped_job_fixture()
        job.pop("runner_group_name")
        with self.assertRaisesRegex(controller.ControllerError, "complete runner-group readback"):
            controller.observed_runner_group(job)

    def test_creates_a_status_only_on_the_exact_public_source_commit(self):
        github = controller.PublicGitHub("hidden")
        with mock.patch.object(github, "request", return_value={"id": 8}) as request:
            github.create_status(SOURCE_SHA, "phpnomad-uat/check", "https://example.test/job", "proof")

        request.assert_called_once_with(
            "POST",
            f"repos/{controller.REPOSITORY}/statuses/{SOURCE_SHA}",
            {
                "state": "success",
                "context": "phpnomad-uat/check",
                "target_url": "https://example.test/job",
                "description": "proof",
            },
        )


class RelayHostileControlTest(unittest.TestCase):
    LABEL = controller.EXPECTED_JOBS["Missing sibling fails, then clean checkout passes"]

    def test_accepts_exact_matching_public_job_only_while_unassigned(self):
        controller.validate_public_hostile_control(
            exact_public_hostile_for_relay(),
            exact_public_hostile_job_for_relay(),
            77,
            2,
            88,
            99,
            self.LABEL,
        )

    def test_rejects_public_assignment_or_label_drift(self):
        for mutation in ("assignment", "labels"):
            with self.subTest(mutation=mutation):
                job = exact_public_hostile_job_for_relay()
                if mutation == "assignment":
                    job["runner_id"] = 4
                else:
                    job["labels"] = ["self-hosted"]
                with self.assertRaises(controller.ControllerError):
                    controller.validate_public_hostile_control(
                        exact_public_hostile_for_relay(), job, 77, 2, 88, 99, self.LABEL
                    )

    def test_rejects_public_run_identity_or_attempt_drift(self):
        for field, value in (("head_sha", "4" * 40), ("run_attempt", 2), ("event", "push")):
            with self.subTest(field=field):
                run = exact_public_hostile_for_relay()
                run[field] = value
                with self.assertRaises(controller.ControllerError):
                    controller.validate_public_hostile_control(
                        run, exact_public_hostile_job_for_relay(), 77, 2, 88, 99, self.LABEL
                    )

    def test_guarded_jit_revalidates_every_control_before_side_effect(self):
        github = mock.Mock(spec=controller.RelayGitHub)
        public_github = mock.Mock(spec=controller.PublicGitHub)
        github.repository.return_value = exact_relay_repository()
        github.workflow.return_value = exact_relay_workflow()
        github.run.return_value = exact_relay_run()
        github.jobs.return_value = relay_jobs()
        public_github.run.return_value = exact_public_hostile_for_relay()
        public_github.job.return_value = exact_public_hostile_job_for_relay()
        github.jit_config.return_value = "one-use-config"
        hostile = {"run_id": 88, "job_id": 99, "job_label": self.LABEL}

        result = controller.guarded_relay_jit_config(
            github,
            public_github,
            exact_relay_run(),
            RELAY_SHA,
            SOURCE_SHA,
            GRAPHQL_SHA,
            hostile,
            "phpnomad-jit-77-1",
            controller.expected_job_labels(77, 2, self.LABEL),
        )

        self.assertEqual(result, "one-use-config")
        github.jit_config.assert_called_once()

    def test_public_assignment_stops_before_repository_jit(self):
        github = mock.Mock(spec=controller.RelayGitHub)
        public_github = mock.Mock(spec=controller.PublicGitHub)
        github.repository.return_value = exact_relay_repository()
        github.workflow.return_value = exact_relay_workflow()
        github.run.return_value = exact_relay_run()
        github.jobs.return_value = relay_jobs()
        public_github.run.return_value = exact_public_hostile_for_relay()
        hostile_job = exact_public_hostile_job_for_relay()
        hostile_job["runner_id"] = 44
        public_github.job.return_value = hostile_job
        hostile = {"run_id": 88, "job_id": 99, "job_label": self.LABEL}

        with self.assertRaisesRegex(controller.ControllerError, "acquired a runner"):
            controller.guarded_relay_jit_config(
                github,
                public_github,
                exact_relay_run(),
                RELAY_SHA,
                SOURCE_SHA,
                GRAPHQL_SHA,
                hostile,
                "phpnomad-jit-77-1",
                controller.expected_job_labels(77, 2, self.LABEL),
            )

        github.jit_config.assert_not_called()

    def test_relay_identity_drift_on_the_immediate_readback_stops_before_jit(self):
        github = mock.Mock(spec=controller.RelayGitHub)
        public_github = mock.Mock(spec=controller.PublicGitHub)
        github.repository.return_value = exact_relay_repository()
        github.workflow.return_value = exact_relay_workflow()
        drifted = exact_relay_run()
        drifted["head_sha"] = "4" * 40
        github.run.return_value = drifted
        hostile = {"run_id": 88, "job_id": 99, "job_label": self.LABEL}

        with self.assertRaisesRegex(controller.ControllerError, "trusted workflow commit"):
            controller.guarded_relay_jit_config(
                github,
                public_github,
                exact_relay_run(),
                RELAY_SHA,
                SOURCE_SHA,
                GRAPHQL_SHA,
                hostile,
                "phpnomad-jit-77-1",
                controller.expected_job_labels(77, 2, self.LABEL),
            )
        github.jit_config.assert_not_called()

    def test_relay_assignment_is_positive_while_public_job_stays_unassigned(self):
        github = mock.Mock(spec=controller.RelayGitHub)
        public_github = mock.Mock(spec=controller.PublicGitHub)
        github.run.return_value = exact_relay_run()
        public_github.run.return_value = exact_public_hostile_for_relay()
        public_github.job.return_value = exact_public_hostile_job_for_relay()
        github.runners.return_value = [exact_relay_runner()]
        github.job.return_value = {
            "id": 1,
            "status": "in_progress",
            "runner_id": 44,
            "runner_name": "phpnomad-jit-77-1",
            "runner_group_id": 1,
            "runner_group_name": "Default",
        }
        hostile = {"run_id": 88, "job_id": 99, "job_label": self.LABEL}

        with mock.patch.object(controller.time, "monotonic", side_effect=[10, 11]):
            job, repository_runner = controller.wait_for_relay_assignment(
                github,
                public_github,
                exact_relay_run(),
                1,
                44,
                "phpnomad-jit-77-1",
                RELAY_SHA,
                SOURCE_SHA,
                GRAPHQL_SHA,
                hostile,
            )

        self.assertEqual(job["runner_id"], 44)
        self.assertEqual(job["runner_group_id"], 1)
        self.assertEqual(repository_runner["id"], 44)
        public_github.job.assert_called_once_with(99)

    def test_public_assignment_during_positive_observation_stops_the_relay(self):
        github = mock.Mock(spec=controller.RelayGitHub)
        public_github = mock.Mock(spec=controller.PublicGitHub)
        github.run.return_value = exact_relay_run()
        public_github.run.return_value = exact_public_hostile_for_relay()
        hostile_job = exact_public_hostile_job_for_relay()
        hostile_job["runner_id"] = 44
        public_github.job.return_value = hostile_job
        hostile = {"run_id": 88, "job_id": 99, "job_label": self.LABEL}

        with mock.patch.object(controller.time, "monotonic", side_effect=[10, 11]), self.assertRaisesRegex(
            controller.ControllerError, "acquired a runner"
        ):
            controller.wait_for_relay_assignment(
                github,
                public_github,
                exact_relay_run(),
                1,
                44,
                "phpnomad-jit-77-1",
                RELAY_SHA,
                SOURCE_SHA,
                GRAPHQL_SHA,
                hostile,
            )
        github.job.assert_not_called()


class RelayStatusEvidenceTest(unittest.TestCase):
    def test_publishes_exact_source_context_and_private_job_evidence_after_cleanup(self):
        github = mock.Mock(spec=controller.PublicGitHub)
        job = relay_jobs(status="completed", conclusion="success")[0]
        job["html_url"] = f"https://github.com/{controller.RELAY_REPOSITORY}/actions/runs/77/job/1"
        relay = {"source_sha": SOURCE_SHA, "graphql_sha": GRAPHQL_SHA}
        record = {"runner_id": 44, "guest_destroyed": True, "registration_removed": True}
        github.create_status.return_value = {
            "id": 501,
            "state": "success",
            "sha": SOURCE_SHA,
            "context": controller.STATUS_CONTEXTS[job["name"]],
            "target_url": job["html_url"],
            "description": f"GraphQL {GRAPHQL_SHA[:12]}, relay job {job['id']}",
        }

        with tempfile.TemporaryDirectory() as directory:
            status = controller.publish_relay_status(
                github, relay, job, record, pathlib.Path(directory) / "statuses.jsonl"
            )

        self.assertEqual(status["id"], 501)
        github.create_status.assert_called_once_with(
            SOURCE_SHA,
            controller.STATUS_CONTEXTS[job["name"]],
            job["html_url"],
            f"GraphQL {GRAPHQL_SHA[:12]}, relay job {job['id']}",
        )

    def test_does_not_publish_a_public_status_for_contract_jobs(self):
        github = mock.Mock(spec=controller.PublicGitHub)
        job = relay_jobs(status="completed", conclusion="success")[-1]
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(
                controller.publish_relay_status(
                    github,
                    {"source_sha": SOURCE_SHA, "graphql_sha": GRAPHQL_SHA},
                    job,
                    {"runner_id": 44},
                    pathlib.Path(directory) / "statuses.jsonl",
                )
            )
        github.create_status.assert_not_called()

    def test_rejects_a_status_readback_that_does_not_match_the_exact_result(self):
        github = mock.Mock(spec=controller.PublicGitHub)
        github.create_status.return_value = {"id": 501, "state": "pending"}
        job = relay_jobs(status="completed", conclusion="success")[0]
        job["html_url"] = f"https://github.com/{controller.RELAY_REPOSITORY}/actions/runs/77/job/1"
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(
            controller.ControllerError, "exact success status"
        ):
            controller.publish_relay_status(
                github,
                {"source_sha": SOURCE_SHA, "graphql_sha": GRAPHQL_SHA},
                job,
                {"runner_id": 44, "guest_destroyed": True, "registration_removed": True},
                pathlib.Path(directory) / "statuses.jsonl",
            )

    def test_rejects_status_publication_before_cleanup_is_proven(self):
        github = mock.Mock(spec=controller.PublicGitHub)
        job = relay_jobs(status="completed", conclusion="success")[0]
        job["html_url"] = f"https://github.com/{controller.RELAY_REPOSITORY}/actions/runs/77/job/1"
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(
            controller.ControllerError, "cleanup is not proven"
        ):
            controller.publish_relay_status(
                github,
                {"source_sha": SOURCE_SHA, "graphql_sha": GRAPHQL_SHA},
                job,
                {"runner_id": 44},
                pathlib.Path(directory) / "statuses.jsonl",
            )
        github.create_status.assert_not_called()

    def test_rejects_a_nonrelay_evidence_url_before_status(self):
        github = mock.Mock(spec=controller.PublicGitHub)
        job = relay_jobs(status="completed", conclusion="success")[0]
        job["html_url"] = "https://github.com/public/repository/actions/runs/1/job/2"
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(
            controller.ControllerError, "private evidence URL"
        ):
            controller.publish_relay_status(
                github,
                {"source_sha": SOURCE_SHA, "graphql_sha": GRAPHQL_SHA},
                job,
                {"runner_id": 44, "guest_destroyed": True, "registration_removed": True},
                pathlib.Path(directory) / "statuses.jsonl",
            )
        github.create_status.assert_not_called()


class WorkflowAttemptBindingTest(unittest.TestCase):
    def test_trusted_workflow_binds_every_job_to_the_run_attempt(self):
        workflow = (CONTROLLER_PATH.parents[2] / ".github/workflows/phpunit.yml").read_text(encoding="utf-8")
        self.assertEqual(workflow.count("phpnomad-attempt-{0}', github.run_attempt"), 3)

    def test_hostile_workflow_requires_and_uses_the_trusted_attempt(self):
        workflow = (CONTROLLER_PATH.parents[2] / ".github/workflows/phpstan.yml").read_text(encoding="utf-8")
        self.assertIn("target_run_attempt:", workflow)
        self.assertIn("phpnomad-attempt-{0}', inputs.target_run_attempt", workflow)


if __name__ == "__main__":
    unittest.main()
