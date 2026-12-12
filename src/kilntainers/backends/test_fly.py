"""Unit tests for the Fly Machines backend (no Fly account required)."""

import json
import os
import shlex
from unittest.mock import AsyncMock

import pytest

from kilntainers.backends.base import ExecRequest
from kilntainers.backends.fly import (
    COMPUTER_ID_METADATA,
    IMAGE_METADATA,
    TEMPORARY_METADATA,
    FlyBackend,
    FlyBackendConfig,
    FlySandbox,
    _FlySandboxState,
)
from kilntainers.errors import BackendError


def machine_row(
    computer_id: str = "dev-box",
    *,
    temporary: bool = False,
    state: str = "started",
) -> dict[str, object]:
    return {
        "id": "e286de3f123456",
        "name": computer_id,
        "state": state,
        "created_at": "2026-08-12T12:00:00Z",
        "config": {
            "metadata": {
                COMPUTER_ID_METADATA: computer_id,
                TEMPORARY_METADATA: str(temporary).lower(),
                IMAGE_METADATA: "debian:bookworm-slim",
            }
        },
    }


@pytest.mark.asyncio
async def test_validate_installs_cli_and_creates_default_app(
    monkeypatch, tmp_path
) -> None:
    backend = FlyBackend(FlyBackendConfig(app=None, token=None))
    calls: list[tuple[str, ...]] = []

    monkeypatch.setenv("KILNTAINERS_FLY_STATE_FILE", str(tmp_path / "fly.json"))
    monkeypatch.setattr(
        "kilntainers.backends.fly.ensure_flyctl", lambda command: "/tools/flyctl"
    )

    async def fake_run(*args, **kwargs):
        calls.append(args)
        if args[:2] == ("apps", "list"):
            return 0, b"[]", b""
        if args[:2] == ("orgs", "list"):
            return 0, b'{"personal":"account@example.com"}', b""
        if args[:2] == ("apps", "create"):
            return 0, b'{"Name":"generated-fly-app"}', b""
        if args[:2] == ("machine", "list"):
            return 0, b"[]", b""
        return 0, b"{}", b""

    monkeypatch.setattr(backend, "_run_fly", fake_run)
    await backend.validate()

    assert backend.app == "generated-fly-app"
    assert backend._fly_cli == "/tools/flyctl"
    assert ("apps", "create", "--generate-name", "--org", "personal", "--json", "--yes") in calls
    assert json.loads((tmp_path / "fly.json").read_text()) == {
        "app": "generated-fly-app"
    }


@pytest.mark.asyncio
async def test_validate_explains_one_time_login(monkeypatch) -> None:
    backend = FlyBackend(FlyBackendConfig(app=None, token=None))
    monkeypatch.setattr(
        "kilntainers.backends.fly.ensure_flyctl", lambda command: "/tools/flyctl"
    )

    async def fake_run(*args, **kwargs):
        if args[:2] == ("auth", "whoami"):
            return 1, b"", b"not logged in"
        return 0, b"{}", b""

    monkeypatch.setattr(backend, "_run_fly", fake_run)
    with pytest.raises(BackendError, match="/tools/flyctl auth login"):
        await backend.validate()


@pytest.mark.asyncio
async def test_list_computers_filters_to_owned_metadata(monkeypatch) -> None:
    backend = FlyBackend(FlyBackendConfig(app="sandbox-app", token="token"))
    backend._validated = True

    async def fake_rows():
        return [machine_row(), {"id": "host", "state": "started", "config": {}}]

    monkeypatch.setattr(backend, "_list_machine_rows", fake_rows)
    computers = await backend.list_computers()

    assert len(computers) == 1
    assert computers[0].computer_id == "dev-box"
    assert computers[0].temporary is False
    assert computers[0].backend == "fly"


