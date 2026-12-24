"""Property-based tests for the code that handles text from anyone's pull request.

    uv run --no-project --with pyyaml --with pytest --with hypothesis pytest tests
"""
import pathlib
import sys
import tempfile
import unicodedata

from hypothesis import example, given, strategies as st

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / ".github" / "scripts")]
import triage
import trusted_reporter
import validate

# --- project.yaml ---

# Anyone can write any scalar. Dates and explicit tags are listed because random text rarely has their form.
SCALARS = st.one_of(
    st.text(),
    st.from_regex(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", fullmatch=True),
    st.builds("!!{} {}".format, st.sampled_from(["bool", "int", "float", "timestamp", "binary"]), st.text()),
)
# A valid project.yaml followed by fields that add to it or, as the last of two equal keys wins, replace its own.
PROJECT_YAMLS = st.lists(st.tuples(st.sampled_from(validate.ALLOWED_KEYS) | st.text(), SCALARS)).map(
    lambda fields: "\n".join(
        ["repo: https://github.com/example/project", "primary_contact: security@example.org"]
        + [f"{key}: {value}" for key, value in fields]
    )
)


def with_project(project_yaml, function):
    """Call `function` on a project directory that holds this project.yaml and a Dockerfile."""
    with tempfile.TemporaryDirectory() as scratch:
        directory = pathlib.Path(scratch) / "example"
        directory.mkdir()
        (directory / "project.yaml").write_text(project_yaml, encoding="utf-8")
        (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        return function(directory)


@given(PROJECT_YAMLS)
@example("homepage: 2024-13-01")
@example("disabled: !!bool maybe")
@example("homepage: !!timestamp today")
@example("homepage: !!int")
def test_check_project_gives_a_verdict_on_any_project_yaml(project_yaml):
    """One bad project.yaml must be reported, not end the run: main() checks every project in one process."""
    problems, summary = with_project(project_yaml, validate.check_project)
    assert (summary is None) == bool(problems)


@given(PROJECT_YAMLS)
@example("homepage: 2024-13-01")
def test_read_config_gives_a_mapping_for_any_project_yaml(project_yaml):
    assert isinstance(with_project(project_yaml, triage.read_config), dict)


# --- guidelines files ---

LINE_BREAKS = ["\n", "\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
# Characters that are not refused themselves, as those would hide whether the VERDICT line is.
SHOWN = st.characters(exclude_categories=["C"], exclude_characters="\u2028\u2029")
INDENTS = st.text(st.characters(categories=["Zs"]) | st.sampled_from("\t\n"))


@given(
    before=st.just("") | st.builds("{}{}".format, st.text(SHOWN), st.sampled_from(LINE_BREAKS)),
    indent=INDENTS,
    word=st.tuples(*(st.sampled_from([letter, letter.lower()]) for letter in "VERDICT")).map("".join),
    after=st.just("") | st.builds("{}{}".format, st.sampled_from(" :.-=\n"), st.text(SHOWN)),
)
def test_guidelines_cannot_hold_a_verdict_line(before, indent, word, after):
    """The scanner reserves VERDICT at the start of a line, whatever a reader could take for the end of the last one."""
    assert validate.guidelines_problem(before + indent + word + after) is not None


# --- comments on the pull request ---

# Often with a character that would end the code span, the table cell or the line: random text rarely has one.
MARKDOWN = st.text() | st.builds("{}{}{}".format, st.text(), st.sampled_from("`|\r\n"), st.text())


@given(text=MARKDOWN, limit=st.integers(min_value=1))
def test_code_cannot_be_escaped(text, limit):
    """Untrusted text reaches our comments only through code(): it must stay in one code span, in one table cell."""
    span = triage.code(text, limit)
    inner = span[1:-1]
    assert span == f"`{inner}`"
    assert inner
    assert not set(inner) & {"`", "|"}
    assert not any(unicodedata.category(character) == "Cc" for character in inner)


# Host names are not case-sensitive, and is_https_url() accepts them in any case.
HOSTS = st.sampled_from(["github.com", "www.github.com", "GitHub.com", "gitlab.com", "GitLab.com", "codeberg.org"])
OWNERS = st.from_regex(r"[A-Za-z0-9][A-Za-z0-9-]*", fullmatch=True)
# These hosts do not allow a repository's name to end in .git.
NAMES = st.from_regex(r"[A-Za-z0-9_][A-Za-z0-9_.-]*[A-Za-z0-9_]", fullmatch=True).filter(
    lambda name: not name.lower().endswith(".git")
)
REPO_URLS = st.builds(
    "https://{}/{}/{}{}{}".format, HOSTS, OWNERS, NAMES, st.sampled_from(["", ".git", "/"]), st.sampled_from(["", "#main"])
)


@given(REPO_URLS)
@example("https://GitHub.com/example/project")
def test_the_reply_we_ask_for_confirms_the_repository(url):
    """Whoever posts exactly the line that our comment asks for must pass the check, for that repository alone."""
    repository = trusted_reporter.target(url)
    comment = {"user": {"login": "opener"}, "body": f"{trusted_reporter.OPENER_PHRASE} {repository}"}
    # decide() looks up each target in lower case.
    assert trusted_reporter.confirmed_by(comment, "opener", set()) == {repository.lower()}
