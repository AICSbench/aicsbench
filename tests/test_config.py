import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from aicsbench.config import (
    AgentSelection,
    ExperimentConfig,
    McpServerConfig,
    SpecCatalog,
    StackSpec,
    ToolingConfig,
    load_task,
)
from aicsbench.config.settings import PlatformSettings
from aicsbench.errors import ConfigurationError
from aicsbench.models import ToolingMode

STACK = dict(
    id="fastapi",
    language="python",
    language_version="3.12",
    framework="fastapi",
    framework_version="0.115",
)


def test_catalog_loads_examples(settings: PlatformSettings) -> None:
    catalog = SpecCatalog(settings)
    assert {"fastapi", "laravel", "express"} <= set(catalog.stacks())
    task = catalog.get_task("task-management-api")
    assert task.source_dir is not None
    assert all(catalog.get_stack(s) for s in task.supported_stacks)
    shortener = catalog.get_task("url-shortener-api")
    assert all(catalog.get_stack(s) for s in shortener.supported_stacks)
    assert shortener.acceptance_tests.suite is not None


def test_unknown_task_lists_known(settings: PlatformSettings) -> None:
    with pytest.raises(ConfigurationError, match="task-management-api"):
        SpecCatalog(settings).get_task("nope")


@pytest.mark.parametrize("image", ["python", "python:latest", "localhost:5000/python"])
def test_stack_image_must_be_pinned(image: str) -> None:
    with pytest.raises(ValidationError, match="pinned"):
        StackSpec(**STACK, image=image)


@pytest.mark.parametrize("image", ["python:3.12.7-slim", "ghcr.io/x/y:1.0", "python@sha256:abc"])
def test_stack_pinned_images_accepted(image: str) -> None:
    assert StackSpec(**STACK, image=image).image == image


def test_stack_needs_image_or_dockerfile() -> None:
    with pytest.raises(ValidationError, match="image' or 'dockerfile"):
        StackSpec(**STACK)


def test_unknown_keys_rejected() -> None:
    with pytest.raises(ValidationError):
        StackSpec(**STACK, image="python:3.12", imagee="typo")


def test_prompt_rendering(settings: PlatformSettings) -> None:
    task = SpecCatalog(settings).get_task("task-management-api")
    prompt = task.render_prompt(
        dict(
            language="python",
            language_version="3.12",
            framework="fastapi",
            framework_version="0.115",
            workdir="/workspace",
            environment_notes="- Postgres at host postgres",
        )
    )
    assert "fastapi 0.115" in prompt and "POST /projects creates a project" in prompt
    assert "Environment:\n- Postgres at host postgres" in prompt
    assert "sh start.sh" in prompt
    with pytest.raises(KeyError):
        task.render_prompt({})


def test_extend_mode_requires_template(tmp_path: Path) -> None:
    f = tmp_path / "task.yaml"
    f.write_text(
        "id: t\nname: T\ndescription: d\nfunctional_requirements: [a]\n"
        "prompt_template: x\nsupported_stacks: [fastapi]\n"
        "acceptance_tests: {command: [pytest]}\n"
        "initial_state: {mode: extend_existing}\n"
    )
    with pytest.raises(ConfigurationError, match="template"):
        load_task(f)


def test_acceptance_defaults_and_stack_source_dir(settings: PlatformSettings) -> None:
    catalog = SpecCatalog(settings)
    spec = catalog.get_task("task-management-api").acceptance_tests
    assert spec.app_start_command == ["sh", "start.sh"] and spec.app_port == 8000
    assert "--junitxml=/results/junit.xml" in spec.command
    stack = catalog.get_stack("fastapi")
    assert stack.source_dir is not None
    assert stack.resolve(Path("x/Dockerfile")) == stack.source_dir / "x/Dockerfile"


def test_agent_selection_parse() -> None:
    assert AgentSelection.parse("claude:some-model").model == "some-model"
    assert AgentSelection.parse("codex").model is None


def test_experiment_rejects_duplicates_and_excess_parallelism() -> None:
    base = dict(task="t", agents=[AgentSelection(agent="a")], stacks=["s"])
    with pytest.raises(ValidationError):
        ExperimentConfig(**{**base, "stacks": ["s", "s"]})
    with pytest.raises(ValidationError):
        ExperimentConfig(**{**base, "agents": [AgentSelection(agent="a")] * 2})
    assert ExperimentConfig(**base, max_parallel=2).max_parallel == 2
    with pytest.raises(ValidationError):
        ExperimentConfig(**base, max_parallel=9)


def test_mcp_only_in_best_ecosystem_mode() -> None:
    server = McpServerConfig(name="docs", url="https://example.invalid/mcp")
    with pytest.raises(ValidationError):
        ToolingConfig(mode=ToolingMode.STANDARD, mcp_servers=[server])
    assert ToolingConfig(mode=ToolingMode.BEST_ECOSYSTEM, mcp_servers=[server])


def test_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BENCHMARK_RESULTS_DIR", "/tmp/out")
    monkeypatch.setenv("BENCHMARK_DOCKER__DEFAULT_MEMORY_LIMIT", "8g")
    s = PlatformSettings()
    assert s.results_dir == Path("/tmp/out")
    assert s.docker.default_memory_limit == "8g"


