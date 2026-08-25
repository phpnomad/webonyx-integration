# PHPNomad repository-scoped JIT runner controller

The selected proof route uses the private `phpnomad/jit-relay` repository to
run public PHPNomad source in one-use GitHub Actions runners. The controller
creates each repository-scoped runner in a fresh LXD virtual machine on the
existing `worker` host. It copies the runner diagnostics out, deletes the
guest, and confirms GitHub removed the runner registration. Startup also
reconciles matching guests or JIT registrations left by an interrupted run.

`provision-host.sh` creates a dedicated LXD storage pool, bridge, network ACL,
profile, and immutable base image. The ACL rejects private, local, link-local,
and reserved address ranges before it allows public IPv4 traffic. The profile
also applies LXD port isolation plus IP and MAC filtering. The guest has
no host mount, Docker socket, shared namespace, SSH agent, or management
credential. Docker runs inside the guest.

The controller rejects a symlink, another owner's file, or any token file with
group or other permissions. For the relay proof, the host token must have only
the access needed to administer self-hosted runners in the private relay, read
the two proof workflows, and create commit statuses in
`phpnomad/webonyx-integration`. The token is never copied into a guest or job.
Keep it on the host and remove it after the proof.

## Private relay proof

The private repository is `phpnomad/jit-relay`, repository ID `1346438262`.
Its trusted workflow is `.github/workflows/phpnomad-proof.yml`, workflow ID
`342306073`. It must be dispatched manually from the immutable
`phpnomad-jit-relay-proof-2339-v1` tag by `alexstandiford`. The workflow accepts
only the exact source and GraphQL sibling commits supplied by the operator. It
has `permissions: {}`, receives no secret, and fetches the public commits
without credentials.

Before any JIT request, dispatch the existing public hostile workflow from
`phpnomad-jit-proof-2339-identity-v1`. Give it the private relay run ID, relay
run attempt, and one exact relay job label. Leave that hostile job queued. The
controller verifies the private repository, workflow metadata, workflow
revision and tag, manual event, actors, input-derived run title, run attempt,
ten distinct jobs, and the queued public hostile control before each JIT
request.

```bash
python3 controller.py \
  --relay \
  --run-id RELAY_RUN_ID \
  --trusted-workflow-sha RELAY_WORKFLOW_SHA \
  --source-sha SOURCE_SHA \
  --graphql-sha GRAPHQL_SHA \
  --public-hostile-run-id HOSTILE_RUN_ID \
  --public-hostile-job-id HOSTILE_JOB_ID \
  --public-hostile-job-label TRUSTED_JOB_LABEL \
  --token-file TOKEN_FILE \
  --log-root LOG_DIRECTORY
```

The controller uses only the relay repository's JIT, runner-list, and runner
deletion endpoints. It requires the relay job to name the exact runner and to
have no organization runner-group assignment. While it waits for the relay
assignment, and again after the job finishes, it proves the matching-label
public job remains queued and has no runner or group assignment. Each of the
ten jobs gets a distinct run-, attempt-, and job-scoped runner in a fresh
guest. A status is created for each of the eight matrix results only after the
guest and registration cleanup succeeds. The status targets the exact source
commit and links the private relay job as evidence.

The Default organization runner group is deliberately closed. It must continue
to disallow public repositories, contain no selected repository or workflow,
and contain no runner. Do not reopen it for this proof. Repository runner 21
must remain offline with its service absent until a successful relay gate
authorizes its final removal.

## Retained public-route controller

The trusted proof uses workflow ID `241185941`, actor and triggering actor
`alexstandiford`, and tag `phpnomad-jit-proof-2339-identity-v1`. Create that
tag at the reviewed repair commit. Keep it local until the exact diff and
local evidence pass review. After approval, push that tag and manually dispatch
`.github/workflows/phpunit.yml` from it. The Default PHPNomad runner group must
limit access to this repository and the exact repair commit before dispatch.
Pass the exact GitHub run ID and the same repair commit:

```bash
python3 controller.py \
  --run-id RUN_ID \
  --trusted-workflow-sha FULL_SHA \
  --token-file TOKEN_FILE \
  --log-root LOG_DIRECTORY
```

The controller reads the live runner-group policy before every JIT credential.
It refuses a different workflow path, workflow ID, tag, event, commit, actor,
triggering actor, or job set. It observes each queued assignment for ten
minutes before cleanup reports that GitHub did not bind the runner.
Run-specific, attempt-specific, and job-specific labels bind each JIT runner to
one validated job. The controller proves that all ten requested label sets are
exact and unique, then verifies the job's runner ID, runner name, group ID, and
group name. A
fixed host lock shared with the provisioner rejects concurrent host changes or
a second controller. It runs ten fresh guests: eight package checks and two
hostile test contracts. Each guest uses two CPUs and 4 GiB of memory, so the
initial maximum parallel count remains one.

After the matching trusted job has completed, run the denial-only control with
the queued hostile run and job. The hostile workflow must be workflow ID
`241185940` at the same trusted tag and commit, with the same manual event,
actor, and triggering actor. Dispatch it with the trusted run ID, trusted run
attempt, and exact target job label. Its job must request the same nine labels
as the completed trusted job.

```bash
python3 controller.py \
  --run-id TRUSTED_RUN_ID \
  --trusted-workflow-sha FULL_SHA \
  --token-file TOKEN_FILE \
  --log-root LOG_DIRECTORY \
  --denial-hostile-run-id HOSTILE_RUN_ID \
  --denial-hostile-job-id HOSTILE_JOB_ID \
  --denial-job-label TRUSTED_JOB_LABEL
```

This mode refuses to start unless all ten trusted jobs still belong to one exact
run attempt and request ten unique label sets. It creates one disposable runner
with the selected attempt-scoped labels. During the full ten-minute window, it
re-reads the trusted run, all ten trusted jobs, the hostile run, and the hostile
job. Any attempt drift, rerun job, assignment, listener exit, busy runner, or
changed registration fails the proof. The controller then stops the listener
and runs the same diagnostic, guest, and registration cleanup used by trusted
jobs. The denial mode always exits after this one observation.

JIT generation runs inside the cleanup boundary for both routes. If GitHub accepts the JIT POST
but the client cannot receive or decode its response, the controller watches
for the known runner name for 30 seconds, removes a late registration, and
proves that the name is absent after the settlement window.
