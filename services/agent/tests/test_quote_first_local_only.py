"""The quote-first baseline is evaluation-only: only a local setting selects it, and the cloud cannot."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from core.baseline import QUOTE_FIRST_SYSTEM_PROMPT, SYSTEM_PROMPT, BaselineStyle
from core.tools import Passage
from lifesci_agent import agent_settings as s
from lifesci_agent import baseline_events as be

ROOT = Path(__file__).resolve().parents[3]
VAR = "AGENT_BASELINE_VARIANT"


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in (VAR, *s.CLOUD_RUN_MARKERS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("MCP_TOKEN", "t")
    monkeypatch.setattr(
        s, "load_dotenv", lambda: None
    )  # a developer's .env must not leak in
    return monkeypatch


def test_default_is_the_standard_baseline() -> None:
    assert s.load_agent_settings().baseline_style is BaselineStyle.STANDARD


@pytest.mark.parametrize(
    ("word", "style"),
    [
        ("standard", BaselineStyle.STANDARD),
        ("", BaselineStyle.STANDARD),
        ("quote_first", BaselineStyle.QUOTE_FIRST),
        (" Quote_First ", BaselineStyle.QUOTE_FIRST),
    ],
)
def test_the_variable_selects_the_style_on_a_laptop(
    env: pytest.MonkeyPatch, word: str, style: BaselineStyle
) -> None:
    env.setenv(VAR, word)
    assert s.load_agent_settings().baseline_style is style


@pytest.mark.parametrize("marker", s.CLOUD_RUN_MARKERS)
def test_quote_first_is_refused_on_cloud_run(
    env: pytest.MonkeyPatch, marker: str
) -> None:
    env.setenv(VAR, "quote_first")
    env.setenv(marker, "lifesci-agent")
    with pytest.raises(RuntimeError, match="refused on Cloud Run"):
        s.load_agent_settings()


@pytest.mark.parametrize("marker", s.CLOUD_RUN_MARKERS)
def test_standard_still_loads_on_cloud_run(
    env: pytest.MonkeyPatch, marker: str
) -> None:
    env.setenv(marker, "lifesci-agent")
    assert s.load_agent_settings().baseline_style is BaselineStyle.STANDARD


def test_an_unknown_word_is_an_error_not_a_silent_default(
    env: pytest.MonkeyPatch,
) -> None:
    env.setenv(VAR, "quotefirst")
    with pytest.raises(RuntimeError, match="standard or quote_first"):
        s.load_agent_settings()


# --- the wiring: default_draft_fn follows the setting -------------------------------------------


def passage() -> Passage:
    text = "Body weight fell by 14.9% with semaglutide and by 2.4% with placebo over the trial."
    return Passage(
        passage_id=7,
        document_id="PMC7",
        title="T",
        section="results",
        year=2023,
        text=text,
        score=1.0,
    )


def claude(seen: list[dict[str, Any]]) -> Any:
    def create(**kw: Any) -> Any:
        seen.append(kw)
        body = {"answer": "x", "citations": [], "limitations": []}
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=json.dumps(body))],
            usage=SimpleNamespace(
                input_tokens=1,
                output_tokens=1,
                cache_read_input_tokens=0,
                cache_creation_input_tokens=0,
            ),
        )

    return SimpleNamespace(messages=SimpleNamespace(create=create))


def test_build_draft_fn_passes_the_style_through_and_defaults_to_standard() -> None:
    seen: list[dict[str, Any]] = []
    be.build_draft_fn(lambda *_a: [passage()], claude(seen))("Q?")  # type: ignore[arg-type]
    be.build_draft_fn(
        lambda *_a: [passage()],
        claude(seen),
        BaselineStyle.QUOTE_FIRST,  # type: ignore[arg-type]
    )("Q?")
    # one call each: the standard reply is valid; the quote-first parser rejects it, with no retry
    assert [c["system"][0]["text"] for c in seen] == [
        SYSTEM_PROMPT,
        QUOTE_FIRST_SYSTEM_PROMPT,
    ]


def test_default_draft_fn_reads_the_setting(env: pytest.MonkeyPatch) -> None:
    captured: list[BaselineStyle] = []

    def fake_build(
        search: Any, client: Any = None, style: BaselineStyle = BaselineStyle.STANDARD
    ) -> Any:
        captured.append(style)
        return lambda q: None

    env.setattr(be, "build_draft_fn", fake_build)
    env.setattr(be, "McpSearch", lambda url, token: None)
    be.default_draft_fn("Q?")
    env.setenv(VAR, "quote_first")
    be.default_draft_fn("Q?")
    assert captured == [BaselineStyle.STANDARD, BaselineStyle.QUOTE_FIRST]


# --- the files: nothing in the default stack or the cloud selects it ---------------------------


def text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_neither_the_default_compose_file_nor_terraform_nor_the_deploy_scripts_set_it() -> (
    None
):
    files = [
        ROOT / "compose.yaml",
        *(ROOT / "infra" / "terraform").glob("*.tf"),
        *(ROOT / "scripts" / "deploy").glob("*.ps1"),
    ]
    files += [ROOT / "deploy" / "docker" / n for n in ("agent.Dockerfile",)]
    for path in files:
        assert VAR not in path.read_text(encoding="utf-8"), path


def test_the_evaluation_override_sets_only_that_variable_on_the_agent() -> None:
    body = text("compose.eval.yaml")
    lines = [
        x.strip()
        for x in body.splitlines()
        if x.strip() and not x.lstrip().startswith("#")
    ]
    assert lines == ["services:", "agent:", "environment:", f"{VAR}: quote_first"]
    assert "EVALUATION ONLY" in body
