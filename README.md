# jenkins-ai-platform

Jenkins pipelines for the Athena agents. Same structure and file names as the bank's
`aipc/jenkins-ai-platform`, with GitHub as the code host and the Control Tower checks added.
Control Tower decides; these pipelines only ask, build, open PRs and (later) deploy.

## Layout
| Path | What it is |
|---|---|
| `Jenkinsfile-cloudrun-service-build` | DEV build entry: tag `X.Y.Z-dev` on an app repo |
| `prod/Jenkinsfile-cloudrun-service-build` | PROD entry: tag `X.Y.Z`; promotes the tested image, no build |
| `pipelines/cloudrun/servicePipeline.groovy` | orchestrator: image, then image PR, then commit status |
| `pipelines/build/BuildPackPipeline.groovy` | checkout, Control Tower commit check, IAST (optional), `pack build`, build report |
| `pipelines/pr/cloudrun.groovy` | image PR on the env config repo; pins the image **by digest** |
| `pipelines/utilities/installIASTSeeker.groovy`, `iast_pyproject.py` | optional IAST Seeker (bank feature) |
| `shared-library/vars/` | `gitCheckoutTag`, `dockerLogin`, `githubCommitStatus` |
| `athena-pipeline/` | Python CLI: `athena check-commit`, `athena report-build` (Control Tower client) |

## Build flow
```
tag 1.1.0-dev on greeter-agent ──GitHub webhook──▶ relay ──▶ Jenkins (Generic Webhook Trigger)
  Jenkinsfile-cloudrun-service-build            regex: push, not deleted, refs/tags/X.Y.Z-dev
  └─ servicePipeline.groovy
     ├─ BuildPackPipeline.groovy
     │   ├─ gitCheckoutTag → ./app, commit id, GitHub status "pending"
     │   ├─ athena check-commit      Control Tower: is this the recorded commit? no → stop
     │   ├─ (IAST Seeker, optional)
     │   ├─ pack build --publish     <app>:1.1.0-dev, <app>:latest, cache <app>:cache
     │   └─ athena report-build      digest + commit + evals/cases.yaml → Control Tower
     ├─ pr/cloudrun.groovy           PR on cloudrun-athena-dev: <app>/service.yaml → <app>@sha256:…
     └─ GitHub status "success" / "failure"
tag 1.1.0 → prod/Jenkinsfile-cloudrun-service-build: same, but Control Tower returns the tested
digest ("reuse"), nothing is built, and the PR goes to cloudrun-athena-prod.
```

## What Jenkins needs
- Plugins: Pipeline, Git, Generic Webhook Trigger, Pipeline Utility Steps (`readJSON`),
  Credentials Binding, Workspace Cleanup.
- Global pipeline library `shared-library`: this repository, library path `shared-library/`.
- Credential `github-token` (secret text): may read the app repos, push branches and open PRs
  on the config repos, and set commit statuses.
- Agent `athena-aiplatform-nonprod` (build): runs as `ct-build`; has git, docker, pack, uv,
  yq, jq, gcloud. The deploy agent `athena-deploy-nonprod` (`ct-deploy-stg`) comes with the
  deploy pipelines.
- One pipeline job per entry file (Script Path = the file). The GitHub webhook URL on the app
  repo: `<relay>/generic-webhook-trigger/invoke?token=<job name>&appName=<app>`.

## Changes against the bank's files
| Bank | Here | Why |
|---|---|---|
| Bitbucket webhook fields, PR API, build status | GitHub push event, GitHub PR API, commit status | the code host is GitHub |
| image pinned by tag | image pinned by digest | the deploy gate deploys only reported images |
| no check before the build | `athena check-commit` | only the recorded (testing) or approved (production) commit |
| no record of the build | `athena report-build` | digest ↔ commit ↔ eval cases in Control Tower |
| production builds again | production reuses the tested digest | the image that passed testing goes live |
| app checked out over the pipelines checkout | app checked out into `./app` | the pipelines folder (and the CLI) stay in place |
| IAST: inline Python in a heredoc | `iast_pyproject.py` + tests | readable, and fixes the `seeker-agent>=1` duplicate |
| `models.lock.json` build token, Artifactory login | not carried over yet | the Athena agents do not use them; add when needed |

## Local checks
```bash
uv run --no-project --with tomlkit --with pytest pytest pipelines/utilities
(cd athena-pipeline && uv run pytest)
```
