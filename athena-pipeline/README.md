# athena-pipeline

The commands that the Athena pipelines run (Cloud Build steps and Jenkins stages).
They replace the bash scripts in `../jenkins-ai-platform/`, one piece at a time.

```bash
uv sync
uv run pytest
uv run athena --help
```

| Command | Pipeline step | Replaces |
|---|---|---|
| `athena check-commit` | BUILD, before the build: may Control Tower build this commit? | `ct-gate.sh commit` |
| `athena report-build` | BUILD, after the build: digest + eval cases to Control Tower | `build.yaml` step 5 + `ct-gate.sh build` |

Settings come from the environment: `CT_API_URL`, `CT_GATE_MODE` (enforce | advisory),
`CT_STATE_DIR` (default `.ct`), `PIPELINE_RUN_ID`, `DRY_RUN=1`. For a local run as a
pipeline account: `CT_IMPERSONATE_SA=ct-build@<project>.iam.gserviceaccount.com`.

Exit codes: 0 done, 1 bad input, 2 Control Tower said no, 3 Control Tower refused or could
not be asked.

| Module | What it holds |
|---|---|
| `cli.py` | the commands and exit codes, nothing else |
| `settings.py` | every setting, with its default |
| `inputs.py` | checks for commit ids, digests, environment names |
| `control_tower.py` | `ControlTowerClient`: the Control Tower machine API |
| `google_identity.py` | the Google ID token for the pipeline's own account |
| `build_steps.py` | the BUILD pipeline steps |
| `run_state.py` | files one step leaves for the next (`.ct/`) |
| `gcloud.py` | the few gcloud calls, in one place |
