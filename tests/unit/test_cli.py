from typer.testing import CliRunner

from bugaboo.cli.main import EXIT_NOT_IMPLEMENTED, app

runner = CliRunner()


def test_help_lists_required_subcommands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in ("run", "verify", "replay", "kill", "watch"):
        assert cmd in result.output


def test_stub_exits_with_not_implemented_code() -> None:
    result = runner.invoke(app, ["replay", "run-x", "--llm-replay"])
    assert result.exit_code == EXIT_NOT_IMPLEMENTED