@pytest.mark.asyncio
async def test_create_permanent_machine_uses_persistent_rootfs(monkeypatch) -> None:
    backend = FlyBackend(FlyBackendConfig(app="sandbox-app", token="token"))
    calls: list[tuple[str, ...]] = []
    created = False

    async def fake_run(*args, **kwargs):
        nonlocal created
        calls.append(args)
        if args[:2] == ("machine", "run"):
            created = True
        return 0, b"", b""

    async def fake_rows():
        return [machine_row()] if created else []

    async def ready(self):
        return None

    monkeypatch.setattr(backend, "_run_fly", fake_run)
    monkeypatch.setattr(backend, "_list_machine_rows", fake_rows)
    monkeypatch.setattr(FlySandbox, "_verify_readiness", ready)

    sandbox = await backend._create_sandbox(
        computer_id="dev-box",
        temporary=False,
    )

    run_call = next(call for call in calls if call[:2] == ("machine", "run"))
    assert "--rootfs-persist" in run_call
    assert run_call[run_call.index("--rootfs-persist") + 1] == "always"
    assert run_call[run_call.index("--restart") + 1] == "always"
    assert "--rm" not in run_call
    assert sandbox.computer_id == "dev-box"
    assert sandbox.temporary is False


@pytest.mark.asyncio
async def test_create_removes_machine_when_readiness_fails(monkeypatch) -> None:
    backend = FlyBackend(FlyBackendConfig(app="sandbox-app", token="token"))
    created = False
    destroyed = False

    async def fake_run(*args, **kwargs):
        nonlocal created, destroyed
        if args[:2] == ("machine", "run"):
            created = True
        if args[:2] == ("machine", "destroy"):
            destroyed = True
        return 0, b"", b""

    async def fake_rows():
        return [machine_row()] if created and not destroyed else []

    async def not_ready(self):
        raise BackendError("readiness failed")

    monkeypatch.setattr(backend, "_run_fly", fake_run)
    monkeypatch.setattr(backend, "_list_machine_rows", fake_rows)
    monkeypatch.setattr(FlySandbox, "_verify_readiness", not_ready)

    with pytest.raises(BackendError, match="readiness failed"):
        await backend._create_sandbox(computer_id="dev-box", temporary=False)

    assert destroyed is True


@pytest.mark.asyncio
async def test_fly_exec_parses_machine_json(monkeypatch) -> None:
    backend = FlyBackend(FlyBackendConfig(app="sandbox-app", token="token"))
    sandbox = FlySandbox(
        backend,
        _FlySandboxState(
            machine_id="e286de3f123456",
            computer_id="dev-box",
            temporary=False,
            image="debian:bookworm-slim",
        ),
    )
    calls: list[tuple[str, ...]] = []

    async def fake_run(*args, **kwargs):
        calls.append(args)
        return (
            0,
            json.dumps({"exit_code": 7, "stdout": "out\n", "stderr": "err\n"}).encode(),
            b"",
        )

    monkeypatch.setattr(backend, "_run_fly", fake_run)
    result = await sandbox.exec(
        ExecRequest(command="echo test", timeout=30, output_limit=4096)
    )

    assert result.exit_code == 7
    assert result.stdout == "out\n"
    assert result.stderr == "err\n"
    assert calls[0][:2] == ("machine", "exec")
    assert "/bin/bash -lc" in calls[0][-1]


def test_remote_command_supports_workdir_args_and_stdin() -> None:
    backend = FlyBackend(FlyBackendConfig(app="sandbox-app", token="token"))
    sandbox = FlySandbox(
        backend,
        _FlySandboxState(
            machine_id="machine",
            computer_id="dev-box",
            temporary=True,
            image="debian:bookworm-slim",
        ),
    )
    command = sandbox._remote_command(
        ExecRequest(
            args=["cat", "file with spaces"],
            stdin="hello",
            working_directory="/workspace dir",
            timeout=30,
            output_limit=4096,
        )
    )
    argv = shlex.split(command)
    assert argv[:2] == ["/bin/bash", "-lc"]
    assert argv[2].startswith("cd -- '/workspace dir' && printf %s ")
    assert "base64 -d" in argv[2]
    assert "cat 'file with spaces'" in argv[2]


@pytest.mark.asyncio
async def test_validate_accepts_app_scoped_deploy_token(monkeypatch) -> None:
    backend = FlyBackend(FlyBackendConfig(app="sandbox-app", token="deploy-token"))
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        "kilntainers.backends.fly.ensure_flyctl", lambda command: "/tools/flyctl"
    )

    async def fake_run(*args, **kwargs):
        calls.append(args)
        if args[:2] == ("apps", "list"):
            raise BackendError("unauthorized")
        if args[:2] == ("machine", "list"):
            return 0, b"[]", b""
        return 0, b"{}", b""

    monkeypatch.setattr(backend, "_run_fly", fake_run)
    await backend.validate()

    assert backend.app == "sandbox-app"
    assert not any(call[:2] == ("apps", "list") for call in calls)