def test_shipped_stacks_build_from_files_and_describe_their_environment(
    settings: PlatformSettings,
) -> None:
    catalog = SpecCatalog(settings)
    for stack_id, stack in catalog.stacks().items():
        if stack.dockerfile is not None:
            assert stack.resolve(stack.dockerfile).is_file(), stack_id
    for task_id in (
        "task-management-api",
        "url-shortener-api",
        "order-fulfillment-api",
        "order-fulfillment-api-v2",
        "tenant-vault-implicit",
    ):
        supported = catalog.get_task(task_id).supported_stacks
        assert sorted(supported) == sorted(catalog.stacks()), task_id
        for stack_id in supported:
            # Every stack the task runs on must tell the agent where its database is.
            assert catalog.get_stack(stack_id).environment_notes.strip(), (task_id, stack_id)


def test_shipped_native_stacks_cover_all_languages_and_main_tasks(
    settings: PlatformSettings,
) -> None:
    catalog = SpecCatalog(settings)
    native_ids = {
        "php-native",
        "go-native",
        "python-native",
        "javascript-native",
        "typescript-native",
        "rust-native",
        "ruby-native",
        "java-native",
        "csharp-native",
    }
    assert native_ids <= set(catalog.stacks())
    # Every shipped language has a corresponding <language>-native stack.
    languages = {stack.language for stack in catalog.stacks().values()}
    assert {f"{lang}-native" for lang in languages} == native_ids
    frameworks = set()
    for stack_id in native_ids:
        stack = catalog.get_stack(stack_id)
        assert stack.framework == stack_id
        frameworks.add(stack.framework)
        assert not stack.framework_version_param
        assert "DATABASE_URL" in stack.env
        assert any(svc.name == "postgres" for svc in stack.services), stack_id
    assert len(frameworks) == len(native_ids)
    for task_id in (
        "url-shortener-api",
        "task-management-api",
        "order-fulfillment-api-v2",
        "tenant-vault-implicit",
    ):
        task = catalog.get_task(task_id)
        assert native_ids <= set(task.supported_stacks), task_id


def test_shipped_stacks_declare_language_and_framework_probes(settings: PlatformSettings) -> None:
    catalog = SpecCatalog(settings)
    for stack_id, stack in catalog.stacks().items():
        assert "language" in stack.version_probes, stack_id
        assert "framework" in stack.version_probes, stack_id
        for name, command in stack.version_probes.items():
            # Probes run as an inline shell script: a command flag (-c, -lc, -ec)
            # must be followed by a nonempty script.
            assert (
                len(command) >= 3
                and command[0] == "sh"
                and re.fullmatch(r"-[a-z]*c", command[1])
                and command[-1].strip()
            ), (stack_id, name)
    assert set(catalog.get_stack("laravel-boost").version_probes) == {
        "language",
        "framework",
        "laravel/boost",
    }
    for stack_id in ("fastapi", "laravel", "express"):
        assert set(catalog.get_stack(stack_id).version_probes) == {"language", "framework"}


def test_shipped_stack_setup_commands_install_exact_versions(settings: PlatformSettings) -> None:
    catalog = SpecCatalog(settings)
    # A version range such as '^13.0', '~5.2', '5.*', 'pkg:*' or '5.x'; an exact
    # version or $FRAMEWORK_VERSION passes (shell arithmetic like $((n * 3)) too).
    version_range = re.compile(r"[\^~]\s*v?\d|\d\.\*|[@:=]\*|\d\.x\b")
    for stack_id, stack in catalog.stacks().items():
        for command in stack.setup_commands:
            text = " ".join(command)
            assert not version_range.search(text), (stack_id, text)
    laravel = catalog.get_stack("laravel-boost")
    assert laravel.framework_version == "13.43.0"
    assert all(c not in laravel.framework_version for c in "^~*")


def test_versioned_stacks_take_the_version_from_the_run(settings: PlatformSettings) -> None:
    catalog = SpecCatalog(settings)
    versioned = {s.id for s in catalog.stacks().values() if s.framework_version_param}
    assert versioned == {"express", "fastapi", "laravel-boost"}
    for stack_id in versioned:
        stack = catalog.get_stack(stack_id)
        # The prompt already says $framework_version; the notes must not contradict it.
        assert stack.framework_version not in stack.environment_notes, stack_id
        assert stack.dockerfile is not None
        assert "ARG FRAMEWORK_VERSION" in stack.resolve(stack.dockerfile).read_text()
    fastapi = catalog.get_stack("fastapi")
    assert fastapi.dockerfile is not None
    requirements = fastapi.resolve(fastapi.dockerfile).parent / "requirements.txt"
    assert "fastapi" not in requirements.read_text().lower()


def test_shipped_task_has_its_acceptance_suite(settings: PlatformSettings) -> None:
    task = SpecCatalog(settings).get_task("task-management-api")
    assert task.acceptance_tests.suite is not None and task.source_dir is not None
    suite = task.source_dir / task.acceptance_tests.suite
    assert (suite / "Dockerfile").is_file()
    assert len(list(suite.glob("test_*.py"))) >= 4


@pytest.mark.parametrize("image", ["tester", "tester:latest"])
def test_tester_image_must_be_pinned(image: str) -> None:
    from aicsbench.config.task import AcceptanceTests

    with pytest.raises(ValueError, match="must be pinned"):
        AcceptanceTests(image=image)
    assert AcceptanceTests(image="tester:1.2").image == "tester:1.2"
