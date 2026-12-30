# AI Software Factory on Kubernetes / OpenShift

A self-hosted "software factory" that turns GitHub issues and comments into pull requests.
GitHub events are received by Tekton Triggers, executed as Tekton pipelines, and handled by a
coding agent ([OpenCode](https://opencode.ai)) that talks to an open model served by
[vLLM](https://docs.vllm.ai) on GPU nodes in the same cluster. Nothing leaves the cluster except
the calls to GitHub. The agent always runs in a sandbox of its own: an
[OpenShell](https://docs.nvidia.com/openshell) sandbox pod, created through the OpenShift Agent Sandbox
operator, with a policy that lists the only hosts it may reach (section 6.10).

![AI Software Factory overview](docs/images/factory-overview.svg)
*The factory at a glance: two ways in (a GitHub event, or the hourly scan of `requirements` issues), Tekton on OpenShift, the coding agent (in an OpenShell sandbox that the OpenShell gateway and the Agent Sandbox operator create), the model on vLLM, the pull request with human approval, and the loop back: a merged pull request closes its task issue and the next scan releases the tasks that were waiting.*

```
GitHub (issue, comment, review)
   │  webhook
   ▼
OpenShift Route ──► EventListener (Tekton Triggers)
                      ├─ github interceptor  (HMAC signature check)
                      └─ cel interceptor     (who / what / which event is allowed)
                         │
                TriggerBinding ─► TriggerTemplate ─► PipelineRun
                                                        │
              ┌─────────────────────────────────────────┘
              ▼
   print-event ─► fetch-skills ─► prepare ─► plan ─► agent ─► verify ─► publish
                      │              │        │       │         │          │
                 OCI artifact     clone +   plan as  OpenCode   build,     commit, push,
                 (skills, agents) branch    comment  + vLLM     test, fix   PR, reply
                                                      (Qwen)
```

## What it does

| Pipeline | Triggered by | What happens |
|---|---|---|
| `issue-agent` | a new issue (`issues` / `opened`) | Posts a checklist plan as an issue comment, implements the issue on a new branch, opens a pull request, enables auto-merge and replies with a summary. |
| `issue-comment-agent` | an issue comment starting with `@ai` | Treats the comment as an instruction. A question gets an answer; a change request gets a plan, a branch and a pull request. |
| `pr-comment-agent` | a pull request review or review comment | Reads the whole PR conversation, pushes the requested change to the PR branch (or answers a question) and replies on the PR. |
| `requirements-agent` | the hourly `requirements-scan` CronJob, for open issues labeled `requirements` | Compares the requirements with the code and creates the task issues in dependency order, at most 3 open at a time (section 6.9). Each task issue then runs through `issue-agent`. |

The `agent` parameter of every pipeline chooses the coding agent: `opencode` (the default) or
`claude-code`; both talk to the same local model. The agent always runs in an OpenShell sandbox with the network policy of its step
(section 6.10); there is no setting that runs it in the step container.

Every trigger only accepts events from users whose `author_association` is `OWNER`, `MEMBER` or
`COLLABORATOR`. New issues are also accepted from the GitHub App itself (the task issues that the
requirements agent creates), and are skipped when labeled `manual` or `requirements`. Comment and review
triggers ignore bots. Forks and closed issues or pull requests are skipped, so an issue opened by a
stranger on a public repository does nothing.

## Why these technologies

| Technology | Why |
|---|---|
| **Kubernetes / OpenShift** | One platform for everything: pipelines, agents and models. Each agent run is an isolated pod, so many agents run in parallel and the scheduler places them. GPU nodes, secrets, RBAC and network policies come built in. |
| **Tekton** | Kubernetes-native CI. Tekton Triggers turn a GitHub webhook straight into a `PipelineRun`, with signature checks and CEL filters. Every run is a recorded object that can be retried, logged and timed. |
| **vLLM** | High-throughput inference with continuous batching, so parallel agents share one GPU deployment. It serves an OpenAI-compatible API, supports tool calling and tensor parallelism, and runs open models in the cluster. |
| **Open model (Qwen)** | Code and issue text never leave the cluster, there is no per-token cost, and you can swap the model by changing one config entry. |
| **OpenCode** | Open-source coding agent that works with any OpenAI-compatible endpoint, so it does not tie the factory to a single model vendor. Permissions are declared in a config file. |
| **Agent Sandbox and OpenShell** | Optional. Agent Sandbox is the Kubernetes API (`Sandbox`) for isolated, singleton workloads. OpenShell uses it to start one sandbox pod per agent run, with a declarative policy for the network, the file system and the process. Without the policy the agent could reach any host from its pod; with it, only the model, the package repositories and (for the plan step) the comment endpoints of one repository. The deny rules in the agent config only match command prefixes, the sandbox policy is enforced on the connection. |
| **GitHub App** | Short-lived installation tokens instead of personal access tokens, with fine-grained permissions and its own bot identity. |
| **OCI artifact for skills** | Skills and subagents are versioned and pulled from the same registry as images, with no extra infrastructure. |

## Showcase

The approach described here is in use in a sample application repository:
[piomin/ai-software-factory-showcase](https://github.com/piomin/ai-software-factory-showcase).
The GitHub App from this guide is installed there, and the repository has an `AGENTS.md` with the
rules the agent follows. Browse its closed issues and merged pull requests to see the factory at
work: the plan comment on a new issue, the pull request opened by the bot, the human approval and
the auto-merge. The GitHub screenshots in this README come from that repository.

## Event flows

Each diagram follows one event from GitHub through the OpenShift cluster (Route, EventListener,
PipelineRun in the `agents` namespace) to the model on vLLM (`ai` namespace) and back to GitHub.
The numbers show the order of the main interactions. The orange-framed steps (`plan`, `agent`) are
where the coding agent runs: OpenCode, which the pipelines use, or the optional Claude Code image.
Quay.io only serves the skills artifact. The OpenCode and Claude Code icons are simplified
drawings, not the official logos.

### Scenario 1: new issue

![Scenario 1: new issue](docs/diagrams/new-issue.svg)

### Scenario 2: comment on an issue

![Scenario 2: comment on an issue](docs/diagrams/issue-comment.svg)

### Scenario 3: review of a pull request

![Scenario 3: review of a pull request](docs/diagrams/pr-review.svg)

## Repository layout

```
.
├── agents/                              the agent: images and shared configuration
│   ├── Dockerfile.opencode              reference Dockerfile of the agent image (the pipelines pull it from Quay)
│   ├── Dockerfile                       same tooling with Claude Code (optional, not used by the pipelines)
│   ├── configmap-agent-config.yaml      OpenCode and Claude Code settings (model, permissions), run-agent.sh, openshell-lib.sh, OpenShell policies, the GitHub App token script and the requirements helpers
│   └── skills/                          skills delivered as a ConfigMap (requirements-breakdown), built with `oc apply -k agents/skills`
├── tekton/                              pipelines and everything that triggers them
│   ├── pipeline-*.yaml                  the three Tekton pipelines
│   ├── triggerbinding-*.yaml            map webhook payloads to pipeline parameters
│   ├── triggertemplate-*.yaml           create the PipelineRuns
│   ├── eventlistener-new-issue.yaml     the single EventListener with four triggers and their filters
│   ├── task-*.yaml                      shared tasks: fetch-skills, verify-build, report-failure, create-issues
│   ├── pipeline-requirements-agent.yaml, cronjob-requirements-scan.yaml, role/rolebinding/serviceaccount-requirements-scheduler.yaml
│   │                                    the requirements agent and the CronJob that starts it (section 6.9)
│   ├── pipeline-pr-conflict-agent.yaml, pipeline-pr-conflict-scan.yaml, task-check-pr-conflicts.yaml, triggerbinding-pr-merged/pr-changed.yaml, triggertemplate-pr-conflict-scan.yaml, role/rolebinding/serviceaccount-pr-conflict-scheduler.yaml
│   │                                    detection and resolution of merge conflicts in pull requests (section 6.11)
│   ├── cronjob-agent-retry.yaml, role/rolebinding/serviceaccount-agent-retry.yaml
│   │                                    the CronJob that retries failed agent runs (section 6.9.1)
│   ├── resourcequota-agents.yaml        optional cap on parallel runs
│   ├── route-new-issue.yaml             public HTTPS endpoint for the GitHub webhook
│   └── serviceaccount-*.yaml, rolebinding-*.yaml   service account and RBAC for the EventListener
├── secrets/                             secret skeletons with placeholders only (never commit real values)
│   └── secret-github-app.yaml, secret-github-webhook-secret.yaml, secret-hf-token.yaml, ...
├── ai/                                  the model: cache volume, Deployment and Service for qwen38-flash and qwen3-coder
├── install/README.md                    plan and run log for building a test cluster (ROSA, GPU node, operators, OpenShell), starts with the Intake
├── .claude/skills/install-factory/      the `/install-factory` command of Claude Code, which runs install/README.md
├── CLAUDE.md                            tells Claude Code to follow install/README.md for any install
└── docs/
    ├── diagrams/                        SVG diagrams of the three event flows
    └── images/                          screenshots used in this README
```

Namespaces used: `ai` for models and `agents` for pipelines and triggers.

## Quick install with Claude Code

The repository ships a command for [Claude Code](https://claude.com/claude-code) that installs the whole factory for you:

```bash
git clone https://github.com/piomin/ai-software-factory.git
cd ai-software-factory
claude
```

Then type `/install-factory` in the Claude Code prompt. Claude follows `install/README.md` and starts with the **Intake**:

1. it checks whether you have a cluster and whether it is ready (`oc`, read-only), or whether it should create a ROSA cluster for you;
2. it asks for what it needs: the GitHub App (App ID, Installation ID and the private key file, or a GitHub token so that it creates the app with you),
   the repository, a Hugging Face token for the model weights, the coding agent, the images and the model;
3. it verifies what you gave it (read-only);
4. it shows a summary with the phases it will run and the costs, and **waits for your yes**. Nothing is created or changed before that.

Have the `oc` login (or the AWS access for a new ROSA cluster), the GitHub details and the Hugging Face token at hand. The rest of this README is the reference
for what the command does, step by step.

## 1. Prerequisites

### 1.1 Cluster and GPU nodes

- An OpenShift cluster (the setup was built on ROSA) with permissions to install operators.
- At least one GPU machine pool. Each model deployment in `ai/` requests **2 GPUs**
  (`--tensor-parallel-size=2`), 180 GiB of memory and a 300 GiB cache volume. Both deployments
  ship with `replicas: 0`; run only one at a time unless you have 4 GPUs.
- The model manifests tolerate the `nvidia.com/gpu:NoSchedule` taint. If you taint your GPU nodes
  differently, change the `tolerations` in `ai/`.
- The checkpoints are NVFP4 quantized. Check the vLLM release notes for the GPU generation you
  use, because FP4 kernels are primarily aimed at Blackwell GPUs.
- A default `StorageClass` that supports `ReadWriteOnce` (the manifests use `gp3-csi`).
- Access to `registry.redhat.io` for the vLLM images (the cluster pull secret normally covers it).

### 1.2 Operators

Install from OperatorHub, in this order:

1. **Node Feature Discovery Operator**. After installing, create a `NodeFeatureDiscovery`
   instance (the defaults are fine). It labels nodes that have NVIDIA hardware.
2. **NVIDIA GPU Operator**. After installing, create the default `ClusterPolicy`. It installs
   the driver, container toolkit and device plugin on GPU nodes.
3. **Red Hat OpenShift Pipelines** (Tekton Pipelines and Tekton Triggers). It provides the
   `github` and `cel` cluster interceptors and the `pipeline` service account.

The pipelines always run the agent in an OpenShell sandbox (section 6.10), so also install, after the three above:

4. **Agent Sandbox operator**. It provides the `Sandbox` API that OpenShell uses to start the sandbox pods.
5. The **OpenShell gateway**, with Helm (section 6.10).
6. 

![Installed operators in the OpenShift console](docs/images/operators-installed.png)
*Installed Operators: Node Feature Discovery, NVIDIA GPU Operator, Red Hat OpenShift Pipelines and Red Hat build of Agent Sandbox (the Deployment Validation Operator comes with ROSA).*

Verify:

```bash
# GPU nodes are discovered and advertise GPUs
oc get nodes -l feature.node.kubernetes.io/pci-10de.present=true
oc describe node <gpu-node> | grep -A2 'nvidia.com/gpu'

# Tekton is running
oc get pods -n openshift-pipelines
oc get clusterinterceptors
```

![GPU node advertising nvidia.com/gpu](docs/images/gpu-nodes.png)
*A GPU node with the `nvidia.com/gpu` resource in its capacity and allocatable lists.*

**Tekton setting for current OpenShift Pipelines (1.24 and newer).** The pipelines in this repository
give one task two volumes (`skills` and `work`). By default Tekton schedules such pods with an affinity
assistant that refuses more than one volume per task: the run fails with
`TaskRunValidationFailed: more than one PersistentVolumeClaim is bound`. Turn the affinity assistant off
(a cluster-wide setting of the Tekton operator; each task then waits for its volume to move between pods,
usually well under a minute):

```bash
oc patch tektonconfig config --type merge -p '{"spec":{"pipeline":{"coschedule":"disabled"}}}'
oc get cm feature-flags -n openshift-pipelines -o jsonpath='{.data.coschedule}{"\n"}'   # disabled
```

### 1.3 Local tools

`oc`, optionally `tkn` and `gh`. `podman` and `oras` are only needed if you build your own agent
image or publish your own skills artifact (section 4).

### 1.4 Namespaces

```bash
oc new-project ai
oc new-project agents
```

## 2. GitHub

### 2.1 Create the GitHub App

Create a GitHub App (Settings, Developer settings, GitHub Apps) with:

- **Repository permissions**: Contents *read and write*, Pull requests *read and write*,
  Issues *read and write*, Metadata *read-only*.
- **Subscribe to events**: Issues, Issue comment, Pull request, Pull request review, Pull request review comment.
  (Pull request is only used by the merge conflict agent, section 6.11.)
- **Webhook**: leave it for later (section 7); you need the route host first. Set a webhook secret
  now (you will store it as `github-webhook-secret`).

![GitHub App repository permissions](docs/images/github-app-permissions.png)
*Repository permissions of the GitHub App: Contents, Pull requests and Issues set to read and write.*

![GitHub App event subscriptions](docs/images/github-app-events.png)
*Events the app subscribes to: Issues, Issue comment, Pull request review and Pull request review comment. Also tick Pull request for the merge conflict agent (section 6.11); the screenshot was taken before that.*

The app acts as its own bot user. The pipelines authenticate as the app by minting short-lived
installation tokens, so no personal access token is needed.

### 2.2 Install the app and collect identifiers

1. Install the app on the repository (or repositories) the factory should work on.
2. Collect:
   - **App ID**: shown on the app's settings page.
   - **Installation ID**: the number at the end of
     `https://github.com/settings/installations/<ID>` after you open the installation.
   - **Private key**: generate one on the app's settings page and keep the `.pem` file.

![GitHub App settings page](docs/images/github-app-installation.png)
*The app's settings page: the App ID is shown under About.*

### 2.3 Repository settings

- Enable **Allow auto-merge** in the repository settings. The pipelines call
  `gh pr merge --auto`. Auto-merge only waits for something if branch protection requires
  reviews or checks, so configure branch protection on the default branch. Without it a pull
  request is merged right away.
- Enable **Automatically delete head branches**, so the branch of every agent pull request is removed once it is
  merged. The pipelines cannot do it themselves: with `gh pr merge --auto` the merge happens later on GitHub's
  side, where `--delete-branch` has no effect. (`gh api -X PATCH repos/<owner>/<repo> -F delete_branch_on_merge=true`)

![Branch protection and auto-merge settings](docs/images/github-branch-protection.png)
*Repository settings: Allow auto-merge enabled and a branch protection rule requiring a review and status checks.*

- Put an `AGENTS.md` in each target repository. The agent follows it. Typical content:
  coding conventions, "do not edit `target/`", how to build and test the project, and an instruction
  to run the tests and report the result honestly. Nothing verifies the code after the agent
  finishes, so these rules are the quality gate.

### 2.4 Commit identity

The pipelines set the commit author to `ai-software-factory-agent[bot]` with an email like
`5642464+ai-software-factory-agent[bot]@users.noreply.github.com`. Replace the name and the
number in the `GIT_AUTHOR_*` and `GIT_COMMITTER_*` variables of the `publish` steps with your
app's slug and bot user id:

```bash
gh api "/users/<app-slug>%5Bbot%5D" --jq .id
```

## 3. Secrets on OpenShift

The `secrets/` directory holds secret **skeletons** with placeholders only. Never commit real
values: fill in a local copy (or use `oc create secret` instead) and apply it.

**GitHub App credentials** (`secrets/secret-github-app.yaml`). They are used to mint short-lived
installation tokens. Keep the private key as a multi-line block:

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: github-app
  namespace: agents
type: Opaque
stringData:
  app-id: "<APP_ID>"
  installation-id: "<INSTALLATION_ID>"
  private-key.pem: |
    -----BEGIN RSA PRIVATE KEY-----
    <PRIVATE_KEY_BODY>
    -----END RSA PRIVATE KEY-----
```

```bash
oc apply -f secrets/secret-github-app.yaml
```

**Webhook secret** (`secrets/secret-github-webhook-secret.yaml`). The same value must be set as the
webhook secret in the GitHub App. The EventListener uses it to verify every delivery:

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: github-webhook-secret
  namespace: agents
type: Opaque
stringData:
  secret: "<WEBHOOK_SECRET>"
```

```bash
oc apply -f secrets/secret-github-webhook-secret.yaml
```

**Hugging Face token** (`secrets/secret-hf-token.yaml`). The model deployment uses it to download
the weights:

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: hf-token
  namespace: ai
type: Opaque
stringData:
  token: "<HF_TOKEN>"
```

```bash
oc apply -f secrets/secret-hf-token.yaml
```

The same secrets can be created without a file, for example:

```bash
oc create secret generic github-app -n agents \
  --from-literal=app-id=<APP_ID> \
  --from-literal=installation-id=<INSTALLATION_ID> \
  --from-file=private-key.pem=./<app-private-key>.pem
```

`secrets/secret-claude-github-secrets.yaml` (`ANTHROPIC_API_KEY`, `GH_TOKEN`) is only needed if you
run a Claude Code based variant. The OpenCode pipelines do not use it.

The default agent image and skills artifact are pulled from `quay.io/pminkows`. If you host your
own copies in private Quay repositories, create an image pull secret and link it:

```bash
oc create secret docker-registry quay-pull -n agents \
  --docker-server=quay.io --docker-username=<user> --docker-password=<token>
oc secrets link pipeline quay-pull --for=pull -n agents
```

## 4. Container images and skills

### 4.1 Agent image

The pipelines pull a ready-made agent image from Quay, `quay.io/pminkows/opencode:latest`, so you
do not have to build anything to follow this guide. It runs in the `prepare`, `plan`, `agent` and
`publish` steps. `agents/Dockerfile.opencode` is included for reference, to show what the image
contains: OpenCode, the GitHub CLI, a JDK, Maven, `skaffold` and `kubectl`.

```dockerfile
FROM registry.access.redhat.com/ubi9/nodejs-22

USER 0

RUN dnf install -y git jq tar gzip \
    && dnf clean all

RUN npm install -g opencode-ai

# GitHub CLI
ARG GH_VERSION=2.83.2
RUN curl -fsSL \
    "https://github.com/cli/cli/releases/download/v${GH_VERSION}/gh_${GH_VERSION}_linux_amd64.tar.gz" \
    -o /tmp/gh.tar.gz \
    && tar -xzf /tmp/gh.tar.gz -C /tmp \
    && cp /tmp/gh_${GH_VERSION}_linux_amd64/bin/gh /usr/local/bin/gh \
    && rm -rf /tmp/gh*

# Skaffold (build and deploy an application to Kubernetes)
ARG SKAFFOLD_VERSION=2.25.0
RUN curl -fsSL \
    "https://storage.googleapis.com/skaffold/releases/v${SKAFFOLD_VERSION}/skaffold-linux-amd64" \
    -o /usr/local/bin/skaffold \
    && chmod +x /usr/local/bin/skaffold

# kubectl (used by skaffold when it deploys)
ARG KUBECTL_VERSION=1.37.2
RUN curl -fsSL \
    "https://dl.k8s.io/release/v${KUBECTL_VERSION}/bin/linux/amd64/kubectl" \
    -o /usr/local/bin/kubectl \
    && chmod +x /usr/local/bin/kubectl

# OpenJDK 25 (Eclipse Temurin)
RUN mkdir -p /opt/java \
    && curl -fsSL \
    "https://api.adoptium.net/v3/binary/latest/25/ga/linux/x64/jdk/hotspot/normal/eclipse" \
    | tar -xz -C /opt/java --strip-components=1
ENV JAVA_HOME=/opt/java

# Maven
ARG MAVEN_VERSION=3.9.11
RUN mkdir -p /opt/maven \
    && curl -fsSL \
    "https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/${MAVEN_VERSION}/apache-maven-${MAVEN_VERSION}-bin.tar.gz" \
    | tar -xz -C /opt/maven --strip-components=1
ENV MAVEN_HOME=/opt/maven
ENV PATH="${JAVA_HOME}/bin:${MAVEN_HOME}/bin:${PATH}"

USER 1001
```

`agents/Dockerfile` is a variant with Claude Code (`npm install -g @anthropic-ai/claude-code`)
instead of OpenCode, and without the JDK and Maven. It is optional and not used by the pipelines.

**Only if you need a different configuration** (another JDK, extra CLIs, another toolchain), adapt
the Dockerfile, build and push your own image, and point the pipelines at it:

```bash
podman build -f agents/Dockerfile.opencode -t quay.io/<org>/opencode:<tag> agents/
podman push quay.io/<org>/opencode:<tag>
sed -i 's#quay.io/pminkows/opencode:latest#quay.io/<org>/opencode:<tag>#g' tekton/pipeline-*.yaml
```

`skaffold` and `kubectl` are in the image so that an agent can deploy an application to
Kubernetes. They do nothing by default: the agent pods have no kubeconfig or RBAC. Granting that
is a separate and security-sensitive step, and `skaffold` also needs a builder (Jib, buildpacks
or Kaniko) and a registry to push to.

### 4.2 Skills artifact

Skills and subagents are distributed as an OCI artifact: one `tar.gz` with `skills/` and
`agents/` directories in OpenCode format. The `fetch-skills` task pulls it with `oras`, unpacks it
to `/skills/<agent>`, and the `prepare` step copies it to the directory the agent reads:
`~/.config/opencode` for `agent=opencode` (the default) and `~/.claude` for `agent=claude-code`.

The pipelines pull `quay.io/pminkows/claude-ai-spring-boot:1.3.2` by default (the
`skills-artifact` parameter), so there is nothing to publish to get started.

**Only if you want your own skills**, publish them as an artifact and set the `skills-artifact`
parameter of the pipelines to it:

```bash
tar -czf skills.tar.gz skills agents
oras push quay.io/<org>/<skills-repo>:<version> skills.tar.gz
```

## 5. The AI model (vLLM)

The manifests in `ai/` run `vllm serve` for Qwen3.8 Flash (`qwen38-flash`) and Qwen3 Coder
(`qwen3-coder`). The pipelines use **Qwen3.8 Flash**, served as `qwen38_flash`, with tool calling
enabled and a 128k context.

**Cache volume** (`ai/pvc-qwen38-flash-cache.yaml`). The Hugging Face cache lives on a persistent
volume so the weights are downloaded only once:

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: qwen38-flash-cache
  namespace: ai
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 300Gi
  storageClassName: gp3-csi
```

```bash
oc apply -f ai/pvc-qwen38-flash-cache.yaml
```

**Deployment** (`ai/deployment-qwen38-flash.yaml`, shortened). The arguments that matter are the
served model name, tensor parallelism over two GPUs, the context length and the tool-calling
parser, which OpenCode relies on:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: qwen38-flash
  namespace: ai
spec:
  replicas: 0                    # scale to 1 when you want the model running
  strategy:
    type: Recreate               # the cache volume is ReadWriteOnce
  selector:
    matchLabels:
      app: qwen38-flash
  template:
    metadata:
      labels:
        app: qwen38-flash
    spec:
      tolerations:
        - key: nvidia.com/gpu
          operator: Exists
          effect: NoSchedule
      containers:
        - name: vllm
          image: registry.redhat.io/rhaii-preview/vllm-cuda-rhel9:v0.31.0
          command:
            - vllm
            - serve
          args:
            - RedHatAI/Qwen3.8-Flash-Next-NVFP4
            - --port=8000
            - --served-model-name=qwen38_flash
            - --tensor-parallel-size=2
            - --max-model-len=131072
            - --gpu-memory-utilization=0.90
            - --enable-auto-tool-choice
            - --tool-call-parser=qwen3_coder
            - --reasoning-parser=qwen3
            - --enforce-eager
            - --no-enable-flashinfer-autotune
          env:
            - name: HUGGING_FACE_HUB_TOKEN
              valueFrom:
                secretKeyRef:
                  name: hf-token
                  key: token
            - name: HF_HOME
              value: /cache/hf
          ports:
            - containerPort: 8000
          resources:
            requests:
              cpu: "4"
              memory: 180Gi
              nvidia.com/gpu: "2"
            limits:
              cpu: "16"
              memory: 200Gi
              nvidia.com/gpu: "2"
          # startup, liveness and readiness probes on /health:8000 omitted;
          # the startup probe allows about an hour for the first download
          volumeMounts:
            - name: shm
              mountPath: /dev/shm
            - name: cache
              mountPath: /cache/hf
              subPath: hf
            - name: cache
              mountPath: /tmp/vllm
              subPath: vllm
      volumes:
        - name: shm
          emptyDir:
            medium: Memory
            sizeLimit: 32Gi
        - name: cache
          persistentVolumeClaim:
            claimName: qwen38-flash-cache
```

**Service** (`ai/service-qwen38-flash.yaml`). It gives the agents a stable address,
`http://qwen38-flash.ai.svc.cluster.local:8000/v1`:

```yaml
apiVersion: v1
kind: Service
metadata:
  name: qwen38-flash
  namespace: ai
spec:
  type: ClusterIP
  selector:
    app: qwen38-flash
  ports:
    - port: 8000
      targetPort: 8000
      protocol: TCP
```

```bash
oc apply -f ai/deployment-qwen38-flash.yaml -f ai/service-qwen38-flash.yaml
oc scale deployment/qwen38-flash -n ai --replicas=1
```

`ai/deployment-qwen3-coder.yaml` and `ai/service-qwen3-coder.yaml` define the second model the same
way (`RedHatAI/Qwen3-Coder-Next-NVFP4`, served as `qwen3_coder`, no cache volume). Both ship with
`replicas: 0`; run only one at a time unless you have 4 GPUs.

The first start downloads the weights, which can take a long time. Watch it with
`oc logs -f deployment/qwen38-flash -n ai`.

Verify the endpoint:

```bash
oc port-forward svc/qwen38-flash 8000:8000 -n ai &
curl -s localhost:8000/v1/models | jq '.data[].id'     # expect "qwen38_flash"
```

![vLLM model pod running in the ai namespace](docs/images/vllm-pods-running.png)
*The `qwen38-flash` pod is `Running` and `/v1/models` lists `qwen38_flash`.*

The agent reaches the model through the address above. That address, the model name and the
context limit live in the agent configuration (section 6.1). To switch models, change the provider
and model there and nothing else. Scale the model down when it is not needed (`--replicas=0`) to
release the GPUs.

## 6. Tekton: pipelines, triggers and the listener

### 6.1 Agent configuration (ConfigMap)

`agents/configmap-agent-config.yaml` is shared by all pipelines and mounted at `/config`. It holds the
script that mints GitHub App installation tokens, three OpenCode configs (`opencode.json`,
`opencode-plan.json`, `opencode-requirements.json`) and three Claude Code settings files
(`claude-settings*.json`, the same model and permissions), `run-agent.sh` that starts the agent chosen by the
`agent` parameter, four OpenShell policies (`policy-*.yaml`, section 6.10) and the requirements helpers.
The model, its endpoint and the **permissions** of the agent are defined here. The listing below shows the
OpenCode part, shortened.

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: agent-config
  namespace: agents
data:
  # Prints a GitHub App installation token (valid 1h). Run it right before every step that talks to GitHub.
  gh-app-token.sh: |
    #!/usr/bin/env bash
    set -euo pipefail
    b64url() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }
    now="$(date +%s)"
    header="$(printf '{"alg":"RS256","typ":"JWT"}' | b64url)"
    payload="$(printf '{"iat":%s,"exp":%s,"iss":"%s"}' "$((now - 60))" "$((now + 540))" "$GITHUB_APP_ID" | b64url)"
    signature="$(printf '%s.%s' "$header" "$payload" | openssl dgst -sha256 -sign <(printf '%s\n' "$GITHUB_APP_PRIVATE_KEY") | b64url)"
    curl -fsS -X POST \
      -H "Authorization: Bearer ${header}.${payload}.${signature}" \
      -H "Accept: application/vnd.github+json" \
      "https://api.github.com/app/installations/${GITHUB_APP_INSTALLATION_ID}/access_tokens" | jq -er .token
  opencode.json: |
    {
      "$schema": "https://opencode.ai/config.json",
      "model": "qwen38-flash/qwen38_flash",
      "permission": {
        "edit": "allow",
        "skill": "allow",
        "task": "allow",
        "webfetch": "deny",
        "external_directory": "allow",
        "bash": {
          "*": "allow",
          "git commit*": "deny",
          "git push*": "deny",
          "gh *": "deny"
        }
      },
      "tools": {
        "todowrite": false
      },
      "provider": {
        "qwen38-flash": {
          "npm": "@ai-sdk/openai-compatible",
          "name": "Qwen3.8 Flash",
          "options": {
            "baseURL": "http://qwen38-flash.ai.svc.cluster.local:8000/v1",
            "apiKey": "none"
          },
          "models": {
            "qwen38_flash": {
              "name": "Qwen3.8 Flash",
              "limit": {
                "context": 131072,
                "output": 32000
              }
            }
          }
        }
      }
    }
  # Used by the plan steps only: same as opencode.json, but the agent may post its plan with `gh issue comment` / `gh pr comment`.
  opencode-plan.json: |
    {
      ...
      "permission": {
        ...
        "bash": {
          "*": "allow",
          "git commit*": "deny",
          "git push*": "deny",
          "gh *": "deny",
          "gh issue comment*": "allow",
          "gh pr comment*": "allow"
        }
      },
      ...
    }
```

```bash
oc apply -f agents/configmap-agent-config.yaml
```

The steps that run the agent call `bash /config/run-agent.sh <default|plan|requirements> "<prompt>"`
instead of `opencode run`. The profile picks the settings (`opencode.json`, `opencode-plan.json` or
`opencode-requirements.json`, or the Claude Code equivalent), `AGENT` picks `opencode` or `claude-code`
(and the image `quay.io/pminkows/<agent>:latest` of the sandbox). It always starts a sandbox, it never runs the agent in the step container.

### 6.2 Listener service account and RBAC

The EventListener runs under its own service account, bound to the cluster role that Tekton
Triggers provides for listeners:

```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: issue-agent-listener
  namespace: agents
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: issue-agent-listener
  namespace: agents
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: tekton-triggers-eventlistener-roles
subjects:
  - kind: ServiceAccount
    name: issue-agent-listener
    namespace: agents
```

Current releases of Tekton Triggers also need a `ClusterRoleBinding`, because the listener reads the
cluster-scoped `ClusterInterceptor` objects (`github`, `cel`). Without it the EventListener pod crash-loops
with `cannot list resource "clusterinterceptors"`:

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: issue-agent-listener
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: tekton-triggers-eventlistener-clusterroles
subjects:
  - kind: ServiceAccount
    name: issue-agent-listener
    namespace: agents
```

```bash
oc apply -f tekton/serviceaccount-issue-agent-listener.yaml -f tekton/rolebinding-issue-agent-listener.yaml \
         -f tekton/clusterrolebinding-issue-agent-listener.yaml
```

### 6.3 Pipelines

All three pipelines have the same shape: `print-event`, `fetch-skills`, one long task
(`prepare`, `plan` and `agent` steps), `verify` and `publish`. A `finally` task, `report-failure`,
comments on the issue or pull request when the run fails. The steps that are the same in every
pipeline are shared `Task` resources (`tekton/task-*.yaml`), referenced with `taskRef`:

| Task | Used for |
|---|---|
| `fetch-skills` | pulls and unpacks the skills artifact |
| `verify-build` | builds and tests the result in a sandbox, the agent fixes a red build |
| `report-failure` | comments on the issue or pull request when the run failed |

The pipelines keep only what differs: the event parameters and the `prepare`, `plan`, `agent` and
`publish` logic. Two optional parameters control `verify`: `verify-command` (default:
`mvn -B -ntp verify` when there is a `pom.xml`, `skip` disables it) and `max-fix-attempts`
(default `3`). One more parameter chooses the agent (`agent`, section 6.1); it always runs in an OpenShell sandbox
(section 6.10). Two workspaces are volumes that every `PipelineRun` creates for itself: `skills`
(the unpacked skills) and `work` (the clone, the plan and the summary, shared by all tasks after
`fetch-skills`).

```bash
oc apply -f tekton/task-fetch-skills.yaml -f tekton/task-verify-build.yaml -f tekton/task-report-failure.yaml
```

`tekton/pipeline-issue-agent.yaml` (shortened; the scripts keep only their key commands):

```yaml
apiVersion: tekton.dev/v1
kind: Pipeline
metadata:
  name: issue-agent
  namespace: agents
spec:
  params:
    - name: repo-url
      type: string
    - name: repo-full-name
      type: string
    - name: issue
      type: string
    - name: issue-title
      type: string
    - name: issue-body
      type: string
      default: ""
    - name: base-branch
      type: string
      default: master
    - name: skills-artifact
      type: string
      default: quay.io/pminkows/claude-ai-spring-boot:1.3.2
    # issue-id and issue-author are also declared; they are only printed
  workspaces:
    - name: skills
    - name: work
  tasks:
    - name: print-event                       # logs the key facts of the event
      taskSpec:
        steps:
          - name: print
            image: registry.access.redhat.com/ubi9/ubi-minimal:latest
            # script: echo repository, issue number, title, author and body

    - name: fetch-skills                      # shared Task
      runAfter:
        - print-event
      taskRef:
        name: fetch-skills
      params:
        - name: skills-artifact
          value: $(params.skills-artifact)
      workspaces:
        - name: skills
          workspace: skills

    - name: implement-and-create-pr
      runAfter:
        - fetch-skills
      workspaces:
        - name: skills
          workspace: skills
        - name: work                             # mounted at /workspace: clone, plan, summary
          workspace: work
      taskSpec:
        volumes:
          - name: config
            configMap:
              name: agent-config
        steps:
          - name: prepare                        # holds the GitHub App key
            image: quay.io/pminkows/opencode:latest
            env:
              # GITHUB_APP_ID and GITHUB_APP_INSTALLATION_ID come from the same secret
              - name: GITHUB_APP_PRIVATE_KEY
                valueFrom:
                  secretKeyRef:
                    name: github-app
                    key: private-key.pem
            script: |
              cp -R "/skills/$AGENT/." "$AGENT_HOME/"   # AGENT_HOME: ~/.config/opencode or ~/.claude
              GH_TOKEN="$(bash /config/gh-app-token.sh)"; export GH_TOKEN
              gh auth setup-git
              ( umask 077; printf '%s' "$GH_TOKEN" > /workspace/gh-token )   # for the plan step only
              git clone --branch "$BASE_BRANCH" -- "$REPO_URL" /workspace/repo
              git switch -c "issue-${ISSUE_NUMBER}-${SLUG}"

          - name: plan                           # no App key, only the short-lived token
            image: quay.io/pminkows/opencode:latest
            env:
              - name: OPENCODE_CONFIG
                value: /config/opencode-plan.json
            script: |
              GH_TOKEN="$(cat /workspace/gh-token)"; export GH_TOKEN; rm -f /workspace/gh-token
              timeout 15m opencode run "Write an implementation plan as a checklist to
                /workspace/out/plan.md and post it with: gh issue comment ... (only gh command allowed)"
              git reset -q --hard && git clean -qfd   # planning must not leave changes behind

          - name: agent                          # no GitHub credentials at all
            image: quay.io/pminkows/opencode:latest
            env:
              - name: OPENCODE_CONFIG
                value: /config/opencode.json
            script: |
              PROMPT="Implement this GitHub issue, following the repository's AGENTS.md. ... $(cat /workspace/issue.txt)"
              [ -s /workspace/out/plan.md ] && PROMPT="$PROMPT Follow this plan: $(cat /workspace/out/plan.md)"
              timeout 3h opencode run "$PROMPT"
              # the agent writes a short summary to .agent-summary.md; it is moved out of the repository


    - name: verify                               # shared Task: build and test, the agent fixes a red build
      runAfter:
        - implement-and-create-pr
      taskRef:
        name: verify-build
      # workspaces and params omitted

    - name: publish
      runAfter:
        - verify
      taskSpec:
        steps:
          - name: publish                        # mints a fresh token: the agent may run longer than 1h
            image: quay.io/pminkows/opencode:latest
            script: |
              GH_TOKEN="$(bash /config/gh-app-token.sh)"; export GH_TOKEN
              git add -A && git commit -m "feat: implement issue #${ISSUE_NUMBER}" && git push origin "$BRANCH"
              PR_URL="$(gh pr create --base "$BASE_BRANCH" --head "$BRANCH" --body "Closes #${ISSUE_NUMBER}" ...)"
              gh pr merge "$PR_URL" --auto --merge     # waits for the required review and checks (skipped when the build stayed red)
              gh issue comment "$ISSUE_NUMBER" --body-file /workspace/out/summary.md

  finally:
    - name: report-failure                       # shared Task: runs only when the pipeline failed
      taskRef:
        name: report-failure
      # when expression and params omitted
```

```bash
oc apply -f tekton/pipeline-issue-agent.yaml
```

The other two pipelines differ in what they read and where they write:

- `tekton/pipeline-issue-comment-agent.yaml`: `prepare` fetches the whole issue thread through the
  API and creates a branch per comment (`issue-<n>-<slug>-c<comment id>`). `plan` posts a plan
  only when the comment asks for a code change. `publish` opens a pull request only if files
  changed, and always replies on the issue.
- `tekton/pipeline-pr-comment-agent.yaml`: `prepare` checks that the PR is open and not from a
  fork, collects the description, comments, reviews and inline comments, and clones the PR branch.
  `publish` pushes to that branch (also commits the agent made itself, such as a merge of the base branch: `prepare`
  records the starting commit in `/workspace/base-sha`) and replies on the pull request. Only the first review (with a
  body) of a given user on a given commit is handled: `prepare` looks at the earlier reviews of
  that user on the same `commit_id`, and when there is one it replies that the review was skipped
  and ends the run (an earlier review followed by a failure comment of the bot does not count, it was not handled).
  After a new commit on the PR the user can review again. Inline review comments
  (`pr-review-comment`) are not limited.

```bash
oc apply -f tekton/pipeline-issue-comment-agent.yaml -f tekton/pipeline-pr-comment-agent.yaml
```

![Pipelines in the OpenShift console](docs/images/pipelines-in-console.png)
*PipelineRuns of the three pipelines in the `agents` namespace, in the OpenShift Pipelines console.*

**Why the scripts `cd /workspace/repo` instead of using `workingDir`.** A step with
`workingDir: /workspace/repo` makes Tekton create that directory in an init container, and on current
OpenShift Pipelines that container runs as root. The `prepare` step runs as a normal user and then cannot
clone into the root-owned directory (`/workspace/repo/.git: Permission denied`). The steps therefore use
`workingDir: /workspace` and change into the repository themselves, so `git clone` creates the directory.

### 6.4 Trigger bindings and templates

A **TriggerBinding** copies fields from the GitHub webhook payload into parameters. The one for
new issues (`tekton/triggerbinding-new-issue.yaml`):

```yaml
apiVersion: triggers.tekton.dev/v1beta1
kind: TriggerBinding
metadata:
  name: new-issue
  namespace: agents
spec:
  params:
    - name: repo-url
      value: $(body.repository.clone_url)
    - name: repo-full-name
      value: $(body.repository.full_name)
    - name: issue
      value: $(body.issue.number)
    - name: issue-title
      value: $(body.issue.title)
    - name: issue-body
      value: $(body.issue.body)
    - name: base-branch
      value: $(body.repository.default_branch)
    - name: issue-id
      value: $(body.issue.id)
    - name: issue-author
      value: $(body.issue.user.login)
```

The binding for issue comments (`tekton/triggerbinding-issue-comment.yaml`) adds the event type
(`$(header.X-Github-Event)`) and the comment (`$(body.comment.id)`, `$(body.comment.user.login)`,
`$(body.comment.body)`). The two pull request bindings read `$(body.pull_request.number)`,
`$(body.pull_request.title)` and `$(body.pull_request.head.ref)`, and take the author and text
from `body.comment` (review comment) or `body.review` (review).

A **TriggerTemplate** turns those parameters into a `PipelineRun`. The one for new issues
(`tekton/triggertemplate-new-issue.yaml`, shortened):

```yaml
apiVersion: triggers.tekton.dev/v1beta1
kind: TriggerTemplate
metadata:
  name: new-issue
  namespace: agents
spec:
  params:
    - name: repo-url
    - name: repo-full-name
    - name: issue
    - name: issue-title
    - name: issue-body
    - name: base-branch
    - name: issue-id
      default: ""
    - name: issue-author
      default: ""
  resourcetemplates:
    - apiVersion: tekton.dev/v1
      kind: PipelineRun
      metadata:
        name: issue-agent-$(tt.params.issue-id)      # fixed name: a redelivered webhook cannot start a second run
      spec:
        pipelineRef:
          name: issue-agent
        taskRunTemplate:
          podTemplate:
            automountServiceAccountToken: false      # no step calls the Kubernetes API
        timeouts:
          pipeline: 3h15m0s
          tasks: 3h0m0s
          finally: 15m0s
        params:
          - name: repo-url
            value: $(tt.params.repo-url)
          - name: issue
            value: $(tt.params.issue)
          # ... one entry per parameter above
        workspaces:
          - name: skills
            volumeClaimTemplate:
              spec:
                accessModes:
                  - ReadWriteOnce
                resources:
                  requests:
                    storage: 1Gi
          - name: work                           # same volumeClaimTemplate, 10Gi
            volumeClaimTemplate:
              spec:
                accessModes:
                  - ReadWriteOnce
                resources:
                  requests:
                    storage: 10Gi
```

The templates for comments and pull requests are the same with another `pipelineRef`, other
parameters and `taskRunTemplate.serviceAccountName: pipeline`. All of them set
`taskRunTemplate.podTemplate.automountServiceAccountToken: false` (section 6.8).

```bash
oc apply -f tekton/triggerbinding-new-issue.yaml \
         -f tekton/triggerbinding-issue-comment.yaml \
         -f tekton/triggerbinding-pr-review.yaml \
         -f tekton/triggerbinding-pr-review-comment.yaml \
         -f tekton/triggertemplate-new-issue.yaml \
         -f tekton/triggertemplate-issue-comment.yaml \
         -f tekton/triggertemplate-pr-comment.yaml
```

### 6.5 EventListener and Route

The **EventListener** (`tekton/eventlistener-new-issue.yaml`) is the single entry point. Every
trigger first verifies the webhook signature (`github` interceptor) and then filters with CEL
(`cel` interceptor). Only events that pass both reach a binding and a template.

```yaml
apiVersion: triggers.tekton.dev/v1beta1
kind: EventListener
metadata:
  name: new-issue
  namespace: agents
spec:
  serviceAccountName: issue-agent-listener
  triggers:
    - name: new-issue
      interceptors:
        - ref:
            kind: ClusterInterceptor
            name: github
          params:
            - name: secretRef
              value:
                secretName: github-webhook-secret
                secretKey: secret
            - name: eventTypes
              value:
                - issues
        - ref:
            kind: ClusterInterceptor
            name: cel
          params:
            - name: filter
              value: >-
                body.action == 'opened'
                && (body.issue.author_association in ['OWNER', 'MEMBER', 'COLLABORATOR']
                    || body.issue.user.login == 'ai-software-factory-agent[bot]')
                && !body.issue.labels.exists(l, l.name in ['manual', 'requirements'])
      bindings:
        - kind: TriggerBinding
          ref: new-issue
      template:
        ref: new-issue

    - name: issue-comment
      interceptors:
        - ref:
            kind: ClusterInterceptor
            name: github
          params:
            - name: secretRef
              value:
                secretName: github-webhook-secret
                secretKey: secret
            - name: eventTypes
              value:
                - issue_comment
        - ref:
            kind: ClusterInterceptor
            name: cel
          params:
            - name: filter
              value: >-
                body.action == 'created' && body.issue.state == 'open'
                && !has(body.issue.pull_request) && body.sender.type != 'Bot'
                && body.comment.author_association in ['OWNER', 'MEMBER', 'COLLABORATOR']
                && body.comment.body.startsWith('@ai')
      bindings:
        - kind: TriggerBinding
          ref: issue-comment
      template:
        ref: issue-comment

    - name: pr-review-comment
      interceptors:
        - ref:
            kind: ClusterInterceptor
            name: github
          params:
            - name: secretRef
              value:
                secretName: github-webhook-secret
                secretKey: secret
            - name: eventTypes
              value:
                - pull_request_review_comment
        - ref:
            kind: ClusterInterceptor
            name: cel
          params:
            - name: filter
              value: >-
                body.action == 'created' && body.pull_request.state == 'open'
                && body.sender.type != 'Bot'
                && body.comment.author_association in ['OWNER', 'MEMBER', 'COLLABORATOR']
      bindings:
        - kind: TriggerBinding
          ref: pr-review-comment
      template:
        ref: pr-comment

    - name: pr-review
      interceptors:
        - ref:
            kind: ClusterInterceptor
            name: github
          params:
            - name: secretRef
              value:
                secretName: github-webhook-secret
                secretKey: secret
            - name: eventTypes
              value:
                - pull_request_review
        - ref:
            kind: ClusterInterceptor
            name: cel
          params:
            - name: filter
              value: >-
                body.action == 'submitted' && body.pull_request.state == 'open'
                && body.sender.type != 'Bot'
                && body.review.author_association in ['OWNER', 'MEMBER', 'COLLABORATOR']
                && body.review.body != null && body.review.body != ''
      bindings:
        - kind: TriggerBinding
          ref: pr-review
      template:
        ref: pr-comment
```

The **Route** exposes the listener service over HTTPS. Its host is generated by OpenShift and is
the payload URL for the GitHub webhook (section 7):

```yaml
apiVersion: route.openshift.io/v1
kind: Route
metadata:
  name: new-issue
  namespace: agents
spec:
  to:
    kind: Service
    name: el-new-issue          # created by Tekton Triggers for the EventListener
  port:
    targetPort: http-listener
  tls:
    termination: edge
    insecureEdgeTerminationPolicy: Redirect
```

```bash
oc apply -f tekton/eventlistener-new-issue.yaml -f tekton/route-new-issue.yaml
```

All manifests of this section in one go, in a safe order:

```bash
oc apply -f agents/configmap-agent-config.yaml
oc apply -f tekton/serviceaccount-issue-agent-listener.yaml -f tekton/rolebinding-issue-agent-listener.yaml \
         -f tekton/clusterrolebinding-issue-agent-listener.yaml
oc apply -f tekton/task-fetch-skills.yaml -f tekton/task-verify-build.yaml -f tekton/task-report-failure.yaml
oc apply -f tekton/pipeline-issue-agent.yaml -f tekton/pipeline-issue-comment-agent.yaml -f tekton/pipeline-pr-comment-agent.yaml
oc apply -f tekton/triggerbinding-new-issue.yaml -f tekton/triggerbinding-issue-comment.yaml \
         -f tekton/triggerbinding-pr-review.yaml -f tekton/triggerbinding-pr-review-comment.yaml \
         -f tekton/triggertemplate-new-issue.yaml -f tekton/triggertemplate-issue-comment.yaml \
         -f tekton/triggertemplate-pr-comment.yaml
oc apply -f tekton/eventlistener-new-issue.yaml -f tekton/route-new-issue.yaml
```

### 6.6 How events become pipeline runs

The `new-issue` EventListener has six triggers (the last two are described in section 6.11). Each verifies the webhook signature with the
`github-webhook-secret` secret, filters with CEL, and then maps the payload with a binding.

| Trigger | GitHub event | CEL filter (all conditions) | Template, pipeline |
|---|---|---|---|
| `new-issue` | `issues` | action `opened`, author OWNER, MEMBER or COLLABORATOR (or the GitHub App bot), issue **without** the `manual` or `requirements` label | `new-issue`, `issue-agent` |
| `issue-comment` | `issue_comment` | action `created`, issue open, **not a pull request**, not a bot, author OWNER, MEMBER or COLLABORATOR, **body starts with `@ai`** | `issue-comment`, `issue-comment-agent` |
| `pr-review-comment` | `pull_request_review_comment` | action `created`, PR open, not a bot, author OWNER, MEMBER or COLLABORATOR | `pr-comment`, `pr-comment-agent` |
| `pr-review` | `pull_request_review` | action `submitted`, PR open, not a bot, author OWNER, MEMBER or COLLABORATOR, non-empty body | `pr-comment`, `pr-comment-agent` |

Each `PipelineRun` gets its own volumes (`volumeClaimTemplate`): 1 GiB for the skills workspace and
10 GiB for the work workspace (the clone and the Maven cache). The only Tekton timeouts are
global, set in the TriggerTemplates: 3 hours for all tasks together and 15 minutes reserved for
`finally`, so the failure comment can still be posted. The steps bound themselves with `timeout` in
their scripts (agent 3 h, planning 15 min, each build 20 min, each fix 15 min, and a 45 minute
budget for the whole fix loop).

The name of a `PipelineRun` is fixed and built from the event: `issue-agent-<issue id>`,
`issue-comment-agent-<comment id>` and `pr-comment-agent-<c|r><comment or review id>`. GitHub
redelivers a webhook after a timeout or on request, and Tekton refuses a second run with the same
name, so one event never produces two pull requests. To run an event again on purpose, delete the
old `PipelineRun` and redeliver the webhook.

To limit how many runs work at the same time, apply `tekton/resourcequota-agents.yaml` (optional).
It caps the pods in the `agents` namespace, and Tekton keeps the extra TaskRuns waiting instead of
failing them. The waiting time counts against the timeout.

### 6.7 What a run does

1. **`print-event`**: prints the key facts of the event to the log.
2. **`fetch-skills`**: `oras pull` of the skills artifact, then unpack.
3. **`prepare`**: mints a GitHub App installation token, fetches the issue or PR conversation,
   clones the repository and creates the working branch. This is the only step besides `publish`
   that holds the GitHub App private key.
4. **`plan`**: the agent decides whether code changes are needed. If so, it writes a checklist
   (`- [ ] ...`) and posts it as a comment on the issue or pull request. Questions are not planned
   (`issue-agent` always plans, because a new issue is always a task). In `pr-comment-agent`
   review remarks are not taken blindly: both steps load the `review-triage` skill from the skills artifact, each remark is checked against the code and the plan has a
   `Not doing` section with the reasons for rejected or partly accepted points. The `agent` step
   implements only the checklist and its summary says, point by point, what was and was not done.
5. **`agent`**: OpenCode implements the change against the vLLM endpoint, following the plan and
   the repository's `AGENTS.md`. It writes a short summary to `.agent-summary.md`. It has 3 hours.
6. **`verify`** (its own task): builds and tests the result in an OpenShell sandbox (the script is in the `verify-build` Task). If the
   build fails, the agent gets the end of the log and fixes the code, up to `max-fix-attempts`
   times and within 45 minutes. The step never fails: it leaves a note with the result. Files that the build
   creates or changes stay in the sandbox and are not committed. When the sandbox itself fails (twice), the note
   says that the build was not verified; that is no verdict on the code, so the pull request gets auto-merge like any other and
   the checks of the repository decide (`pr-conflict-agent` still does not push such a merge result).
7. **`publish`** (its own task): mints a fresh token, commits and pushes. The issue pipelines also open a pull
   request and enable auto-merge; `pr-comment-agent` pushes to the existing PR branch. The agent's
   summary is then posted as a comment, preceded by the verification result. If the build stays
   red, the pull request is opened as usual, but auto-merge is not enabled and the comment
   contains the end of the build log. Make your CI build a required status check (section 2.3): without it a pull request with a
   red CI build can be merged after the review.
8. **`report-failure`** (`finally`): only when the run failed or timed out. Comments on the issue
   or pull request with the name of the `PipelineRun` and how to read its logs, so a failure is
   not silent.

![A PipelineRun in the OpenShift console](docs/images/pipelinerun-graph.png)
*A finished `issue-agent` run: `print-event`, `fetch-skills` and `implement-and-create-pr`.*

### 6.8 Security model

- The `agent` step has **no GitHub credentials**. Committing, pushing and any `gh` command are
  denied in `opencode.json`, and the model only sees code and the issue text.
- The `plan` step receives a one-hour installation token (not the private key) and may only run
  `gh issue comment` or `gh pr comment` (`opencode-plan.json`).
- A fresh token is minted in `publish`, because an agent run can exceed the one-hour token
  lifetime.
- Only `OWNER`, `MEMBER` and `COLLABORATOR` accounts (and the GitHub App, for the task issues of
  the requirements agent) can start a run. Bot events are ignored in the comment and review flows, and
  pull requests from forks are rejected. The App's own login is part of the `new-issue` filter: change it
  if your App has another name.
- Issue and comment text is untrusted input that reaches the model. The agent runs with a broad
  `bash` permission inside its pod, so keep the pods free of cluster credentials. The deny rules in the
  agent config only match command prefixes (`bash -c "git push"` goes around `git push*`); the network
  policy of an OpenShell sandbox (section 6.10) is enforced on the connection and cannot be bypassed that way.
- **Code written by the agent never runs in a pipeline pod.** The agent and the build of `verify` both run in a sandbox.
- **The `.git` directory never comes back from a sandbox**, only files and commits (as a git bundle), so a hook or a git
  config planted there cannot run in `publish`, next to the GitHub App key. Embedded `.git` directories and symlinks in
  `out/` are dropped too: a symlink to `/proc/self/environ` would be posted as the summary, with the key in it.
- The pods of the agent pipelines get **no Kubernetes token** (`automountServiceAccountToken: false` in the
  `podTemplate` of the runs), because the `pipeline` service account can usually read secrets of the namespace. Only
  `pr-conflict-scan` and the CronJobs, which create PipelineRuns, have one. Set it as well when you start a run by hand.

### 6.9 Requirements agent (issues with the `requirements` label)

A requirements issue is turned into task issues by a scheduled scan, not by a webhook. The task issues then
run through the normal `issue-agent` flow. The state is stored in GitHub only; the agents of one requirements issue also
share a sandbox with a volume (section 6.9.2), which can be lost without breaking anything.

```
CronJob requirements-scan (every hour, no AI)
   for each open issue labeled `requirements`:
      edited or never analyzed ........ analyze  (agent compares requirements and code, plans the missing tasks)
      a task became ready ............. release  (no agent, creates the task issues whose dependencies are done)
      every task done, not reviewed ... review   (agent looks for gaps; nothing missing: the issue is closed)
   └─► PipelineRun requirements-agent:  analyze (prepare + agent) ─► create-issues ─► finally report-failure
```

- **State** is a comment of the bot on the requirements issue: the plan (task text and dependencies) in a hidden marker
  together with a hash of the requirements text. Task issues carry the label `req-<number>` and a marker
  `<!-- requirements:<number>:<task id> -->`. The **task table** is in the description of the requirements issue, between
  `<!-- requirements-tasks:start -->` and `<!-- requirements-tasks:end -->`, under the heading `Tasks: x of y done`: one row
  per task with a link (`#n`) and the status `done`, `in progress` or `waiting for #n, #m` (the open task issues it waits
  for, also through other tasks that are not created; `waiting for a free slot` when its dependencies are done and
  `max-open` is reached). The table is not part of the requirements text: it is cut out before the hash is computed and
  before the agent reads the issue, so updating it never starts a new analysis. Every created task is also linked as a
  **sub-issue** of the requirements issue, so GitHub shows its progress bar (done of created tasks) on the issue and in the
  issue list. The state marker holds `synced`, the number of closed tasks when the table was written: when it differs from
  the real number, the next scan starts a `release` run (no agent) only to refresh the table, so closing a task is visible
  within the hour.
- **Order.** The agent writes tasks with `depends_on`. `create-issues` only creates a task when every dependency is
  closed (so the agent starts from a `master` that contains the result), and never more than `max-open` (default 3) task
  issues open at a time. Task issues are not labeled `manual`, so `new-issue` starts an agent for each of them.
- **No repeated analysis.** The PipelineRun name is derived from the state (mode, hash, task counts), so the same state
  never starts a second run while one is running or succeeded. A run that failed, timed out or was cancelled is deleted
  and started again by the next hourly scan, at most 3 times (`MAX_RESTARTS`, counted in the annotation
  `requirements-scan/retries` of the run). After that the failed run stays until the state changes or you delete it. The agent only plans what is missing: tasks already created are passed to it and are not repeated.
- **Skill.** `agents/skills/requirements/SKILL.md` is mounted from the ConfigMap `requirements-skill` and copied to
  `~/.config/opencode/skills` by the `prepare` step. The agent runs with `opencode-requirements.json` (no `gh`) and
  has no GitHub credentials; only `create-issues` holds the App key and validates `issues.json` (schema, unique ids,
  known dependencies, no cycles, at most 15 tasks) before anything is created.
- **Speed of the model.** The model generates about 13 tokens per second, so a long chain of thought can take minutes
  per answer. The skill and the prompt therefore tell the agent to write a first draft of `issues.json` before it
  explores the code, and `opencode-requirements.json` allows 16384 output tokens. An analysis takes roughly 15 to 20
  minutes.
- **The scan needs no `kubectl`.** The agent image has no `kubectl` or `oc`; the CronJob creates the `PipelineRun` with
  `curl` against the Kubernetes API using its service account token.
- **Running it on demand or pausing it.** `oc create job --from=cronjob/requirements-scan scan-now -n agents` runs a
  scan immediately (delete the job before the next one). Set `suspend: true` on the CronJob to stop the schedule; manual
  jobs still work while it is suspended.
- **Limits.** Editing a requirement adds tasks but does not change tasks that already exist. The state comment must
  stay under the 65536-character comment limit.

```bash
oc apply -f agents/configmap-agent-config.yaml
oc apply -k agents/skills
oc apply -f tekton/task-create-issues.yaml -f tekton/pipeline-requirements-agent.yaml
oc apply -f tekton/serviceaccount-requirements-scheduler.yaml -f tekton/role-requirements-scheduler.yaml -f tekton/rolebinding-requirements-scheduler.yaml
oc apply -f tekton/cronjob-requirements-scan.yaml   # set REPOS first (default: the showcase repository)
```

### 6.9.1 Retrying failed runs

The `agent-retry` CronJob (every 10 minutes, no AI) retries failed `issue-agent`, `issue-comment-agent`,
`pr-comment-agent` and `pr-conflict-agent` runs. The runs of one event form a chain: the original run (fixed name from the trigger) and its
retries `<name>-r1` and `<name>-r2`, which carry the labels `agents/retry-of` and `agents/retry-attempt`.

- Only the **last** run of a chain is retried, and only when it failed (reason `Failed`, for timeouts see below). Two failed runs in a chain
  give one new retry, not two.
- Nothing is started while a run of the chain is still running, so a retry in progress is never retried, and nothing
  once any run of the chain succeeded: the failed ones before it need no retry.
- At most `MAX_RETRIES` (2) retries per event, so three runs in total. A cancelled run is not retried, and a timed out one
  (reason `PipelineRunTimeout`) only when it is a task of a requirements issue: its agent goes on where it stopped (section 6.9.2).
- An `issue-agent` or `pr-conflict-agent` run whose agent **never started** does not count: its sandbox was not ready in time (10 minutes for the shared sandbox of a requirements
  issue, 5 minutes for any other), for example because no node had room. The step then ends with exit code 75, the issue or pull request gets one comment that the agent has not started
  yet, and the run is repeated up to `MAX_NOT_STARTED` (12) times.
- Failures older than `RETRY_WINDOW_HOURS` (6) are ignored, so a fresh install does not replay the history.
- The retry is a copy of the `spec` of the failed run (same parameters, fresh workspaces) with a fixed name: an
  overlapping scan gets HTTP 409 instead of starting a second run. Retries go through the same `ResourceQuota` as any run.
- A run that failed after `git push` leaves its branch behind; the retry creates the same branch name and its push is
  rejected. Delete the branch to let a retry through.

```bash
oc apply -f tekton/serviceaccount-agent-retry.yaml -f tekton/role-agent-retry.yaml -f tekton/rolebinding-agent-retry.yaml
oc apply -f tekton/cronjob-agent-retry.yaml
```

### 6.9.2 One sandbox per requirements issue

![One persistent sandbox and one volume per requirements issue](docs/images/epic-sandbox.svg)
*Two requirements issues, each with its own pipelines, agents, sandbox and volume (the picture is animated). The steps show the life of the sandbox of Epic #100: start, work, cut off, continue, sleep, next task, Epic closed.*

The agents of one requirements issue (an Epic) work in **one persistent sandbox**: the analysis, and up to `max-open` (3) task
issues at the same time. The first run creates it, every later run finds it by its fixed name (`eo<hash of the repository>-<issue>`
for OpenCode, `ec...` for Claude Code). It uses the persistent storage of Agent Sandbox: OpenShell gives every sandbox a volume at
`/sandbox` that survives a stop, a restart and a new pod. Only `/sandbox` persists, not running processes and nothing outside of it.

```
/sandbox
├── tasks/analysis, tasks/issue-<n>   one directory per task: clone, out/, HOME of the agent with its session
├── epic/notes/<task>.md              short notes: every agent reads all of them first and writes its own
├── .m2/repository                    Maven artifacts, shared; what a task installs itself stays in installed/<task>
└── .npm                              npm cache, shared
```

- **Context.** Between tasks: the notes, on the shared volume. Inside one run the agent keeps its session: `agent` continues the
  session of `plan`, and so do the fix attempts of `verify`.
- **Interrupted runs are resumed.** When the implementation was cut off (timeout, killed pod, stopped sandbox, agent killed for memory),
  the next run of the issue keeps the plan and continues the files and the session. The earlier changes are applied to a new clone, because
  the base branch may have moved; collisions leave conflict markers that the agent is told to resolve. An interrupted plan or
  analysis starts again. A run whose agent finished, and a run that got as far as a fix attempt after a red build, are **not** resumed: the next run
  starts with a clean clone and a new session, so that it does not inherit a failed approach. To force a clean start after an
  interruption: `openshell sandbox exec -n <name> -- rm -f /sandbox/tasks/issue-<n>/running`.
- **Which issues.** `prepare` finds the Epic by the label `req-<n>` and the marker in the task issue (both must agree and the
  requirements issue must be open) and writes `/workspace/epic` for `run-agent.sh`. All other issues, the pipelines for comments,
  reviews and merge conflicts, and **every build of `verify`** keep a disposable sandbox.
- **Lifecycle.** The hourly requirements scan stops the sandbox while no agent works in it (it then uses no CPU or memory, the volume
  stays) and deletes it, with everything in it, once the requirements issue is closed. The next run starts a stopped sandbox again.
  A run that starts in the very second the scan stops the sandbox fails and is retried by `agent-retry`.
- **Policy.** OpenShell has one policy per sandbox, here `policy-default.yaml`: the model, Maven Central and npm. So the analysis can
  reach more than before, and the `plan` agent less: it has no GitHub token, the pipeline step posts the plan. A changed policy,
  image or size applies to new sandboxes only; `openshell sandbox delete <name>` replaces one (its notes are lost).
- **Size.** 3 CPU and 10 GiB for all agents together, because the pod must fit on one node. That is an
  `m5.2xlarge` (8 CPU, 32 GiB) or larger: on `m5.xlarge` (4 CPU, 16 GiB) the pods of the cluster itself leave less than 3 CPU free, and the
  sandbox stays `Pending`. One `m5.2xlarge` holds two sandboxes and little else, so two Epics with their pipelines and builds need two
  of them. The volume is tied to its availability zone, so a stopped sandbox can only start again in the same zone. With larger
  nodes set `EPIC_SANDBOX_CPU` and `EPIC_SANDBOX_MEMORY` in the steps that run the agent (or the defaults in `run-agent.sh`). The
  volume has the default size of the OpenShell chart (`server.workspaceDefaultStorageSize`), it cannot be changed later.
  The clone of a task is deleted when its result has been copied out, that of an interrupted run stays for the next one.
- **What this costs.** The agents of one Epic are **not isolated from each other**. They run as the same user, so one can read and change the
  files of another, take its memory (a container that runs out of memory can be killed as a whole, with all three agents) or
  occupy a port its tests need. A prompt injection in one task can reach the others through the files and the notes. The
  sandbox still separates them from GitHub, the cluster and other Epics.

### 6.10 Agent in an OpenShell sandbox

The `plan`, `agent` and `analyze` steps (and `verify`, for the build and for the fix attempts) do not
run the agent or its code in their own container. `run-agent.sh` starts an [OpenShell](https://docs.nvidia.com/openshell)
sandbox (tasks of a requirements issue: finds the shared one, section 6.9.2) from `quay.io/pminkows/<agent>:latest` with the policy of the step, uploads the repository and the
other inputs, runs the agent there, downloads the files, the commits (`default` profile only) and `out/` back and deletes the sandbox. The
step container only holds the OpenShell CLI. The sandbox pod is created by the OpenShell gateway through the
Agent Sandbox operator, runs as a non-root UID from the namespace range, with every capability dropped and the
default seccomp profile.

**Install once** (the details and the things learned while testing are in `install/README.md`, phase 6):

```bash
# 1. the Agent Sandbox operator from OperatorHub (section 1.2)

# 2. the gateway; the two null values let the restricted-v2 SCC assign the UID of the gateway pod
oc create ns openshell
helm install openshell oci://quay.io/ai-openshell/charts/openshell --version 0.1.11 --namespace openshell \
  --set podSecurityContext.fsGroup=null --set securityContext.runAsUser=null
oc -n openshell rollout status statefulset/openshell

# 3. the pipelines reach the gateway with the client certificate of the chart: copy it to the agents namespace
oc -n openshell get secret openshell-client-tls -o json \
  | jq '{apiVersion,kind,type,metadata:{name:"openshell-client-tls",namespace:"agents"},data}' | oc apply -f -

oc apply -f agents/configmap-agent-config.yaml
```

**Policies.** Everything that is not listed is denied, including DNS: the sandbox resolves only the hosts of the policy.

| Profile (file) | Used by | Reachable |
|---|---|---|
| `default` (`policy-default.yaml`) | `agent` step, fix attempts of `verify` | the model (`qwen38-flash.ai.svc.cluster.local:8000`), Maven Central, the npm registry (read only) |
| `plan` (`policy-plan.yaml`) | `plan` steps | the model and `api.github.com`, limited to `POST /graphql` (what `gh issue comment` and `gh pr comment` use) and the repository of the run (`REPO_FULL_NAME`) |
| `requirements` (`policy-requirements.yaml`) | `analyze` step | the model only |
| `verify` (`policy-verify.yaml`) | the build of `verify` | Maven Central, the npm registry (read only) |

Three details that are easy to get wrong. The model rule needs `allowed_ips: [172.30.0.0/16]` (the service
network of the cluster), otherwise the in-cluster name does not resolve in the sandbox. Maven Central is allowed
with `tls: skip`, because the JVM does not trust the CA that the sandbox proxy uses to inspect TLS (Node and `curl`
do, so the npm registry has method rules: reads only). Binaries are listed by their real path (`readlink -f`).
To open another host, add an `endpoints` entry with its binaries to the policy in the ConfigMap, for example
for a private Maven repository; `openshell policy lint` checks a policy file offline. A build tool that is not Maven or npm
needs its hosts in both `policy-default.yaml` and `policy-verify.yaml` (Gradle: `services.gradle.org`, `plugins.gradle.org`).

**Try it:** every run uses the sandbox. The log of the agent step starts with `=== OpenShell sandbox ... ===`. While a sandbox exists, `openshell sandbox list`
and `openshell logs <name> --source sandbox` (with the CLI and a port-forward to `svc/openshell`) show it and the
allowed and denied connections.

What this does not do yet: the `plan` step still gets the GitHub token as a file in the sandbox (the policy limits what
it can reach with it; a provider would hide the value from the agent), and the client certificate is transport security
only, so any pod that can read the secret can use the gateway (OIDC would fix that). The agent never runs in the step container; the
sandbox path was first run end to end against a stub in place of the model, then with the real model (plan step of a showcase issue).

### 6.11 Merge conflicts in pull requests

A pull request can get merge conflicts at any time: it is opened already behind its base branch, or another pull
request is merged into the base branch later. GitHub sends no event for "this pull request is in conflict now", so the
factory looks for it on the events that can cause one. There is no polling.

| Trigger | GitHub event | CEL filter | What it checks |
|---|---|---|---|
| `pr-changed` | `pull_request` | action `opened`, `reopened` or `synchronize`, PR open, **not from a fork**, author OWNER, MEMBER or COLLABORATOR (or the GitHub App bot) | only that pull request |
| `pr-merged` | `pull_request` | action `closed`, `merged` is true, base is the default branch | **all open** pull requests that target that branch |

`synchronize` fires for every push to the PR branch, also those of the agent itself, so the check runs after
`issue-agent`, `issue-comment-agent` and `pr-comment-agent` without changing them. Both triggers use the template
`pr-conflict-scan` and start the pipeline of the same name, which has one task, `check-pr-conflicts` (no AI):

1. reads `GET /pulls/{n}`; `mergeable` is computed by GitHub asynchronously and is `null` at first, so the task asks again
   every 10 seconds for up to 2 minutes;
2. skips pull requests that are closed, come from a fork or have an untrusted author;
3. starts a `pr-conflict-agent` PipelineRun for every pull request with `mergeable == false`. Its name is
   `pr-conflict-<pr>-<base sha7>-<head sha7>`, so the same state never starts a second run (HTTP 409 is "already started");
4. starts nothing while a run for the same head commit of the pull request is still at work, so several merges in a row do not put one agent
   per merge on the same conflict. When that run pushes, the `synchronize` event starts the check again, and a conflict with
   a newer base branch gets its own run then;
5. after a merge into the base branch, skips pull requests with the label `conflict-unresolved`: the agent had its try and nothing changed in
   the pull request itself.

`pr-conflict-agent` sets the label `conflict-unresolved` when it starts to work and removes it after a push. So it stays when files were left
unresolved, the build was red or the run timed out (the retries of `agent-retry` do not look at it). A push to the pull request starts a new try in spite of the
label, removing the label by hand allows one after the next merge, and the check removes it when the conflict is gone.

The scan creates PipelineRuns through the Kubernetes API, so the template runs it with the service account
`pr-conflict-scheduler` (Role: `create`, `get` and `list` on `pipelineruns`).

`pr-conflict-agent` (`prepare`, `agent`, `verify`, `publish`, `finally: report-failure`) resolves one pull request:

- `prepare` asks the pull request again (open, not a fork, still in conflict), clones the head branch and runs
  `git merge --no-commit --no-ff origin/<base>`. The conflicted files are listed in `/workspace/out/conflicted-files.txt`.
- `agent` resolves the conflict markers through OpenShell like the other agents. It must keep the intent of both sides and
  must not guess: a file it cannot combine with confidence keeps its markers and is explained in the summary. It writes a table
  (file, resolution, why) to `.agent-summary.md`. It cannot commit, push or abort the merge.
- `verify` is the shared `verify-build` task, run on the merge result.
- `publish` pushes **only** when no conflict marker is left and the build is green: it commits the merge (two parents, no
  force-push), pushes the branch and posts the table on the pull request. Otherwise it runs `git merge --abort`, pushes
  nothing and comments with the unresolved files or the build result. A pull request that was merged, closed or pushed to in the
  meantime is left alone.

A push by the agent starts a `synchronize` event and so one more check, which finds no conflict and stops. A failed run is
reported by `report-failure` and retried by `agent-retry` (section 6.9.1). A merge made outside a pull request (a direct push
to the default branch) sends no `pull_request` event and is not handled.

```bash
oc apply -f tekton/serviceaccount-pr-conflict-scheduler.yaml -f tekton/role-pr-conflict-scheduler.yaml -f tekton/rolebinding-pr-conflict-scheduler.yaml
oc apply -f tekton/task-check-pr-conflicts.yaml -f tekton/pipeline-pr-conflict-scan.yaml -f tekton/pipeline-pr-conflict-agent.yaml
oc apply -f tekton/triggerbinding-pr-merged.yaml -f tekton/triggerbinding-pr-changed.yaml -f tekton/triggertemplate-pr-conflict-scan.yaml
oc apply -f tekton/eventlistener-new-issue.yaml -f tekton/cronjob-agent-retry.yaml
```

The GitHub App must be subscribed to the **Pull request** event (section 2.1), otherwise neither trigger receives anything.

## 7. Connect GitHub to the cluster

Get the public URL of the listener:

```bash
oc get route new-issue -n agents -o jsonpath='https://{.spec.host}{"\n"}'
```

In the GitHub App settings (or as a repository webhook) set:

- **Payload URL**: the URL above
- **Content type**: `application/json`
- **Secret**: the value stored in `github-webhook-secret`
- **Events**: Issues, Issue comment, Pull request review, Pull request review comment

Check *Recent deliveries* on GitHub. A `202` means the listener accepted the event; a `4xx`
usually means a wrong secret.

![Recent webhook deliveries on GitHub](docs/images/webhook-deliveries.png)
*Recent deliveries of the app webhook: a green tick means GitHub got a successful response.*

## 8. Try it

1. Open an issue in the repository as an owner or member (for example, "Add a `/health` endpoint").
2. Watch the run:

   ```bash
   oc get pipelinerun -n agents
   tkn pipelinerun logs -f -n agents --last
   ```

3. The issue gets a plan comment, then a pull request and a summary comment appear.

   ![Issue with a plan comment from the bot](docs/images/issue-plan-comment.png)
   *The bot posts the plan as a checklist before it starts the implementation.*

   ![Pull request opened by the bot](docs/images/pull-request-result.png)
   *The resulting pull request: opened by the GitHub App, approved by a human reviewer and then merged.*

4. Comment `@ai please also add a unit test` on the issue, or review the pull request with a
   comment, to trigger the follow-up pipelines.

## 9. Troubleshooting

| Symptom | Check |
|---|---|
| No `PipelineRun` is created | Webhook deliveries on GitHub; `oc logs deployment/el-new-issue -n agents`; the sender's `author_association` and the CEL filter. |
| `fetch-skills` fails | `skills-artifact` reference and registry access; the artifact must contain a `.tar.gz`. |
| `prepare` fails when minting a token | App ID, installation ID, key format of the `github-app` secret; the app must be installed on the repository. |
| `agent` hangs or loops | vLLM health (`oc logs deployment/qwen38-flash -n ai`), context limit, and the 3 hour limit of the step. A small model sometimes needs more explicit `AGENTS.md` rules. |
| Pods stay `Pending` in `ai` | GPU capacity, taints and tolerations, and that the NVIDIA GPU Operator is healthy. |
| `publish` fails on push | App permissions (Contents write), branch protection rules, and that the branch does not already exist. |
| Auto-merge could not be enabled | Repository setting *Allow auto-merge* and branch protection on the base branch. |
| Auto-merge is off and the comment says the build verification failed | `verify` could not make the build pass. The comment shows the end of the build log. Fix it by hand or comment on the pull request. |
| `verify` runs the wrong build | Set the `verify-command` parameter of the pipeline (for example `./gradlew build`, which also needs its hosts in `policy-verify.yaml`), or `skip`. |
| The comment says the build was not verified | The sandbox of the build failed twice: the log of the `verify` step has the reason; check the gateway (`oc -n openshell get pods`). |
| The plan or agent step ends with `Sandbox eo... is not ready` and `The agent did not start` | The shared sandbox of a requirements issue did not start within 10 minutes: `openshell sandbox get <name>` and the events of its pod in `openshell`; often no node has 3 CPU and 10 GiB free (section 6.9.2). Such runs are repeated without using up a retry (section 6.9.1). |
| `TaskRunValidationFailed: more than one PersistentVolumeClaim is bound` | Turn the affinity assistant off: `coschedule: disabled` in the `TektonConfig` (section 1.2). |
| `prepare` fails with `/workspace/repo/.git: Permission denied` | A step still has `workingDir: /workspace/repo`; use `/workspace` and `cd /workspace/repo` in the script (section 6.3). |
| The EventListener pod crash-loops with `cannot list resource "clusterinterceptors"` | Apply `tekton/clusterrolebinding-issue-agent-listener.yaml` (section 6.2). |
| A rerun fails with `pvc ... not found` | You deleted a `PipelineRun` and redelivered the webhook at once. The volume names depend on the run name, so the new run picked up volumes that were then garbage-collected. Delete the run, wait until `oc get pvc -n agents` no longer lists its volumes, then redeliver. |
| `requirements-agent` fails with "The agent did not write a JSON array" | The model ran out of output or time before writing `issues.json`. Check `oc logs <pod> -c step-analyze -n agents` and the generation speed in the vLLM log; the skill asks for a first draft early (section 6.9). |
| The agent step fails with `No active gateway` or a TLS error | The secret `openshell-client-tls` must exist in `agents` (section 6.10) and the gateway pod must be running: `oc -n openshell get pods`. |
| The agent in the sandbox cannot reach the model or a package repository | `policy_denied` in `openshell logs <sandbox> --source sandbox`: add the host and the binary to the policy in `agent-config`; for the model, check `allowed_ips`. |
| Maven fails in the sandbox with `PKIX path building failed` | The endpoint must be `tls: skip` (the JVM does not trust the inspection CA of the sandbox proxy). |
| A webhook redelivery does nothing | The `PipelineRun` of that event already exists (`oc get pipelinerun -n agents`). Delete it to run the event again. |

## 10. Known limitations

- `verify` only runs the build and tests of the repository (Maven by default). It does not replace
  required status checks and reviews through branch protection, and a repository without a
  recognised build is not verified.
- The agent step has a 3 hour limit, but the 3 hours of the whole run are shared with the clone,
  planning, `verify` and `publish`. A run that uses them up is cut off by Tekton before `publish`,
  and then no pull request is created. The `report-failure` comment tells you about it.
- The model context is 128k tokens (`--max-model-len=131072`). It needs enough GPU memory for the KV cache: if
  the pod fails to start or runs out of memory, lower the value in `ai/deployment-qwen38-flash.yaml` and the
  `context` limit in the agent ConfigMap. Long issue threads or large repositories still reduce quality.
- Comments on pull requests that start with `@ai` are not handled by `issue-comment-agent`
  (the trigger skips pull requests). Pull requests are handled by the review triggers.
- The OpenShell sandbox (section 6.10) needs the Agent Sandbox operator and a CNI that enforces `NetworkPolicy`. A sandbox has its own volume, so the repository is uploaded and downloaded
  around the agent run, which adds time for large repositories. The agent always runs in the sandbox; there is no switch to turn it off.

## 11. Possible next steps

Ideas for features and architecture changes, none of them implemented yet.

- **Reviewer agent.** A second agent reviews the pull request before the human does. Splitting
  the roles (planner, implementer, reviewer) usually helps more than a bigger model, and the second
  model in `ai/` (Qwen3 Coder) can take the reviewer role.
- **Self-healing after CI.** `check_run` or `workflow_run` events with a failure start
  `pr-comment-agent` automatically, so the loop "pull request, red CI, fix" closes without a human.
  It needs a limit on the number of automatic attempts per pull request.
- **Preview environments.** `skaffold` and `kubectl` are already in the agent image. An ephemeral
  namespace per pull request with end-to-end tests would be a much stronger check than the build
  alone. It needs a separate service account and RBAC for the agent pods, which is the
  security-sensitive part.
- **Plan approval gate.** For larger issues the agent posts the plan and waits for a label or a
  comment such as `@ai go` before it implements anything. For unclear issues it asks questions
  instead of guessing. A triage step could also reject or split issues that are too big.
- **Evaluation set.** A set of reference issues in the showcase repository, with a measured share of
  runs that end in a green and merged pull request. Without it you cannot tell whether a new model,
  prompt, skill or `AGENTS.md` rule improves the results or breaks them.
- **Model routing.** Simple issues go to a cheaper model and hard ones to a stronger one, based on a
  triage step. An external model could serve as a fallback; a Claude Code variant of the agent
  image already exists.
- **Observability.** vLLM metrics (Prometheus), duration and result of every run (Tekton Results)
  and the share of pull requests merged without changes, in one Grafana dashboard. The last number
  tells whether the factory actually helps.
- **Many repositories.** Per-repository settings (base branch, verify command, model) in one place,
  instead of assuming a single repository and a single stack.
- **Hardening.** OIDC for the OpenShell gateway instead of the shared client certificate, the GitHub token as an
  OpenShell provider so that the plan step's agent never sees it, a `NetworkPolicy` limiting egress of the
  pipeline pods (the sandbox already limits the agent's), image digests instead of `:latest`,
  a signed skills artifact, and secrets from External Secrets or Vault instead of `oc apply`.
