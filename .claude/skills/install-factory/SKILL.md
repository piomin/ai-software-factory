---
name: install-factory
description: Install the AI Software Factory on OpenShift. Starts with the Intake (cluster check, questions, verification, confirmation) from install/README.md.
disable-model-invocation: true
---

Install the factory by following `install/README.md`. Read it completely, then start with its **Intake** section:

1. step 1: is there a cluster and is it ready, or do you have to create one (read-only checks, one verdict),
2. step 2: ask the user for the choices and the secrets in one batch, with `AskUserQuestion` for the choices,
3. step 3: verify what was given (read-only),
4. step 4: show the summary and wait for an explicit yes.

Change nothing on AWS, the cluster or GitHub before step 4 is confirmed. Never write a secret (token, private key, password) to a file in this repository or to a commit,
and do not print one back. Then run only the phases the summary lists, and keep the *Run log* in `install/README.md` up to date (ids and names only).