@pytest.mark.asyncio
async def test_validate_reports_a_named_app_without_access(monkeypatch) -> None:
    backend = FlyBackend(FlyBackendConfig(app="sandbox-app", token="deploy-token"))
    monkeypatch.setattr(
        "kilntainers.backends.fly.ensure_flyctl", lambda command: "/tools/flyctl"
    )

    async def fake_run(*args, **kwargs):
        if args[:2] == ("machine", "list"):
            raise BackendError("unauthorized")
        return 0, b"{}", b""

    monkeypatch.setattr(backend, "_run_fly", fake_run)
    with pytest.raises(BackendError, match="not visible to the current account"):
        await backend.validate()


def test_fly_environment_disables_updates_only_in_child(monkeypatch) -> None:
    monkeypatch.setenv("FLY_UPDATE_CHECK", "1")
    monkeypatch.setenv("FLY_NO_UPDATE_CHECK", "0")
    monkeypatch.setenv("FLY_API_TOKEN", "inherited-token")
    backend = FlyBackend(FlyBackendConfig(token="configured-token"))

    env = backend._fly_env()

    assert env["FLY_NO_UPDATE_CHECK"] == "1"
    assert "FLY_UPDATE_CHECK" not in env
    assert env["FLY_API_TOKEN"] == "configured-token"
    assert os.environ["FLY_NO_UPDATE_CHECK"] == "0"
    assert os.environ["FLY_UPDATE_CHECK"] == "1"
    assert os.environ["FLY_API_TOKEN"] == "inherited-token"


@pytest.mark.asyncio
async def test_missing_cached_executable_is_resolved_before_retry(monkeypatch) -> None:
    backend = FlyBackend(FlyBackendConfig())
    backend._fly_cli = "/old/flyctl"
    resolved_commands = []

    def resolve(command):
        resolved_commands.append(command)
        return "/repaired/flyctl"

    process = AsyncMock(returncode=0)
    process.communicate.return_value = (b"created", b"")
    launch = AsyncMock(side_effect=[FileNotFoundError(), process])
    monkeypatch.setattr("kilntainers.backends.fly.ensure_flyctl", resolve)
    monkeypatch.setattr("kilntainers.backends.fly.asyncio.create_subprocess_exec", launch)

    assert await backend._run_fly("machine", "run") == (0, b"created", b"")
    assert resolved_commands == ["fly"]
    assert launch.call_args_list[0].args == ("/old/flyctl", "machine", "run")
    assert launch.call_args_list[1].args == ("/repaired/flyctl", "machine", "run")
    assert backend._fly_cli == "/repaired/flyctl"
    process.communicate.assert_awaited_once()


@pytest.mark.asyncio
async def test_missing_executable_retries_only_once(monkeypatch) -> None:
    backend = FlyBackend(FlyBackendConfig())
    launch = AsyncMock(side_effect=FileNotFoundError())
    monkeypatch.setattr(
        "kilntainers.backends.fly.ensure_flyctl", lambda command: "/missing/flyctl"
    )
    monkeypatch.setattr("kilntainers.backends.fly.asyncio.create_subprocess_exec", launch)

    with pytest.raises(BackendError, match=r"/missing/flyctl.*was not found"):
        await backend._run_fly("machine", "run")
    assert launch.await_count == 2


@pytest.mark.asyncio
async def test_failed_fly_command_is_not_retried(monkeypatch) -> None:
    backend = FlyBackend(FlyBackendConfig())
    process = AsyncMock(returncode=1)
    process.communicate.return_value = (b"", b"server rejected request")
    launch = AsyncMock(return_value=process)
    monkeypatch.setattr("kilntainers.backends.fly.asyncio.create_subprocess_exec", launch)

    with pytest.raises(BackendError, match="server rejected request"):
        await backend._run_fly("machine", "run")
    launch.assert_awaited_once()
