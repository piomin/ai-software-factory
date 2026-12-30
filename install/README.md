# Plan: test cluster for the AI Software Factory (ROSA + 1 GPU node)

This file is the plan for the agent (Claude Code) that builds the test cluster, so the user does not have to explain it again.
Read it completely before touching AWS or the cluster. It is a description, not automation: check the CLI flags with `--help`
before use (the commands are the intended shape) and update this file when reality differs.

The factory itself is described in the top-level `README.md`. This file covers only the cluster and its operators.

**Every install, reinstall or rebuild of the factory follows this file, and it starts with the Intake section below**: check the access to
OpenShift, ask the user for the secrets and the choices, and get a confirmation. Do not run a command that creates or changes anything
before that, and do not start Phase 0 or any later phase on assumptions.

## What the user asked for

- A ROSA cluster on an AWS account the user hands over. **First check the preconditions** and say what has to be done manually.
- One GPU node, preferably **`g7e.12xlarge`** (2x NVIDIA RTX PRO 6000 Blackwell, 96 GB each, 48 vCPU, 512 GiB RAM, 3.8 TB NVMe).
  This fits the model manifests in `ai/` (2 GPUs per deployment, 180-200 GiB memory).
- **Choose the region first**: one that has quota for that node.
- Find **all AZs** that offer the instance type and create a machine pool in each, but **only one pool with replicas 1**, the others 0.
- Install the **Node Feature Discovery Operator** and the **NVIDIA GPU Operator**, and create the one required custom resource of each.
- Install **Red Hat OpenShift Pipelines**.
- Namespaces: **`ai`** (models) and **`agents`** (pipelines).
- Purpose: test the factory end to end, including the requirements agent (README section 6.9).

## Rules

1. **Ask the user before every command that creates, changes or deletes AWS or cluster resources.** The GPU node is expensive and ROSA bills hourly.
   Read-only checks need no confirmation.
2. Never write passwords, tokens, kubeadmin/admin credentials or the GitHub App key into the repo or a commit. Show a one-time password in the
   terminal and tell the user to store it.
3. Confirm with the user that the AWS account in `aws sts get-caller-identity` is the intended one before creating anything.
4. Use `! <command>` (the user types it in the prompt) for interactive logins such as `rosa login --use-auth-code` or `aws configure sso`.
5. Log decisions and results in the *Run log* at the end of this file. Offer to scale the GPU pool to 0 at the end of every session.
6. **Do the Intake first** (next section). The answers decide which phases run; a missing secret found in the middle of an install costs a half-built cluster.
7. Secrets: prefer a file path (for the `.pem`) or a variable the user exported over a value pasted in the chat, use a value only inside the command that
   needs it (`oc create secret ... --from-file`, an environment variable), never write it to a file in this repository, and never print it back. Check that a
   secret exists with `oc get secret`, not with `-o yaml`.

## Intake: check access, ask, confirm

Do this before Phase 0. Steps 1 and 3 are read-only; step 2 is a conversation; nothing is created or changed until step 4 is confirmed.

### Step 1: is there a cluster, and is it ready? (read-only)

First settle **whether a cluster exists and can be used, or whether you have to create it**. Never assume either. If `oc` does not tell you (no context, an
unknown server), ask at once: *"Do you have a cluster for the factory, or should I create one on AWS (ROSA)?"* Then run the checks below on the cluster in question.

| Check | Command | If it fails or shows something |
|---|---|---|
| Logged in | `oc whoami; oc whoami --show-server` | not logged in: ask for the API URL and let the user log in (`! oc login <url> ...`, or the web login command from the console). No cluster at all: the ROSA path, Phase 0 |
| Admin rights | `oc auth can-i '*' '*' --all-namespaces` | must say `yes` (operators, ClusterRoleBinding, the OpenShell gateway); otherwise ask for a cluster-admin login |
| Version | `oc version` | OpenShift 4.19 or later is needed for OpenShell (Phase 6) |
| Operators | `oc get csv -A -o json \| jq -r '.items[].metadata.name' \| sort -u \| grep -E 'nfd\|gpu-operator\|pipelines\|agent-sandbox'` | shows which of Phase 4 and Phase 6 are already done (`sort -u`: global operators are copied into every namespace, `oc get csv -A` alone prints hundreds of rows) |
| GPU | `oc get nodes -l feature.node.kubernetes.io/pci-10de.present=true`; `oc get nodes -o json \| jq '.items[].status.allocatable["nvidia.com/gpu"]'` | no GPU node: the models in `ai/` cannot start. On ROSA look for a GPU pool first (`rosa list machinepools -c <name>`, pools named `gpu-*`). **A pool exists with 0 replicas:** say so, name the pool, the instance type and the AZ, and ask for a confirmation to scale it up (`rosa edit machinepool -c <name> <pool> --replicas 1`, billed hourly; if the launch fails with `InsufficientInstanceCapacity` go to Phase 3.4). The verdict stays *Ready*. **No pool:** ask whether to add one (Phase 3, ROSA only) or to install without the model for now |
| Storage | `oc get sc` | a default class is needed (the manifests use `gp3-csi`) |
| Something already installed | `oc get ns ai agents; oc get pipelines,eventlisteners -n agents; oc get secret github-app github-webhook-secret openshell-client-tls -n agents; oc get secret hf-token -n ai` | anything found: list it for the user and ask before it is overwritten |

State the result as one of three verdicts and tell the user which one it is:

| Verdict | When | What happens next |
|---|---|---|
| **Ready** | logged in as cluster-admin, 4.19 or later, a default storage class; operators and a GPU node present, or the missing ones can be installed by a phase | use it; only the phases for what is missing run (table at the end of this section) |
| **Reachable, not ready** | it answers but something blocks the install: no admin rights, too old, no GPU node, operators that cannot be added | list exactly what is missing and ask: fix it here (a ROSA cluster can get a GPU pool, Phase 3; other clusters only with their own means), or use another cluster, or install without the model for now |
| **No cluster, or no access** | nothing to log in to, or the user says there is none | ask whether the user will provide one (login) or you **create a ROSA cluster**. For the second: run the read-only checks of **Phase 0** (tools, AWS identity, Red Hat login, quota, permissions, leftovers) and of **Phase 1** (regions, quota, AZs, Spot placement scores) **now**, show the tables and let the user choose before the questions of step 2 are finished |

### Step 2: ask the user

