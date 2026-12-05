"""The deployment default the UI proposes for a new Run is presentation only: it is offered only when this
deployment could admit it, and the server still never opts in on an omitted profile."""
import pytest
from flask import Flask

from backend.services.runtime import execution_profile as profile

FLAGS = ("BIOGPT_SOURCE_FIRST", "BIOGPT_SOURCE_FAST_EXPERIMENT", profile.DEFAULT_PROFILE_ENV,
         profile.DEFAULT_FAST_OPTIONS_ENV)


@pytest.fixture
def env(monkeypatch):
    for name in FLAGS:
        monkeypatch.delenv(name, raising=False)

    def set_flags(**values):
        for name, value in values.items():
            monkeypatch.setenv(name, value)
    return set_flags


def test_no_default_unless_configured_and_admissible(env):
    assert profile.start_defaults() == {"execution_profile": None}
    env(BIOGPT_SOURCE_FIRST="1")                                   # admission alone proposes nothing
    assert profile.start_defaults() == {"execution_profile": None}
    env(BIOGPT_SOURCE_FIRST="0", BIOGPT_DEFAULT_EXECUTION_PROFILE="source-first-v1")
    assert profile.start_defaults() == {"execution_profile": None}  # a default the server would reject
    env(BIOGPT_SOURCE_FIRST="1", BIOGPT_DEFAULT_EXECUTION_PROFILE="lean-v1")
    assert profile.start_defaults() == {"execution_profile": None}  # only source-first can be a default


def test_source_first_default_with_optional_fast_options(env):
    env(BIOGPT_SOURCE_FIRST="1", BIOGPT_DEFAULT_EXECUTION_PROFILE="source-first-v1")
    assert profile.start_defaults() == {"execution_profile": "source-first-v1"}
    env(BIOGPT_DEFAULT_SOURCE_FAST_OPTIONS="warm_first_tool, first_tool_timing,conditional_finish")
    assert profile.start_defaults() == {"execution_profile": "source-first-v1"}   # experiments not admitted
    env(BIOGPT_SOURCE_FAST_EXPERIMENT="1")
    assert profile.start_defaults() == {"execution_profile": "source-first-v1", "source_fast_options": [
        "conditional_finish", "first_tool_timing", "warm_first_tool"]}
    # exactly what the server admits for an explicit selection
    assert profile.profile_extension(**profile.start_defaults()) == {
        profile.PROFILE_FIELD: "source-first-v1",
        "source_fast_options": ["conditional_finish", "first_tool_timing", "warm_first_tool"]}


def test_invalid_fast_options_are_dropped_not_fatal(env):
    env(BIOGPT_SOURCE_FIRST="1", BIOGPT_SOURCE_FAST_EXPERIMENT="1",
        BIOGPT_DEFAULT_EXECUTION_PROFILE="source-first-v1", BIOGPT_DEFAULT_SOURCE_FAST_OPTIONS="warm_first_tool")
    assert profile.start_defaults() == {"execution_profile": "source-first-v1"}   # needs first_tool_timing
    env(BIOGPT_DEFAULT_SOURCE_FAST_OPTIONS="no_such_option")
    assert profile.start_defaults() == {"execution_profile": "source-first-v1"}


def test_default_never_opts_in_on_the_server(env):
    env(BIOGPT_SOURCE_FIRST="1", BIOGPT_SOURCE_FAST_EXPERIMENT="1",
        BIOGPT_DEFAULT_EXECUTION_PROFILE="source-first-v1",
        BIOGPT_DEFAULT_SOURCE_FAST_OPTIONS="conditional_finish")
    assert profile.profile_extension() == {}                       # omitted selection is still a standard Run
    assert profile.profile_extension(execution_profile="standard") == {}


def test_route_reports_the_default(env):
    from backend.routes.mapcore_routes import mapcore_bp
    app = Flask(__name__)
    app.register_blueprint(mapcore_bp)
    client = app.test_client()
    assert client.get("/api/mapcore/start-defaults").get_json() == {"code": 200, "data": {"execution_profile": None}}
    env(BIOGPT_SOURCE_FIRST="1", BIOGPT_DEFAULT_EXECUTION_PROFILE="source-first-v1")
    assert client.get("/api/mapcore/start-defaults").get_json()["data"] == {"execution_profile": "source-first-v1"}
