# PHPNomad JIT runner controller

The trusted UAT workflow runs public PHPNomad source in one-use GitHub Actions
runners. The controller creates each runner in a fresh LXD virtual machine on
the existing `worker` host. It copies the runner diagnostics out, deletes the
guest, and confirms GitHub removed the runner registration. Startup also
reconciles matching guests or JIT registrations left by an interrupted run.

`provision-host.sh` creates a dedicated LXD storage pool, bridge, network ACL,
profile, and immutable base image. The ACL rejects private, local, link-local,
and reserved address ranges before it allows public IPv4 traffic. The profile
also applies LXD port isolation plus IP and MAC filtering. The guest has
no host mount, Docker socket, shared namespace, SSH agent, or management
credential. Docker runs inside the guest.

The controller rejects a symlink, another owner's file, or any token file with
group or other permissions. The token must
allow Actions reads for `phpnomad/webonyx-integration` and organization
self-hosted runner writes. Keep the token on the host and remove it after a
proof run unless a dedicated GitHub App owns the steady service.

Manually dispatch `.github/workflows/phpunit.yml` only after the Default
PHPNomad runner group limits access to this repository and the exact trusted
workflow commit. Pass the exact GitHub run ID and the same trusted commit:

```bash
python3 controller.py \
  --run-id RUN_ID \
  --trusted-workflow-sha FULL_SHA \
  --token-file TOKEN_FILE \
  --log-root LOG_DIRECTORY
```

The controller reads the live runner-group policy before every JIT credential.
It refuses a different workflow path, non-manual event, commit, or job set.
Run-specific and job-specific labels bind each JIT runner to one validated job,
then the controller verifies the job's runner ID, runner name, and group. A
fixed host lock shared with the provisioner rejects concurrent host changes or
a second controller. It runs ten fresh guests: eight package checks and two
hostile test contracts. Each guest uses two CPUs and 4 GiB of memory, so the
initial maximum parallel count remains one.