Ask everything in one go, so the answers can be checked together. Use `AskUserQuestion` for the choices and plain questions for the values.

| # | Question | Answers and what follows |
|---|---|---|
| 1 | **Which cluster?** | settled in step 1; ask here only what is still open. Existing: nothing more. **New ROSA cluster:** the AWS access (SSO login or keys, as env variables or a profile), the cluster name, public or private (default public), the OpenShift version (default: the newest the GPU Operator supports), **the region** (from the Phase 1 table, the user decides) and an explicit yes to the cost: ROSA and the GPU node bill hourly |
| 2 | **GitHub: do you already have a GitHub App?** | **Yes:** App ID, Installation ID and the path to the private key (`.pem`). **No:** a GitHub token, and the app is created for you (see below) |
| 3 | **Which repository (owner/name) should the factory work on?** | needed in both cases: the app is installed on it, `REPOS` of the requirements scan points to it, and the repository settings of README section 2.3 are applied to it. Ask whether it has an `AGENTS.md` |
| 4 | **Hugging Face token** (read access) | **always needed**: the model weights are downloaded with it (Phase 4b). If the model is gated, the account of the token must have accepted its licence |
| 5 | **Which coding agent?** | `opencode` (default) or `claude-code`. Only for `claude-code`: an `ANTHROPIC_API_KEY` and a `GH_TOKEN` for the secret `claude-github-secrets` |
| 6 | **Images:** the public ones from `quay.io/pminkows` or your own copies? | own private copies: a Quay user and token for an image pull secret (README section 3) |
| 7 | **Which model?** | `qwen38-flash` (default) or `qwen3-coder`; each needs both GPUs, so only one runs at a time |

Not asked, derived by the agent: the **webhook secret** (generated with `openssl rand -hex 32` and set in the app; for an app created from a manifest, the one GitHub returns), the **Route host** and the webhook URL,
the **installation ID** and the app slug when the app is created here, and the bot user id for the commit identity (README section 2.4).
If the user wants the webhook secret of an existing app to stay as it is, ask for it instead.

**When the user has no app and gives a GitHub token.** A token alone cannot create a GitHub App: GitHub requires the user to confirm it in the browser (the
*app manifest flow*). Say so, then do the rest:

1. The token needs to read and administer the target repository (classic `repo`, or a fine-grained token with Administration, Contents, Pull requests and Issues
   read/write on it). Check with `gh api repos/<owner>/<repo> --jq .permissions`.
2. Write the manifest (name that is free on GitHub, `default_permissions`: contents, pull_requests and issues `write`, metadata `read`; `default_events`: `issues`,
   `issue_comment`, `pull_request_review`, `pull_request_review_comment`, plus `pull_request` when `tekton/pipeline-pr-conflict-agent.yaml` exists; a placeholder
   hook URL; a `redirect_url` on `localhost`) and a small local HTML form that posts it to `https://github.com/settings/apps/new`. Keep both outside the repository.
3. **The user** opens the form and clicks *Create GitHub App*. GitHub redirects to `localhost` with a `code`; a one-shot local listener takes it.
   `POST /app-manifests/<code>/conversions` returns the app ID, the slug and the private key. Save the key to a file the user names, outside the repository, mode `600`.
4. **The user** opens `https://github.com/apps/<slug>/installations/new` and installs the app on the repository from question 3. Read the installation ID with the app JWT
   (`GET /app/installations`).
5. After the Route exists (README section 6.5) set the real webhook URL and secret: `gh api -X PATCH /app/hook/config` with the app JWT.
6. With the token apply the repository settings of README section 2.3 (auto-merge, delete head branches, branch protection) after the user has seen what changes.

### Step 3: verify what was given (read-only)

| What | How | Must show |
|---|---|---|
| GitHub App | sign a JWT with the key (the `openssl` steps of `gh-app-token.sh` in `agents/configmap-agent-config.yaml`), `GET /app` | the slug; permissions contents, pull_requests and issues `write`; the events from question 2's list |
| Installation | mint an installation token the same way, `GET /installation/repositories` | the repository of question 3 is in the list |
| GitHub token | `gh api user`; `gh api repos/<owner>/<repo> --jq .permissions` | `admin: true` or at least `push`, and administration if the settings are to be changed |
| Hugging Face | `curl -s -H "Authorization: Bearer $HF_TOKEN" https://huggingface.co/api/whoami-v2`, then `curl -sI -H "Authorization: Bearer $HF_TOKEN" https://huggingface.co/RedHatAI/Qwen3.8-Flash-Next-NVFP4/resolve/main/config.json` | a user name, then `200` or `302` (`401` or `403`: wrong token or a licence not accepted) |
| Registry (private copies) | `oc create secret docker-registry ...` and a test pull in step 4 | a pulled image |

A failed check goes back to the user before anything else happens. Do not "continue and see".

### Step 4: summary and confirmation

Show one table and wait for an explicit yes: the cluster and its server URL, the path (existing or ROSA, with the expected cost), **which phases run and which are
skipped**, whether a GPU pool has to be **scaled up** (its name, type, AZ and the hourly cost, as a separate yes), the GitHub App (given or to be created) and the repository, the agent, the images, the model, what already exists and would be changed, and the secrets that will be
created (`github-app`, `github-webhook-secret` in `agents`, `hf-token` in `ai`, and `claude-github-secrets` or a pull secret only when chosen). Never print a secret value in it.
Then log the decisions in the *Run log* (ids and names only) and go on.

| Situation | Phases to run |
|---|---|
| Existing cluster with GPU, operators and OpenShell | Phase 4b, Phase 5, then the top-level `README.md` sections 2 to 7 |
| Existing cluster, operators missing | Phase 4 and Phase 6 for what is missing, then as above |
| Existing cluster without a GPU node | the pipelines and the listener only (README sections 3 to 7); the model waits for a GPU node |
| No cluster, create a ROSA cluster | Phase 0 to Phase 6, then the top-level `README.md` |

## Status

Update as you go.

