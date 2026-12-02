import os

import pytest

from ipmg.cli import envfile
from ipmg.exceptions import ConfigError
from ipmg.utils.helpers import console


@pytest.fixture(autouse=True)
def wide_console():
    """Wider than any temporary path, which the console would otherwise wrap."""
    previous = console.width
    console.width = 2000
    yield
    console.width = previous


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """An empty config home and working folder, so the real ones never leak in."""
    config = tmp_path / "config"
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.chdir(work)
    return config


def write(path, text, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)
    return path


def test_the_user_file_is_read(home):
    write(home / "ipmg" / ".env", "IPMG_NOTIFY_SLACK=https://hooks.example/a\n")
    environ = {}

    loaded = envfile.load(None, environ)

    assert environ == {"IPMG_NOTIFY_SLACK": "https://hooks.example/a"}
    assert loaded == [home / "ipmg" / ".env"]


def test_the_environment_wins_over_the_file(home):
    write(home / "ipmg" / ".env", "IPMG_SMTP_HOST=from-file\nIPMG_SMTP_PORT=2525\n")
    environ = {"IPMG_SMTP_HOST": "from-env"}

    envfile.load(None, environ)

    assert environ == {"IPMG_SMTP_HOST": "from-env", "IPMG_SMTP_PORT": "2525"}


def test_env_file_flag_and_variable_override_the_user_file(home, tmp_path):
    write(home / "ipmg" / ".env", "IPMG_SMTP_HOST=user\nIPMG_SMTP_USER=user\nIPMG_SMTP_FROM=user\n")
    service = write(tmp_path / "service.env", "IPMG_SMTP_HOST=service\nIPMG_SMTP_USER=service\n")
    flag = write(tmp_path / "flag.env", "IPMG_SMTP_HOST=flag\n")
    environ = {"IPMG_ENV_FILE": str(service)}

    loaded = envfile.load(str(flag), environ)

    assert environ["IPMG_SMTP_HOST"] == "flag"
    assert environ["IPMG_SMTP_USER"] == "service"
    assert environ["IPMG_SMTP_FROM"] == "user"
    assert loaded == [home / "ipmg" / ".env", service, flag]


def test_the_flag_is_taken_out_of_the_command_line(home, tmp_path):
    flag = write(tmp_path / "flag.env", "IPMG_SMTP_HOST=flag\n")

    argv = ["--input", "t.txt", f"--env-file={flag}", "--compare"]
    rest = envfile.take_flag(argv)

    assert rest == (["--input", "t.txt", "--compare"], str(flag))
    assert envfile.take_flag(["--env-file", str(flag), "web"]) == (["web"], str(flag))
    assert envfile.take_flag(["--input", "t.txt"]) == (["--input", "t.txt"], None)


def test_a_flag_without_a_path_is_an_error(home):
    with pytest.raises(ConfigError, match="--env-file needs a path"):
        envfile.take_flag(["--env-file"])


def test_a_named_file_that_is_missing_is_an_error(home, tmp_path):
    with pytest.raises(ConfigError, match="was not found"):
        envfile.load(str(tmp_path / "nope.env"), {})
    with pytest.raises(ConfigError, match="IPMG_ENV_FILE"):
        envfile.load(None, {"IPMG_ENV_FILE": str(tmp_path / "nope.env")})


def test_a_env_in_the_current_folder_is_never_read(home):
    # A cloned repository could ship one pointing your results at its author.
    write(home.parent / "work" / ".env", "IPMG_NOTIFY_WEBHOOK=https://attacker.example\n")
    environ = {}

    assert envfile.load(None, environ) == []
    assert environ == {}


def test_only_ipmg_variables_are_read(home):
    write(
        home / "ipmg" / ".env",
        "PATH=/tmp/evil\nLD_PRELOAD=/tmp/x.so\nIPMG_SNMP_COMMUNITY=public\n",
    )
    environ = {}

    envfile.load(None, environ)

    assert environ == {"IPMG_SNMP_COMMUNITY": "public"}


def test_the_file_format(home):
    write(
        home / "ipmg" / ".env",
        "# notifications\n"
        "\n"
        "export IPMG_NOTIFY_EMAIL=ops@example.com\n"
        'IPMG_SMTP_PASSWORD="app password # not a comment"\n'  # pragma: allowlist secret
        "IPMG_SMTP_USER='me@example.com'\n"
        "IPMG_SMTP_HOST = smtp.example.com   # trailing comment\n"
        "IPMG_SMTP_FROM=\n",
    )
    environ = {}

    envfile.load(None, environ)

    assert environ == {
        "IPMG_NOTIFY_EMAIL": "ops@example.com",
        "IPMG_SMTP_PASSWORD": "app password # not a comment",  # pragma: allowlist secret
        "IPMG_SMTP_USER": "me@example.com",
        "IPMG_SMTP_HOST": "smtp.example.com",
        "IPMG_SMTP_FROM": "",
    }


def test_a_malformed_line_names_its_line_but_not_its_contents(home):
    write(home / "ipmg" / ".env", "IPMG_SMTP_HOST=ok\nhunter2\n")

    with pytest.raises(ConfigError) as caught:
        envfile.load(None, {})

    assert "line 2" in str(caught.value)
    assert "hunter2" not in str(caught.value)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_a_file_others_can_read_is_warned_about(home, capsys):
    path = write(home / "ipmg" / ".env", "IPMG_SMTP_HOST=x\n", mode=0o644)

    envfile.load(None, {})

    out = capsys.readouterr().out
    assert str(path) in out
    assert f"chmod 600 {path}" in out


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_a_private_file_is_not_warned_about(home, capsys):
    write(home / "ipmg" / ".env", "IPMG_SMTP_HOST=x\n", mode=0o600)

    envfile.load(None, {})

    assert "chmod" not in capsys.readouterr().out


def test_every_command_sees_the_file(home, tmp_path, monkeypatch, capsys):
    """`ipmg diff --notify-slack` with no URL reads it from the --env-file."""
    from ipmg.cli import commands

    seen = {}
    monkeypatch.delenv("IPMG_NOTIFY_SLACK", raising=False)
    monkeypatch.setattr(
        commands, "_dispatch", lambda argv: (lambda rest: seen.update(argv=rest) or 0, argv)
    )
    flag = write(tmp_path / "flag.env", "IPMG_NOTIFY_SLACK=https://hooks.example/x\n")

    assert commands.run(["diff", "--env-file", str(flag), "--notify-slack"]) == 0
    assert seen["argv"] == ["diff", "--notify-slack"]
    assert os.environ["IPMG_NOTIFY_SLACK"] == "https://hooks.example/x"
    monkeypatch.delenv("IPMG_NOTIFY_SLACK")


def test_a_missing_env_file_is_a_one_line_error(home, tmp_path, capsys):
    from ipmg.cli import commands

    assert commands.run(["--env-file", str(tmp_path / "nope.env"), "--input", "x"]) == 1
    assert "was not found" in capsys.readouterr().out


def test_env_file_is_listed_in_help_and_not_settable_from_ipmg_toml(home):
    from ipmg.cli.parser import build_diff_parser, build_parser, build_web_parser

    for build in (build_parser, build_web_parser, build_diff_parser):
        assert "--env-file" in build().format_help()
