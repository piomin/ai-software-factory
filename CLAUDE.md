# ai-software-factory

## Installing the factory

For any request to install, deploy, set up, rebuild or move the factory (cluster, operators, GPU node, model, OpenShell, pipelines, secrets), **use
`install/README.md`**. Read it completely before you run anything, and begin with its **Intake** section:

1. find out whether a cluster exists and is ready (`oc`, read-only) or whether you have to create one on AWS (ROSA); if it is unclear, ask,
2. ask the user for the secrets and the choices (GitHub App ID, installation ID and private key, or a GitHub token and then create the app; Hugging Face token; repository; agent; images; model),
3. verify what you were given,
4. show a summary and wait for a confirmation.

Only then pick the phases. Do not create or change anything on AWS, the cluster or GitHub before the Intake is confirmed, and do not guess a missing secret.

The top-level `README.md` describes the factory itself; `install/README.md` points to its sections 2 to 7 for the GitHub App, the secrets, the pipelines and the listener.
Never write a secret (token, private key, kubeadmin password) to a file in this repository or to a commit.