- [ ] Intake: access checked, questions answered, secrets verified, summary confirmed (run it again on every new install)
- [x] Phase 0: preconditions checked, manual steps done by the user
- [x] Phase 1: region chosen (eu-central-1, AZs a and b)
- [x] Phase 2: ROSA HCP cluster created and reachable with `oc` (cluster `factory-east`, us-east-2)
- [x] Phase 3: GPU machine pools in every AZ, one node running (gpu-c, us-east-2c)
- [x] Phase 4: operators and custom resources installed
- [x] Phase 5: verified, factory deployed from `master` (requirements agent from PR #2 not deployed)
- [x] Phase 6: OpenShell, so that the agents always run in sandboxes with a policy (gateway installed, the pipelines have no other mode)

## Phase 0: preconditions

Run the read-only checks and give the user a table (OK / missing / needs you).

| Check | Command | If it fails |
|---|---|---|
| Tools | `aws --version; rosa version; oc version --client; jq --version` | user installs (`brew install awscli rosa-cli openshift-cli jq`) |
| AWS identity | `aws sts get-caller-identity` | **user:** configure credentials (`! aws configure sso` or `AWS_*` variables) |
| Red Hat login | `rosa whoami` | **user:** `! rosa login --use-auth-code` (needs a browser) |
| ROSA enabled on the AWS account | `rosa verify quota --region <r>` and its prerequisites message | **user:** enable ROSA in the AWS console, link the Red Hat account |
| IAM permissions | `rosa verify permissions` | **user:** attach the missing permissions (admin is simplest on a test account) |
| ELB service-linked role | `aws iam get-role --role-name AWSServiceRoleForElasticLoadBalancing` | `aws iam create-service-linked-role --aws-service-name elasticloadbalancing.amazonaws.com` (ask first) |
| Billing account for HCP | `rosa create cluster --help` shows `--billing-account` | **user:** link an AWS billing account to the ROSA subscription in the Red Hat console |
| Leftovers | `rosa list clusters; rosa list account-roles; rosa list oidc-config` | reuse matching account roles and OIDC config, otherwise ask |

Also ask for: cluster name, public or private cluster (default for a test: public), OpenShift version (default: the newest that
`rosa list versions --hosted-cp` offers and the GPU Operator supports).

## Phase 1: region

Needed in the region: (a) `g7e.12xlarge` offered in at least one AZ, (b) enough quota, (c) ROSA HCP support (`rosa list regions --hosted-cp`).

- Quota: **"Running On-Demand G and VT instances"**, code `L-DB2E81BA`, counted in **vCPUs**, default often 0. One `g7e.12xlarge` = 48 vCPU.
  With one GPU node running and the others at 0, 48 is enough (scale the old pool to 0 before scaling another to 1); ask for 96 for headroom.
  The ordinary workers use a different quota.
- Regions where g7e was announced (AWS, up to July 2026): us-east-1, us-east-2, us-west-2, eu-south-2 (Spain), eu-west-2 (London),
  eu-central-1 (Frankfurt), eu-north-1 (Stockholm), ap-northeast-1 (Tokyo), ap-northeast-2 (Seoul), ap-south-1 (Mumbai).
  This is a candidate list only: that the family is offered does not prove the `12xlarge` size is, and the list grows.
  The user is in Europe: Frankfurt, Stockholm, Spain and London are the natural picks.

```bash
for r in us-east-1 us-east-2 us-west-2 eu-south-2 eu-west-2 eu-central-1 eu-north-1 ap-northeast-1 ap-northeast-2 ap-south-1; do
  azs=$(aws ec2 describe-instance-type-offerings --region $r --location-type availability-zone \
        --filters Name=instance-type,Values=g7e.12xlarge --query 'InstanceTypeOfferings[].Location' --output text 2>/dev/null)
  quota=$(aws service-quotas get-service-quota --region $r --service-code ec2 --quota-code L-DB2E81BA \
        --query 'Quota.Value' --output text 2>/dev/null)
  echo "$r quota=${quota:-n/a} azs=[$azs]"
done
```

Choose: quota >= 48 and at least one AZ; more AZs is better (more chances for capacity). Present the table and a recommendation; the **user decides**.

If no region has quota: **user** requests an increase of `L-DB2E81BA` (Service Quotas console, in the target region). It can take hours or days; stop and wait.
Quota does not guarantee capacity: a launch can still fail with `InsufficientInstanceCapacity`, which is why Phase 3 prepares a pool in every AZ.

## Phase 2: cluster (ROSA with hosted control planes)

Use **HCP**, not classic: an HCP machine pool lives in exactly one subnet, so one AZ, which is what the per-AZ GPU pools need.

1. **Network.** A VPC with a private subnet (plus a public one for a public cluster) in **every AZ that offers the GPU type** and in the AZs for the
   default workers. `rosa create network --help` creates one from a template, or reuse a VPC. Subnets added after cluster creation need the tag
   `kubernetes.io/cluster/<infra-id>=shared`; private subnets carry `kubernetes.io/role/internal-elb`.
2. **Roles and OIDC** (reuse when they exist): `rosa create account-roles --hosted-cp --mode auto`, `rosa create oidc-config --mode auto`.
3. **Cluster:** `rosa create cluster --cluster-name <name> --sts --hosted-cp --region <r> --subnet-ids <ids> --oidc-config-id <id> --operator-roles-prefix <p> --billing-account <acct> --compute-machine-type m5.2xlarge --replicas 2`.
   HCP needs at least 2 workers in the default pool; Tekton and the listener run there, the GPU node is an addition.
   Not `m5.xlarge`: the shared sandbox of a requirements issue (3 CPU, 10 GiB) does not fit next to the cluster's own pods there (README section 6.9.2).
   For several requirements issues at a time add nodes in the zone that holds the sandbox volumes, for example
   `rosa create machinepool -c <name> --name workers-l --instance-type m5.2xlarge --replicas 2 --subnet <private subnet of that zone>`. Watch with `rosa logs install -c <name> --watch`.
4. **Admin:** `rosa create admin -c <name>` prints a one-time password; show it to the user, do not store it. Then `oc login <api-url> --username cluster-admin`.

Done when `rosa describe cluster -c <name>` says `ready` and `oc get nodes` works.

## Phase 3: GPU machine pools

1. AZs with the GPU type: the `azs` list from Phase 1 for the chosen region. Map each AZ to the cluster's private subnet there
   (`rosa describe cluster -c <name> -o json | jq '.aws.subnet_ids'`, then `aws ec2 describe-subnets` and filter by AZ and the `internal-elb` tag).
2. One pool per AZ, all `g7e.12xlarge`, tainted so that only GPU workloads land there (the manifests in `ai/` tolerate `nvidia.com/gpu:NoSchedule`):

   ```bash
   rosa create machinepool -c <name> --name gpu-<az> --instance-type g7e.12xlarge \
     --subnet <private-subnet-of-az> --replicas 0 --taints nvidia.com/gpu=:NoSchedule
   ```

   Exactly **one** pool gets `--replicas 1` (the first AZ is fine); all others 0. Pool names are limited in length: use short names like `gpu-1a`, not `gpu-eu-central-1a`. `--replicas 0` is accepted for a new pool.
   - Red Hat constraints: a pool belongs to one subnet, at most one pool per AZ, and taints on a pool need another untainted pool (the default pool is).
   - If `--replicas 0` is rejected for a new pool, create only the active pool now and the next ones on demand (only one is ever needed).
   - Consider a larger root disk (`--disk-size`, check `--help`): the vLLM images are big.
3. **Check the taint reached the node.** Known bug OCPBUGS-31540: labels and taints set via the ROSA CLI did not sync to HCP nodes.
   `oc describe node <gpu-node> | grep -i taint`. If missing: `oc adm taint nodes <node> nvidia.com/gpu=:NoSchedule`, and tell the user it will not survive node replacement.
4. **No capacity** (`rosa describe machinepool`, machine events show `InsufficientInstanceCapacity`): `rosa edit machinepool -c <name> gpu-<az> --replicas 0`,
   then `--replicas 1` on the next AZ's pool. Repeat; tell the user which AZ worked.

Done when one node of type `g7e.12xlarge` is `Ready`. Idle: set the active pool to `--replicas 0`.

## Phase 4: operators

Install with OLM `Subscription` objects. Do not assume channels; read them from the cluster:
`oc get packagemanifest <package> -n openshift-marketplace -o jsonpath='{.status.defaultChannel}'`.

| Operator | Package, catalog | Namespace | Custom resource |
|---|---|---|---|
| Node Feature Discovery | `nfd`, `redhat-operators` | `openshift-nfd` | `NodeFeatureDiscovery` (one) |
| NVIDIA GPU Operator | `gpu-operator-certified`, `certified-operators` | `nvidia-gpu-operator` | `ClusterPolicy` (one) |
| Red Hat OpenShift Pipelines | `openshift-pipelines-operator-rh`, `redhat-operators` | `openshift-operators` (global OperatorGroup exists) | none, the operator creates `TektonConfig` |

Order: NFD, then the GPU Operator; Pipelines is independent.

For NFD and the GPU Operator: `Namespace`, an `OperatorGroup` with `targetNamespaces: [<own namespace>]`, a `Subscription`
(`name`/`channel` from the package, `source` the catalog, `sourceNamespace: openshift-marketplace`, `installPlanApproval: Automatic`).
Wait for `oc get csv -n <ns>` to show `Succeeded`, then create the custom resource from the operator's own example so the defaults match its version:

```bash
oc get csv -n <ns> -o json | jq -c --arg k NodeFeatureDiscovery \
  '.items[].metadata.annotations["alm-examples"] | fromjson | .[] | select(.kind==$k)' | oc apply -f -    # or ClusterPolicy
```

GPU specifics: Blackwell needs a recent driver and, as far as I know, the **open kernel modules**: set `spec.driver.useOpenKernelModules: true` in the
`ClusterPolicy` before applying (verify this in the GPU Operator release notes; I have not confirmed it against a source).

Then `oc new-project ai` and `oc new-project agents`.

## Phase 4b: model weights (download them before the first model start)

Do **not** let vLLM download the weights itself. `RedHatAI/Qwen3.8-Flash-Next-NVFP4` is 186.5 GB (five safetensors files, the biggest 102 GB). What happened on 2026-12-04 in eu-central-1 when the model pod did it:

- vLLM fetches each file over one stream and prints no progress. The rate started at 30-40 MB/s, then fell to 1-3 MB/s with long stalls (streams stuck in `CLOSE-WAIT`). After 4 hours about 100 GB were on the volume, none of the files complete.
- The download does not resume. After a restart the client created new `*.incomplete` files next to the old ones (about 98 GB of dead files on the PVC) and started again.
- The startup probe (`failureThreshold: 240` x 15 s = 1 h) kills the container in the middle of the download, which is exactly such a restart. Raising it only postpones the kill.
- It was not the network. The NAT gateway showed no port allocation errors or drops, a single `curl` in the cluster got 16-26 MB/s, 8 parallel ranged streams 81 MB/s and 64 streams 475 MB/s in total. The library client with one stream per file was the bottleneck. Switching off Xet (`HF_HUB_DISABLE_XET=1`) gave a fast start and then the same collapse.

Download the weights with a Job that fetches ranges in parallel and retries each range on its own. `download-weights.py` (next to this file) splits every LFS file into 256 MB ranges, fetches them with 64 streams, restarts a stream that stalls or runs below 0.5 MB/s, records finished ranges next to the file (a restart resumes), checks the SHA-256 of each file and finally calls `snapshot_download`, which only fetches the small files and links the snapshot. The files land in the layout of the Hugging Face cache (`blobs/<sha256>`), so vLLM finds them without any setting.

```bash
oc apply -f ai/pvc-qwen38-flash-cache.yaml          # the Job and the model use the same volume; the secret hf-token must exist
oc create configmap hf-parallel-download -n ai --from-file=dl.py=install/download-weights.py

cat <<'EOF' | oc apply -n ai -f -
apiVersion: batch/v1
kind: Job
metadata:
  name: qwen38-flash-download
spec:
  backoffLimit: 20
  template:
    metadata:
      labels:
        app: qwen38-flash-download
    spec:
      restartPolicy: OnFailure
      nodeSelector:                              # the volume is in one AZ; the GPU node already has the 25 GB vLLM image
        topology.kubernetes.io/zone: <az-of-the-gpu-node>
        node-role.kubernetes.io/gpu: ""
      containers:
      - name: download
        image: registry.redhat.io/rhaii-preview/vllm-cuda-rhel9:v0.31.0    # same image as the model, it has huggingface_hub and httpx
        command: ["python3", "/scripts/dl.py"]
        env:
        - {name: HF_HOME, value: /cache/hf}
        - {name: HF_HUB_OFFLINE, value: "0"}     # the image sets it to 1
        - {name: HF_HUB_DISABLE_XET, value: "1"}
        - {name: HF_HUB_DISABLE_PROGRESS_BARS, value: "1"}
        - {name: STREAMS, value: "64"}
        - name: HUGGING_FACE_HUB_TOKEN
          valueFrom:
            secretKeyRef: {name: hf-token, key: token}
        resources:
          requests: {cpu: "4", memory: 8Gi}      # no GPU requested
        volumeMounts:
        - {name: cache, mountPath: /cache/hf, subPath: hf}
        - {name: scripts, mountPath: /scripts, readOnly: true}
        securityContext:
          allowPrivilegeEscalation: false
          capabilities: {drop: [ALL]}
          runAsNonRoot: true
          seccompProfile: {type: RuntimeDefault}
      volumes:
      - name: cache
        persistentVolumeClaim:
          claimName: qwen38-flash-cache
      - name: scripts
        configMap:
          name: hf-parallel-download
EOF

oc logs -f job/qwen38-flash-download -n ai       # lines "cache=<MB> <percent> rate=<MB/s>"; slow streams are retried silently, other errors show up as "retry ..." lines
```

Done when the log ends with `DONE .../snapshots/<commit>`. Then:

```bash
oc delete job qwen38-flash-download -n ai
oc scale deployment/qwen38-flash -n ai --replicas=1
```

The model pod mounts the **same PVC** (`qwen38-flash-cache`, `subPath: hf` at `/cache/hf`, `HF_HOME=/cache/hf`), finds all files in the cache and downloads nothing; the startup only loads the weights from the volume into the GPUs. The volume is `ReadWriteOnce`, so scale the model to 0 while the Job runs and delete the Job before scaling the model up.

Measured: 150-180 MB/s over the first half of the weights (88 GB in about 8 minutes). To resume after an interruption run the same Job again; finished ranges are kept. Delete any `*.incomplete` and `*.dl`/`*.done` files of an abandoned attempt only when you start over (a temporary pod that mounts the PVC does it; the layout is `hf/hub/models--RedHatAI--Qwen3.8-Flash-Next-NVFP4/blobs/`).

## Phase 5: verify and hand over

```bash
oc get nodes -l feature.node.kubernetes.io/pci-10de.present=true        # the GPU node is labeled by NFD
oc get clusterpolicy -o jsonpath='{.items[0].status.state}'              # ready
oc describe node <gpu-node> | grep -A2 'nvidia.com/gpu'                  # allocatable 2, taint present
oc get csv -A | grep -E 'nfd|gpu-operator|pipelines'                     # Succeeded
oc get clusterinterceptors                                               # github and cel
oc get sc                                                                # default class (the manifests use gp3-csi)
```

Then continue with the top-level `README.md` from section 2 (GitHub App) and 3 (secrets). The GitHub App, the webhook secret and the
Hugging Face token were collected and verified in the Intake; do not ask for them again. The model deployments in `ai/` ship with `replicas: 0`; download the weights first (Phase 4b), then scale up only one (each needs both GPUs). For the requirements agent apply the
objects listed in README section 6.9.

## Capacity: test it directly before building a cluster

The reliable way to find a working AZ is to launch one instance and terminate it at once; it takes seconds and a failed launch costs nothing.
Use a temporary VPC with one subnet per AZ that offers the type (no default VPC exists on these sandbox accounts), an Amazon Linux 2023 AMI from SSM
(`/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64`) and `aws ec2 run-instances --instance-type g7e.12xlarge --count 1 --subnet-id <s>
--instance-initiated-shutdown-behavior terminate`, then `terminate-instances`. A g7e instance needs about 4 minutes to leave `shutting-down`, so wait before
deleting the temporary subnet and VPC. Capacity changes by the minute: build the cluster right after a successful test.

## Capacity: quota is not capacity

On 2026-11-23 in eu-central-1 (quota 768, g7e.12xlarge offered in a and b) every launch failed with `Server.InsufficientInstanceCapacity` in both AZs
and the pool stayed at 0/1 with the message "Waiting for AWSMachine to report spec.providerID". Spot Placement Score is a cheap read-only hint for where
hardware is free, use it in Phase 1 and prefer the AZs with high scores (it is a proxy for Spot, not a guarantee for on-demand):

```bash
aws ec2 get-spot-placement-scores --instance-types g7e.12xlarge --target-capacity 1 --single-availability-zone \
  --region-names us-east-1 us-east-2 us-west-2 eu-north-1 ... --region us-east-1 \
  --query 'SpotPlacementScores[].[Region,AvailabilityZoneId,Score]' --output text
```

Map AZ ids to names per account with `aws ec2 describe-availability-zones --region <r>`. To see launch failures when a pool does not come up:
`aws cloudtrail lookup-events --lookup-attributes AttributeKey=EventName,AttributeValue=RunInstances` and look at `errorCode`.
The first real signal is the pool: if no node after about 5 minutes, check CloudTrail instead of waiting.

## When things go wrong

| Symptom | Likely cause and action |
|---|---|
| `rosa create cluster` complains about roles or OIDC | create or reuse account roles and an OIDC config (Phase 2.2) |
| Node never appears (pool stays 0/1), CloudTrail `InsufficientInstanceCapacity` | no g7e capacity in that AZ: switch pools (Phase 3.4) |
| Sandbox pod `default--eo...` in `openshell` stays `Pending` with `Insufficient cpu` | The workers are too small or full: add `m5.2xlarge` nodes in the zone of its volume (Phase 2, step 3) |
| Machine event about vCPU limit | GPU quota too low in the region: request an increase (Phase 1) |
| GPU node `Ready` but no `nvidia.com/gpu` | NFD label missing or the `ClusterPolicy` not ready: `oc get pods -n nvidia-gpu-operator`; check the driver pod logs (open kernel modules for Blackwell) |
| Model pod `Pending` | taint not on the node, or `nvidia.com/gpu` not allocatable, or both deployments scaled up (4 GPUs needed) |
| Pods cannot pull vLLM images | pull secret / access to `registry.redhat.io` |
| Model pod `Running 0/1` for a long time, the log stops after "Loading model" | vLLM is downloading the weights, slowly and without progress output; `oc exec ... -- du -sm /cache/hf` shows whether it grows. Scale to 0 and use Phase 4b |
| Model pod restarted once, the volume is full of `*.incomplete` files | the startup probe killed the container during the download and the client did not resume; clean the volume and use Phase 4b |
| The download Job logs `IncompleteSnapshotError ... OfflineModeIsEnabled` | the vLLM image sets `HF_HUB_OFFLINE=1`; set `HF_HUB_OFFLINE=0` in the Job |

## Phase 6: OpenShell

Runs the coding agent in a sandbox pod with a policy (egress allow list, read-only filesystem) instead of in the Tekton step pod. Not used by the pipelines yet.
Source: <https://docs.nvidia.com/openshell/kubernetes/openshift>. Check the chart values with `helm show values` before use.

Needs OpenShift 4.19 or later (Landlock in the node kernel; 5.0 nodes have 6.12) and a CNI that enforces `NetworkPolicy` (OVN-Kubernetes does).

1. **Agent Sandbox controller.** OLM package `agent-sandbox-operator`, catalog `redhat-operators`, channel `preview-0.9`. It supports only the AllNamespaces mode,
   so the `Subscription` goes to `openshift-operators` (the global OperatorGroup exists). Wait for the CSV `Succeeded`; it provides `sandboxes.agents.x-k8s.io`,
   which the chart checks for.
2. **Gateway.** `oc create ns openshell`, then:

   ```bash
   helm install openshell oci://quay.io/ai-openshell/charts/openshell --version 0.1.11 --namespace openshell \
     --set podSecurityContext.fsGroup=null --set securityContext.runAsUser=null
   oc -n openshell rollout status statefulset/openshell
   ```

   The chart defaults (fsGroup and runAsUser 1000) are outside the UID range of the namespace and the restricted-v2 SCC rejects them, hence the two `null` values.
   Sandbox pods take their UID from `openshift.io/sa.scc.uid-range`; no extra SCC or capability is needed. The service is `openshell.openshell.svc:8080`.
3. **CLI** on the laptop: the `install.sh` of the project also starts a local gateway as a Homebrew service. For a client only, take the release asset
   (`openshell-aarch64-apple-darwin.tar.gz` from `github.com/ai-openshell/openshell/releases`), verify it against `openshell-checksums-sha256.txt` and put `openshell` in `~/.local/bin`.
   Use the CLI version of the chart. Reach the gateway with `oc -n openshell port-forward svc/openshell 8080:8080` and `openshell gateway add`.
4. **Tekton.** The pipelines have no switch for this: `run-agent.sh` (in `agent-config`) starts a sandbox
   from `quay.io/pminkows/<agent>:latest` with the policy of the profile (`policy-default.yaml`, `policy-plan.yaml`, `policy-requirements.yaml`, `policy-verify.yaml` in the same ConfigMap),
   uploads the repository, `out/`, the issue files and the agent settings, runs the agent, downloads the files, the commits and `out/` back (never `.git`) and deletes the sandbox. The build of `verify` runs in a sandbox the same way.
   Prompts that mention `/workspace/...` are rewritten to `/sandbox/...`. The CLI is downloaded by the script (release asset, checked against the published checksums) unless the image has it.
   The steps reach the gateway at `openshell.openshell.svc.cluster.local:8080` with the client certificate of the chart, which has to be copied to the pipeline namespace once:

   ```bash
   oc -n openshell get secret openshell-client-tls -o json \
     | jq '{apiVersion,kind,type,metadata:{name:"openshell-client-tls",namespace:"agents"},data}' | oc apply -f -
   ```

   Every run uses the sandbox. The policies are tested on a sandbox; the model rule uses `allowed_ips: [172.30.0.0/16]` (the service network), without it the
   in-cluster name does not resolve in the sandbox.
5. **Things learned while testing:** the sandbox name is at most 19 characters; `sandbox upload` skips `.git` unless `--no-git-ignore`; upload of a directory to `/sandbox`
   gives `/sandbox/<dir>`, download of a directory puts its contents directly into the destination; files of a mounted ConfigMap are symlinks and are not uploaded, copy them with `cp -L` first;
   the JVM does not trust the CA that the sandbox proxy uses for inspected endpoints, so Maven Central is allowed with `tls: skip` (no method rules), while Node does (`NODE_EXTRA_CA_CERTS`), so the npm registry is allowed read-only with method rules; `gh issue comment` and `gh pr comment`
   use the GraphQL endpoint, so the plan policy allows `POST /graphql`; a rule on `/repos/o/r/**` does not match `/repos/o/r` itself.
6. **Not done:** the plan step still gets the GitHub token as a file in the sandbox (a provider with the credential would hide it from the agent); the gateway accepts the
   client certificate as transport security only, so any pod that can read the secret can use it (OIDC would fix that); the policies were not run against the real model, only against a stub service.

## Teardown (ask first, confirm the cluster name with the user)

1. Idle only: `rosa edit machinepool -c <name> gpu-<az> --replicas 0` (the control plane and 2 workers keep billing).
2. Delete: `rosa delete cluster -c <name>`, then `rosa delete operator-roles -c <name>` and `rosa delete oidc-provider -c <name>`;
   remove the VPC created for it and leftover EBS volumes (the model cache PVC).

## Run log

| Date | What happened |
|---|---|
| 2026-11-23 | Plan written. Preflight on the user's laptop: `aws`, `rosa`, `oc`, `jq` installed; no AWS credentials configured, `rosa` not logged in, nothing created. |
| 2026-11-23 | User supplied an IAM user key (account `105455903431`, user `open-environment-txhtv-admin`, alias `sandbox532-gpte`, a sandbox account). Keys were used only as env vars in commands, never written to a file. The user was already logged in to Red Hat (OCM org `1H1PQMDtwzAUsjPxgoWRjhSpNGD`). ELB service-linked role existed. No existing clusters. |
| 2026-11-23 | Phase 1: g7e.12xlarge offered and GPU quota (L-DB2E81BA) in us-east-1 quota 4 (too low), us-east-2 768 (AZ a,b,c), us-west-2 768 (a,b,c,d), eu-west-2 768 (a,c), **eu-central-1 768 (a,b)**, eu-north-1 64 (a,c), ap-northeast-1 64 (a,c), ap-northeast-2 768, ap-south-1 768; eu-south-2 is not enabled for the account. User chose **eu-central-1**. Default HCP version: 4.22.22. |
| 2026-11-23 | Created in the account (eu-central-1): account roles with prefix `ManagedOpenShift` (HCP Installer/Support/Worker), managed OIDC config `2u96pmu3hjt9hcrt5183cefqapo0a1i4`, OCM role `ManagedOpenShift-OCM-Role-11009103` (linked), CloudFormation stack `factory-test` = VPC `vpc-0392df00b8785402b` with private subnets `subnet-026385fa675cf0cb0` (1a) and `subnet-087b10fc7445ddd16` (1b), public `subnet-06a8762da23b94e6a` (1a) and `subnet-0cfb64f9eda41b121` (1b). The stack probably contains NAT gateways and a VPC endpoint that bill hourly even without a cluster. |
| 2026-11-23 | `rosa create cluster ... --billing-account 105455903431` failed: "billing account not linked to organization ... at the aws marketplace"; without the flag: "A billing account is required for Hosted Control Plane clusters". **Manual step for the user:** enable ROSA in the AWS console (Marketplace subscription) and link the AWS account to the Red Hat organization, then `rosa create cluster -i` should list the billing account. No cluster exists yet. When resuming, rerun the same `rosa create cluster` command: `--cluster-name factory-test --sts --hosted-cp --mode auto --region eu-central-1 --version 4.22.22 --subnet-ids <the four subnets> --oidc-config-id 2u96pmu3hjt9hcrt5183cefqapo0a1i4 --operator-roles-prefix factory-test --compute-machine-type m5.xlarge --replicas 2 --billing-account <id>`. |
| 2026-11-23/24 | **Account 1 (`105455903431`) abandoned:** ROSA could not be linked (AWS account already linked to another Red Hat organization). Its leftovers (account roles, OCM role, OIDC `2u96pmu3hjt9hcrt5183cefqapo0a1i4`, CloudFormation stack `factory-test` with VPC `vpc-0392df00b8785402b`) were **not** deleted. |
| 2026-11-24 | **Account 2 (`850995571480`, alias sandbox3945-gpte):** the org had a stale OCM-role link `juhou-OCM-Role-11009103` for this account (role missing in IAM); with the user's approval it was unlinked (`rosa unlink ocm-role`) and `ManagedOpenShift-OCM-Role-11009103` was created and linked. Created: account roles (prefix `ManagedOpenShift`), OIDC `2u9754j0i82gq99471h6k1n3lp55amnr`, VPC stack `factory-test` (2 AZ), cluster `factory-test` (HCP 4.22.22, 2x m5.xlarge, eu-central-1) which became ready in about 10 minutes. Operators installed (NFD stable, GPU Operator v26.7.3 with `kernelModuleType: auto`, Pipelines 1.24.3) and the CRs `nfd-instance` and `gpu-cluster-policy` created; namespaces `ai` and `agents` created. Pools `gpu-1a` and `gpu-1b` (g7e.12xlarge, taint nvidia.com/gpu) were created. **No GPU node ever started: InsufficientInstanceCapacity in eu-central-1a and eu-central-1b.** Per the user's instruction the cluster and the VPC stack were deleted (the stack failed once on an orphan security group `...-vpce-private-router` left by ROSA; deleting it by hand fixed it). The rosa login expired after about 7 hours; `rosa` needs `! rosa login --use-auth-code` again for long sessions. Left in account 2: account roles, OCM role, operator roles `factory-test-*`, OIDC `2u9754j0i82gq99471h6k1n3lp55amnr` (all free, reusable). |
| 2026-11-24 | Account 2, spot placement scores for g7e.12xlarge (higher is better): **us-east-2c 9** (use2-az3), us-west-2c 3, eu-north-1a 3, others 1 (eu-central-1, ap-south-1 returned no score). GPU quota (L-DB2E81BA) on account 2: 768 in us-east-1, us-west-2, eu-west-2, eu-central-1, ap-northeast-2, ap-south-1; 64 in us-east-2, eu-north-1, ap-northeast-1 (enough for one node, 48 vCPU). |
| 2026-11-24 | **us-west-2 attempt (account 2):** network template allows at most 3 AZ (`AvailabilityZoneCount` <= 3), so subnets exist in a, b, c only (d would need a manually added tagged subnet). With 3 private subnets HCP needs `--replicas` multiple of 3. Cluster `factory-test` (HCP 4.22.22, 3x m5.xlarge) ready in about 9 minutes, operators and CRs installed as before, pools `gpu-a/b/c` created. **InsufficientInstanceCapacity again in a, b and c** (the AWS hint "try the other AZs" is unreliable). The cluster was kept for the user to inspect; API `https://api.factory-test.ggr7.p3.openshiftapps.com:443`, user `cluster-admin`. Reusable in account 2: account roles, OCM role, OIDC `2u9754j0i82gq99471h6k1n3lp55amnr`, operator roles `factory-test-*`. |
| 2026-11-24 | **Capacity test (run-instances in each AZ):** us-west-2 a, b, c, d and us-east-2 a, b: InsufficientInstanceCapacity; **us-east-2c: launched**. Matches the Spot Placement Score (use2-az3 = 9). |
| 2026-11-24 | **Success:** cluster `factory-east` in **us-east-2** (HCP 4.22.22, 3x m5.xlarge, subnets a, b, c; network stack `factory-east` with VPC `vpc-080c53e329a0a4fe4`; operator roles prefix `factory-east`; OIDC `2u9754j0i82gq99471h6k1n3lp55amnr`). Pools `gpu-a`, `gpu-b` (0) and `gpu-c` (1). The GPU node (g7e.12xlarge, us-east-2c) joined within ~5 minutes of the pool creation, with the `nvidia.com/gpu:NoSchedule` taint (no taint sync bug this time). NFD, GPU Operator v26.7.3 and Pipelines 1.24.3 installed; `ClusterPolicy` ready and the node shows `nvidia.com/gpu: 2` (the driver pod needed several minutes); interceptors `github` and `cel` present; default StorageClass `gp3-csi`; namespaces `ai` and `agents` exist. API `https://api.factory-east.b0ur.p3.openshiftapps.com:443`, user `cluster-admin`. GPU quota in us-east-2 is 64 vCPU: enough for exactly one node. |
| 2026-11-24 | Deleted the failed us-west-2 cluster `factory-test` and its VPC stack (the orphan security group `...-vpce-private-router` had to be removed first, again). us-west-2, eu-central-1: no VPCs, NAT gateways or volumes left. Operator roles `factory-test-*` still exist in account 2 (free). |
| 2026-11-24 | **Factory deployed on `factory-east`** from `master` (top-level README order). Secrets created with `oc create secret` (`github-app` from the user's app id, installation id and the key file in the showcase repo, `github-webhook-secret`, `hf-token`). The user changed the GitHub App webhook URL to the new Route (`https://new-issue-agents.apps.rosa.factory-east.b0ur.p3.openshiftapps.com`); the webhook secret they chose is very short and weak (the value is deliberately not recorded here; it should be replaced with a random one). **Gap found:** the EventListener crash-looped with "cannot list ClusterInterceptor" because the README only binds `tekton-triggers-eventlistener-roles`; newer Tekton Triggers also need a ClusterRoleBinding to `tekton-triggers-eventlistener-clusterroles` (added as `tekton/clusterrolebinding-issue-agent-listener.yaml`, not yet in README or committed). After that the EventListener was Ready. Model `qwen38-flash` scaled to 1: the image pull took ~7 minutes, weights ~178 GB on the PVC, both GPUs used (~88 of 98 GB each), the API answers (reasoning model: small `max_tokens` returns empty content). No real GitHub event has been sent yet. |
| 2026-12-03 | **Cluster `factory-north` in eu-north-1** (HCP 5.0.1, 3x m5.xlarge, network stack `factory-north`, pool `gpu-1c`). `factory-east` (us-east-2) could never get a second g7e.12xlarge and the whole of us-east-2, eu-central-1 had `InsufficientInstanceCapacity` (also for `create-capacity-reservation`); a capacity reservation (`create-capacity-reservation`, open, 1x g7e.12xlarge) held in eu-north-1c, the node launched on it, then the reservation was cancelled (the running instance stays). A first `rosa create cluster` ended in `OCM5003` (AWS client for provisioning, IAM propagation after the new roles): deleting and recreating the empty cluster on the same network, OIDC config and roles worked. |
| 2026-12-03 | OpenShell (Phase 6): Agent Sandbox operator 0.9.0 and chart 0.1.11 installed on `factory-north`, gateway pod running. Sandboxes start (kernel 6.12, restricted-v2 SCC). **GPU Operator:** the driver pod crash-loops on 5.0.1 (RHCOS 10.2, kernel 6.12): `modprobe -a i2c_core ...` in the driver container fails with "Module i2c_core not found" although `i2c-core` is built into the kernel, so `ClusterPolicy` stays `notReady` and no `nvidia.com/gpu`; worked on 4.22 (RHEL 9.8) before. Not resolved. |
| 2026-12-03 | OpenShell and Tekton: policies and `run-agent.sh` tested with a stub service in place of the model, also from a pod in `agents` (gateway over mTLS, sandbox, upload, agent, download). `agent-config` and the secret `openshell-client-tls` applied in `agents` on `factory-north`; the rest of the factory is not deployed there. |
| 2026-12-04 | **Cluster `rosa-gpu-eu` in eu-central-1** (account 2, HCP 4.22.22, network stack `rosa-gpu` with VPC `vpc-05bc273782b93cca1`, managed OIDC `2ug21i9aos8lhj57efvs7r50nir05sna`, operator roles prefix `rosa-gpu-eu`). g7e.12xlarge was offered in 1a and 1b (quota 768); an **open capacity reservation** (`create-capacity-reservation`, 1x, no end date) in eu-central-1a succeeded on the first try and the GPU node (pool `gpu`, subnet in 1a, not tainted) launched on it within minutes, so the reservation is fully used and costs nothing extra while the node runs. Default pool 2x m5.xlarge plus pool `workers-2` for the third worker (the default HCP pool scales in multiples of the AZ count). NFD, GPU Operator v26.7.3 (`nvidia.com/gpu: 2`), Pipelines 1.24.4 (`coschedule` disabled), Agent Sandbox 0.9.0 and the OpenShell gateway (chart 0.1.11, `openshell-client-tls` copied to `agents`) installed; the factory and the requirements CronJob deployed from `master`. The plan above was read only after the operators were done: Pipelines, the namespaces and OpenShell were installed late, and the GPU pool has no `nvidia.com/gpu` taint (the manifests tolerate it but do not need it). |
| 2026-12-04 | **Weights download (Phase 4b).** The model pod needed 4+ hours for 100 GB without finishing and lost everything on each restart (see Phase 4b). Fixed by a Job with `download-weights.py` (64 range streams, 150-180 MB/s). The live deployment was patched during the troubleshooting (`startupProbe.failureThreshold` 1000, `HF_HUB_DISABLE_XET` added and removed again); the manifests in `ai/` were not changed. |
| 2026-12-04 | First real run (issue #91 of the showcase repository, started by the webhook) ran **without** the sandbox: the pipelines defaulted to `sandbox=none` and the TriggerTemplates do not pass the parameter, so every event from GitHub got `none`. The default was changed to `openshell` in the four pipelines and in `verify-build`; the requirements CronJob also gets the sandbox now, because it does not pass the parameter either. |
| 2026-12-04 | Second real run (issue #93): the `plan` step ran in a sandbox with the real model (12 min) and posted the plan; the `agent` step failed at once with `Gateway 'factory' already exists`, because `run-agent.sh` registered the gateway on every call and both steps of a pod share `$HOME`. Fixed (an existing gateway is accepted). Also seen in the sandbox log: OpenCode tries to download `ripgrep` from github.com and the policy blocks it, so `Glob`/`Grep` fail and the agent falls back to `bash` (not fixed; options: ship `rg` from the step, put it in the image, or allow the release URL). Decision: the agent **always** runs in an OpenShell sandbox. The `none` branch of `run-agent.sh` and the `sandbox` parameter of the four pipelines and of `verify-build` were removed; the only place left that starts the agent is `openshell sandbox exec` inside the sandbox. |

## Sources

- [G7e announcement (AWS blog)](https://aws.amazon.com/blogs/aws/announcing-amazon-ec2-g7e-instances-accelerated-by-nvidia-rtx-pro-6000-blackwell-server-edition-gpus) and [additional regions, July 2026](https://aws.amazon.com/about-aws/whats-new/2026/07/amazon-g7e-additional-regions/)
- [EC2 instance type quotas](https://docs.aws.amazon.com/ec2/latest/instancetypes/ec2-instance-quotas.html)
- [ROSA: managing compute nodes using machine pools](https://docs.redhat.com/en/documentation/red_hat_openshift_service_on_aws/4/html/cluster_administration/manage-nodes-using-machine-pools)
- [OCPBUGS-31540: machine pool labels and taints not synced on HCP](https://issues.redhat.com/browse/OCPBUGS-31540)
