"""athena: the commands that the pipelines run.

    athena check-commit  --env dev --app aix-agent-greeter --commit <40 hex> [--ref refs/tags/...]
    athena report-build  --env dev --app aix-agent-greeter --commit <40 hex> --tag staging-v1.0.0
                         --image <registry>/<app>:<tag> --cases-bucket <bucket>
                         [--cases evals/cases.yaml]
    athena check-deploy  --env dev --app aix-agent-greeter --config-dir config
                         [--config-commit <sha>]
    athena deploy        --env dev --app aix-agent-greeter --config-dir config
                         [--parking-image <registry>/parking@sha256:...]
    athena set-identity  --env dev --app aix-agent-greeter --record ct-record.json
                         --config-repo https://github.com/<owner>/cloudrun-athena-dev.git
    athena report-environment --env dev --app aix-agent-greeter --record ct-record.json
                         [--iac-commit <sha>]

Exit codes: 0 done, 1 bad input or a gcloud/GitHub call failed, 2 Control Tower said no,
3 Control Tower refused or could not be asked. In advisory mode (CT_GATE_MODE=advisory)
2 and 3 become a warning.
"""

import argparse
import sys
from pathlib import Path

import httpx

from athena_pipeline import build_steps, deploy_steps, iac_steps
from athena_pipeline.control_tower import Blocked, ControlTowerClient, ControlTowerError
from athena_pipeline.gcloud import GcloudError
from athena_pipeline.github import GitHubClient, GitHubError
from athena_pipeline.inputs import BadInput
from athena_pipeline.settings import Settings

EXIT_DONE = 0
EXIT_BAD_INPUT = 1
EXIT_BLOCKED = 2
EXIT_REFUSED = 3


def main(argv: list[str] | None = None, http: httpx.Client | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        settings = Settings.from_env()
    except ValueError as error:
        return _fail(EXIT_BAD_INPUT, str(error))
    try:
        ct = ControlTowerClient(settings, http)
        args.run(args, ct, settings)
    except (BadInput, GcloudError, GitHubError) as error:
        return _fail(EXIT_BAD_INPUT, str(error))
    except Blocked as error:
        return _stop(settings, EXIT_BLOCKED, str(error))
    except ControlTowerError as error:
        return _stop(settings, EXIT_REFUSED, str(error))
    return EXIT_DONE


def _check_commit(args: argparse.Namespace, ct: ControlTowerClient, settings: Settings) -> None:
    build_steps.check_commit(
        ct, settings, env=args.env, app=args.app, commit=args.commit, git_ref=args.ref
    )


def _report_build(args: argparse.Namespace, ct: ControlTowerClient, settings: Settings) -> None:
    build_steps.report_build(
        ct,
        settings,
        env=args.env,
        app=args.app,
        commit=args.commit,
        tag=args.tag,
        image=args.image,
        cases_file=Path(args.cases),
        cases_bucket=args.cases_bucket,
    )


def _check_deploy(args: argparse.Namespace, ct: ControlTowerClient, settings: Settings) -> None:
    deploy_steps.check_deploy(
        ct,
        settings,
        env=args.env,
        app=args.app,
        config_dir=Path(args.config_dir),
        config_commit=args.config_commit,
    )


def _deploy(args: argparse.Namespace, ct: ControlTowerClient, settings: Settings) -> None:
    deploy_steps.deploy(
        ct,
        settings,
        env=args.env,
        app=args.app,
        config_dir=Path(args.config_dir),
        parking_image=args.parking_image,
    )


def _set_identity(args: argparse.Namespace, ct: ControlTowerClient, settings: Settings) -> None:
    iac_steps.set_identity(
        GitHubClient(http=ct.http),
        settings,
        env=args.env,
        app=args.app,
        record_file=Path(args.record),
        config_repo_url=args.config_repo,
    )


def _report_environment(
    args: argparse.Namespace, ct: ControlTowerClient, settings: Settings
) -> None:
    iac_steps.report_environment(
        ct,
        settings,
        env=args.env,
        app=args.app,
        record_file=Path(args.record),
        iac_commit=args.iac_commit,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="athena", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    check = commands.add_parser("check-commit", help="ask Control Tower before a build")
    _common(check)
    check.add_argument("--ref", help="the Git ref, for example refs/tags/staging-v1.0.0")
    check.set_defaults(run=_check_commit)

    report = commands.add_parser("report-build", help="report the built image to Control Tower")
    _common(report)
    report.add_argument("--tag", help="the image tag, for example staging-v1.0.0")
    report.add_argument(
        "--image", required=True, help="<registry>/<app>:<tag> to read the digest of"
    )
    report.add_argument("--cases", default="evals/cases.yaml", help="the eval cases file")
    report.add_argument("--cases-bucket", required=True, help="bucket for the eval cases")
    report.set_defaults(run=_report_build)

    gate = commands.add_parser(
        "check-deploy", help="read the live IAM and ask the Control Tower gate before a deploy"
    )
    _target(gate)
    gate.add_argument("--config-commit", help="the config repository commit being deployed")
    gate.set_defaults(run=_check_deploy)

    deploy = commands.add_parser(
        "deploy", help="deploy the allowed revision, report it, wait for Control Tower"
    )
    _target(deploy)
    deploy.add_argument(
        "--parking-image",
        default="",
        help="first production deploy only: the parking image, by digest",
    )
    deploy.set_defaults(run=_deploy)

    identity = commands.add_parser(
        "set-identity", help="write the Terraform account + key secret into the app manifest"
    )
    _env_and_app(identity)
    identity.add_argument("--record", required=True, help="terraform output -json ct_record")
    identity.add_argument(
        "--config-repo", required=True, help="GitHub URL of the config repo (cloudrun-athena-<env>)"
    )
    identity.set_defaults(run=_set_identity)

    record = commands.add_parser(
        "report-environment", help="send the Terraform values to Control Tower (a proposal)"
    )
    _env_and_app(record)
    record.add_argument("--record", required=True, help="terraform output -json ct_record")
    record.add_argument("--iac-commit", help="the Terraform repository commit that was applied")
    record.set_defaults(run=_report_environment)
    return parser


def _common(command: argparse.ArgumentParser) -> None:
    _env_and_app(command)
    command.add_argument("--commit", required=True, help="the full 40-character Git commit ID")


def _target(command: argparse.ArgumentParser) -> None:
    _env_and_app(command)
    command.add_argument(
        "--config-dir",
        required=True,
        help="the checked-out config repository (cloudrun-athena-<env>)",
    )


def _env_and_app(command: argparse.ArgumentParser) -> None:
    command.add_argument("--env", required=True, choices=["dev", "uat", "prod"])
    command.add_argument("--app", required=True, help="for example aix-agent-greeter")


def _fail(code: int, message: str) -> int:
    sys.stdout.flush()  # keep the step's log lines before the error line
    print(f"ERROR: {message}", file=sys.stderr)
    return code


def _stop(settings: Settings, code: int, message: str) -> int:
    """Block in enforce mode. Only warn in advisory mode."""
    if settings.gate_mode == "advisory":
        print(f"WARNING (advisory mode, not blocking): {message}", file=sys.stderr)
        return EXIT_DONE
    return _fail(code, message)


if __name__ == "__main__":
    sys.exit(main())
