"""The Textual UI, driven with Textual's pilot over the fixture sessions."""

import dataclasses
from datetime import timedelta

import pytest
from conftest import NOW, fixture_snapshot, with_workflow_agent
from rich.text import Text
from textual.widgets import Input, Static

from drover import cli
from drover.collector import Collector
from drover.config import Config
from drover.herdr import HerdrError
from drover.model import ContextUsage, Subagent, WorkflowRun
from drover.ui import app as ui_app
from drover.ui.app import DroverApp, summary_text
from drover.ui.detail import MAX_SUBAGENTS, DetailPanel, subagent_lines
from drover.ui.table import (
    FOLD_KEY,
    LAYOUTS,
    MIN_ACTIVITY_WIDTH,
    WIDE,
    AgentTable,
    context_cell,
    fit,
    fold_cells,
    layout_cells,
    pick_layout,
    table_lines,
)

# No poll during a test: the tests ask for every refresh themselves.
CONFIG = Config(poll_seconds=3600)
COPILOT, CLAUDE = "wFC:p1", "wBQ:p1"  # the blocked and the working fixture agent
IDLE = ["w6K:p1", "w6G:p1", "wGH:p1"]


class Source:
    """A herdr whose answer the test can change."""

    def __init__(self):
        self.snap = fixture_snapshot()
        self.error: Exception | None = None

    def __call__(self):
        if self.error:
            raise self.error
        return self.snap

    def set_status(self, pane_id, status):
        agents = [
            dataclasses.replace(a, status=status) if a.pane_id == pane_id else a
            for a in self.snap.agents
        ]
        self.snap = dataclasses.replace(self.snap, agents=agents)


class RecordingCollector(Collector):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.forced: list[bool] = []

    def refresh(self, now=None, force=False):
        self.forced.append(force)
        return super().refresh(now, force)


@pytest.fixture
def source():
    return Source()


@pytest.fixture
def app(adapters, source):
    collector = RecordingCollector(adapters=adapters, source=source, config=CONFIG)
    focused: list[str] = []
    app = DroverApp(
        collector=collector, config=CONFIG, clock=lambda: NOW, focus=focused.append, events=None
    )
    app.focus_calls = focused
    return app


async def settle(pilot):
    """Wait for the refresh and focus workers (not the event worker, which runs until
    the app ends), then for the screen."""
    workers = [w for w in pilot.app.workers if w.group != "events"]
    if workers:  # an empty list would wait for all of them
        await pilot.app.workers.wait_for_complete(workers)
    await pilot.pause()


def table(app) -> AgentTable:
    return app.query_one(AgentTable)


def detail(app) -> str:
    return app.query_one(DetailPanel).text.plain


def static(app, selector) -> str:
    return str(app.query_one(selector, Static).render())


# Cells


def style_of(text: Text, index: int) -> str:
    return next(str(span.style) for span in text.spans if span.start <= index < span.end)


@pytest.mark.parametrize(
    ("used", "exact", "plain", "colour"),
    [
        (810_000, True, "████████░░   81%", "yellow"),
        (280_000, False, "███░░░░░░░  ~28%", "green"),
        (40_000, True, "░░░░░░░░░░    4%", "green"),
        (599_000, True, "██████░░░░   60%", "green"),  # 59.9 %: the colour is not rounded
        (600_000, True, "██████░░░░   60%", "yellow"),
        (850_000, False, "█████████░  ~85%", "red"),
        (1_200_000, True, "██████████  120%", "red"),
    ],
)
def test_context_cell(used, exact, plain, colour):
    cell = context_cell(ContextUsage(used, 1_000_000, exact), Config())
    assert cell.plain == plain
    assert style_of(cell, len(plain) - 1) == colour


def test_context_cell_thresholds_come_from_config():
    config = Config(context_yellow_percent=10, context_red_percent=20)
    assert style_of(context_cell(ContextUsage(150, 1000, True), config), 0) == "yellow"
    assert style_of(context_cell(ContextUsage(200, 1000, True), config), 0) == "red"


def test_context_cell_without_window_or_data():
    assert context_cell(ContextUsage(38_000, None, False), Config()).plain == "38k tok"
    assert context_cell(None, Config()).plain == "—"


def test_fit_clips_project_and_activity_only():
    def line(project, activity):
        cells = ["●", "claude", project, "opus-5.5", "█" * 16, "1/5", "≥4m12", activity]
        return ("p", tuple(Text(c) for c in cells))

    lines = [line("project  " + "b" * 40, "Bash: " + "x" * 74)]
    for width in (200, 120, 100, 86):
        (_, cells), *_ = fit(lines, width)
        total = sum(c.cell_len + 2 for c in cells)
        assert total <= width, width
        assert [c.plain for c in cells[3:7]] == ["opus-5.5", "█" * 16, "1/5", "≥4m12"]
    assert cells[2].plain.endswith("…") and cells[7].plain.endswith("…")
    assert fit(lines, 200)[0][1][7].plain == "Bash: " + "x" * 74
    # Too narrow for everything: the activity keeps its minimum and runs off the edge.
    assert fit(lines, 40)[0][1][7].cell_len == MIN_ACTIVITY_WIDTH
    assert fit(lines, 0) == lines


def test_fold_line_fits_the_narrowest_project_column():
    assert [c.plain for c in fold_cells(42, False)[:3]] == ["·", "42 idle", "(i to show)"]
    assert fold_cells(1, True)[2].plain == "(i to hide)"


def test_summary_text(adapters):
    rows = Collector(adapters=adapters, source=fixture_snapshot, config=CONFIG).refresh(NOW)
    assert summary_text(rows).plain == "drover  ● 1 working  ▲ 1 blocked  ✓ 0 done  · 3 idle"
    rows[0].status = "strange"
    assert summary_text(rows).plain.endswith("· 3 idle  ? 1 unknown")
    assert summary_text(None).plain == "drover  loading…"


def test_subagent_lines_cap(adapters):
    def sub(i, state):
        started = NOW - timedelta(minutes=i)
        return Subagent(
            f"a{i}", f"task {i}", "general-purpose", "claude-opus-5-5", state, 38_000, started
        )

    subagents = [sub(i, "done") for i in range(8)] + [sub(9, "running"), sub(10, "failed")]
    lines = [line.plain for line in subagent_lines(subagents, NOW)]
    assert len(lines) == MAX_SUBAGENTS + 1
    assert " ".join(lines[0].split()) == "● general-purpose task 9 opus-5.5 38k tok 9m00"
    assert lines[1].split()[0] == "✗" and lines[1].endswith("failed")
    assert lines[2].split()[:4] == ["✓", "general-purpose", "task", "0"]  # the newest done one
    assert lines[-1].strip() == "+ 4 more: 4 done"


def test_subagent_lines_group_workflow_runs():
    def sub(i, state, run=None, kind="general-purpose"):
        started = NOW - timedelta(minutes=i)
        agent_type = "workflow-subagent" if run else kind
        return Subagent(
            f"a{i}", f"task {i}", agent_type, "claude-sonnet-5-5", state, 9_000, started, run
        )

    plain = [sub(1, "running"), sub(2, "done", kind="Explore")]
    run1 = ["running", "running", "failed", "done", "done", "unknown", "done"]
    agents = [sub(10 + i, s, "wf_1") for i, s in enumerate(run1)]
    agents += [sub(30 + i, "done", "wf_2") for i in range(4)]
    runs = [
        WorkflowRun("wf_1", "review-changes", "running", NOW - timedelta(minutes=14)),
        WorkflowRun("wf_2", "deep-research", "done", NOW - timedelta(hours=2)),
    ]
    lines = [line.plain for line in subagent_lines(plain + agents, NOW, runs)]
    assert lines == [
        "   ● general-purpose  task 1          sonnet-5.5    9k tok  1m00",
        "   ● workflow         review-changes  "
        "2 running / 7 · 3 done · 1 failed · 1 unknown  14m00",
        "     ● task 10                        sonnet-5.5    9k tok  10m00",
        "     ● task 11                        sonnet-5.5    9k tok  11m00",
        "     ✗ task 12                        sonnet-5.5    9k tok  failed",
        "     ? task 15                        sonnet-5.5    9k tok  unknown",
        # The Explore agent and the done run (4 agents) did not fit.
        "   + 5 more: 5 done",
    ]
    assert len(lines) == MAX_SUBAGENTS + 1
    # Without the run list (or with an agent of an unlisted run) the run ID is the name.
    lines = [line.plain for line in subagent_lines(agents[:7], NOW)]
    assert lines[0].split()[:3] == ["●", "workflow", "wf_1"]
    # Many running agents in one run: the cut ones are counted, the done ones are not.
    many = [sub(10 + i, "running", "wf_1") for i in range(9)] + [sub(20, "done", "wf_1")]
    lines = [line.plain for line in subagent_lines(many, NOW, runs[:1])]
    assert lines[0].split()[:6] == ["●", "workflow", "review-changes", "9", "running", "/"]
    assert lines[-1] == "   + 4 more: 4 running"


# The app


async def test_table_folds_idle_agents(app):
    async with app.run_test(size=(140, 30)) as pilot:
        assert static(app, "#summary") == "drover  loading…"
        await settle(pilot)
        assert static(app, "#summary") == "drover  ● 1 working  ▲ 1 blocked  ✓ 0 done  · 3 idle"
        assert table(app).keys == [COPILOT, CLAUDE, FOLD_KEY]
        copilot, claude, fold = table(app).plain_lines()
        assert copilot.split()[:4] == ["▲", "copilot", "project", "feature-x"]
        assert "░░░░░░░░░░   ~5%" in copilot and "0/2" in copilot and "≥0s" in copilot
        assert claude.split()[:2] == ["●", "claude"]
        assert "opus-5.5" in claude and "1/5" in claude and "Bash: REDACTED" in claude
        assert fold == "·  3 idle  (i to show)"

        await pilot.press("i")
        assert table(app).keys == [COPILOT, CLAUDE, FOLD_KEY, *IDLE]
        assert table(app).plain_lines()[2] == "·  3 idle  (i to hide)"
        assert table(app).selected_key == COPILOT  # the cursor stays on its agent
        await pilot.press("i")
        assert table(app).keys == [COPILOT, CLAUDE, FOLD_KEY]


async def test_enter_focuses_the_selected_pane(app):
    async with app.run_test(size=(140, 30)) as pilot:
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        assert app.focus_calls == [COPILOT]
        await pilot.press("down", "enter")
        await settle(pilot)
        assert app.focus_calls == [COPILOT, CLAUDE]
        # On the fold line Enter unfolds instead; then it works on an idle agent.
        await pilot.press("down", "enter")
        await settle(pilot)
        assert app.focus_calls == [COPILOT, CLAUDE]
        assert table(app).keys[3:] == IDLE
        await pilot.press("down", "enter")
        await settle(pilot)
        assert app.focus_calls == [COPILOT, CLAUDE, IDLE[0]]


async def test_focus_failure_is_reported(app):
    def fail(pane_id):
        raise HerdrError(f"herdr agent focus {pane_id} failed: no such pane")

    app.focus_pane = fail
    async with app.run_test(size=(140, 30), notifications=True) as pilot:
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        (note,) = app._notifications
        assert "no such pane" in note.message and note.severity == "error"
        assert app.is_running


async def test_popup_enter_focuses_the_pane_and_closes(app):
    app.popup = True
    async with app.run_test(size=(140, 30)) as pilot:
        await settle(pilot)
        # The fold line still only unfolds.
        await pilot.press("down", "down", "enter")
        await settle(pilot)
        assert app.focus_calls == [] and app.is_running
        await pilot.press("up", "enter")
        await settle(pilot)
        assert app.focus_calls == [CLAUDE]
        assert not app.is_running and app.return_code == 0


async def test_popup_stays_open_when_the_focus_fails(app):
    def fail(pane_id):
        raise HerdrError("no such pane")

    app.popup, app.focus_pane = True, fail
    async with app.run_test(size=(140, 30), notifications=True) as pilot:
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        assert len(app._notifications) == 1 and app.is_running


async def test_popup_escape_clears_the_filter_first_then_closes(app):
    app.popup = True
    async with app.run_test(size=(140, 30)) as pilot:
        await settle(pilot)
        box = app.query_one("#filter", Input)
        # An open filter box, empty or kept, is closed first.
        await pilot.press("slash", "escape")
        assert not box.display and app.is_running
        await pilot.press("slash", *"claude", "enter")
        assert table(app).has_focus and box.display
        await pilot.press("escape")
        assert not box.display and app.query == "" and app.is_running
        await pilot.press("escape")
        await pilot.pause()
        assert not app.is_running and app.focus_calls == []


async def test_escape_without_a_filter_does_not_close_outside_a_popup(app):
    async with app.run_test(size=(140, 30)) as pilot:
        await settle(pilot)
        await pilot.press("escape", "escape")
        await pilot.pause()
        assert app.is_running


async def test_detail_panel(app):
    async with app.run_test(size=(140, 30)) as pilot:
        await settle(pilot)
        lines = detail(app).splitlines()
        head = ' project  feature-x · "Example session" · workspace-4 / 1 · pane '
        assert lines[0] == head + COPILOT
        assert lines[1].startswith(" ▲ blocked ≥0s · copilot opus-5.5 · context ~5% 47k/1.0M")
        assert "last write 5m00 ago" in lines[1]
        assert lines[2] == " Subagents  0 running / 2"
        assert lines[-1].startswith(" Recent tools: ")

        await pilot.press("down")
        await pilot.pause()
        lines = detail(app).splitlines()
        assert lines[0].endswith(f"· pane {CLAUDE}")
        assert lines[2] == " Subagents  1 running / 5"
        symbols = [line.split()[0] for line in lines[3:8]]
        assert symbols == ["●", "✗", "✓", "✓", "✓"]
        assert lines[3].split()[1] == "general-purpose" and "tok" in lines[3]
        assert lines[4].endswith("failed")

        await pilot.press("down")
        await pilot.pause()
        assert detail(app) == " 3 idle agents: 3 claude · i or enter to show them"

        panel = app.query_one(DetailPanel)
        assert panel.display
        await pilot.press("space")
        assert not panel.display
        await pilot.press("space")
        assert panel.display


async def test_detail_panel_groups_a_workflow_run(app, source):
    source.snap = with_workflow_agent(source.snap, IDLE[2])
    async with app.run_test(size=(140, 30)) as pilot:
        await settle(pilot)
        assert table(app).keys == [COPILOT, CLAUDE, IDLE[2], FOLD_KEY]
        assert "2/7" in table(app).plain_lines()[2]
        await pilot.press("down", "down")
        await pilot.pause()
        lines = detail(app).splitlines()
        assert lines[0].endswith(f"· pane {IDLE[2]}")
        assert lines[2] == " Subagents  2 running / 7"
        assert " ".join(lines[3].split()[:-1]) == (
            "● workflow example-workflow 2 running / 7 · 4 done · 1 failed"
        )
        members = [line.split() for line in lines[4:7]]
        assert [m[0] for m in members] == ["●", "●", "✗"]
        assert all(m[1:3] == ["REDACTED", "opus-5.5"] for m in members)
        assert members[2][-1] == "failed"
        assert lines[7].startswith(" Recent tools: Workflow: REDACTED")


async def test_r_forces_a_refresh(app):
    async with app.run_test(size=(140, 30)) as pilot:
        await settle(pilot)
        assert app.collector.forced == [False]
        await pilot.press("r")
        await settle(pilot)
        assert app.collector.forced == [False, True]


async def test_poll_picks_up_changes_and_the_cursor_follows(app, source):
    async with app.run_test(size=(140, 30)) as pilot:
        await settle(pilot)
        await pilot.press("down")
        assert table(app).selected_key == CLAUDE
        source.set_status(COPILOT, "idle")
        source.set_status(IDLE[2], "done")
        app.request_refresh()  # what the poll timer calls
        await settle(pilot)
        assert table(app).keys == [CLAUDE, IDLE[2], FOLD_KEY]
        assert table(app).selected_key == CLAUDE
        assert static(app, "#summary") == "drover  ● 1 working  ▲ 0 blocked  ✓ 1 done  · 3 idle"
        assert table(app).plain_lines()[2] == "·  3 idle  (i to show)"

        # The selected agent is gone: the cursor stays in place.
        source.snap = dataclasses.replace(
            source.snap, agents=[a for a in source.snap.agents if a.pane_id != CLAUDE]
        )
        app.request_refresh()
        await settle(pilot)
        assert table(app).keys == [IDLE[2], FOLD_KEY]
        assert table(app).selected_key == IDLE[2]


async def test_herdr_error_is_shown_and_clears(app, source):
    source.error = HerdrError("herdr api snapshot failed: no server")
    async with app.run_test(size=(140, 30)) as pilot:
        await settle(pilot)
        error = app.query_one("#error", Static)
        assert error.display
        assert static(app, "#error") == (
            "herdr: herdr api snapshot failed: no server · retrying every 3600 s"
        )
        assert table(app).keys == []

        source.error = None
        await pilot.press("r")
        await settle(pilot)
        assert not error.display
        assert table(app).keys == [COPILOT, CLAUDE, FOLD_KEY]

        # A later failure keeps the rows; so does a bug in the collector.
        source.error = HerdrError("gone")
        await pilot.press("r")
        await settle(pilot)
        assert "herdr: gone · showing the last data" in static(app, "#error")
        assert table(app).keys == [COPILOT, CLAUDE, FOLD_KEY]
        source.error = ValueError("bug")
        await pilot.press("r")
        await settle(pilot)
        assert "refresh failed: ValueError('bug')" in static(app, "#error")
        assert app.is_running


async def test_filter(app):
    async with app.run_test(size=(140, 30)) as pilot:
        await settle(pilot)
        box = app.query_one("#filter", Input)
        assert not box.display
        await pilot.press("slash")
        assert box.display and box.has_focus
        # The app's keys are text here: i, r, q and space go into the box.
        await pilot.press(*"copilot bl")
        assert box.value == "copilot bl" and app.is_running
        assert table(app).keys == [COPILOT]
        await pilot.press("enter")
        assert table(app).has_focus and box.display and app.focus_calls == []
        await pilot.press("enter")
        await settle(pilot)
        assert app.focus_calls == [COPILOT]

        await pilot.press("escape")
        assert not box.display and box.value == ""
        assert table(app).keys == [COPILOT, CLAUDE, FOLD_KEY]

        # Idle agents that match stay folded.
        await pilot.press("slash", *"claude", "enter")
        assert table(app).keys == [CLAUDE, FOLD_KEY]
        assert table(app).plain_lines()[1] == "·  3 idle  (i to show)"


async def test_narrow_pane_has_no_horizontal_overflow(app):
    async with app.run_test(size=(88, 24)) as pilot:
        await settle(pilot)
        await pilot.press("i")
        await pilot.pause()
        t = table(app)
        assert t.virtual_size.width <= t.scrollable_content_region.width
        assert "project  featur…" in t.plain_lines()[1]
        await pilot.resize_terminal(160, 24)
        await pilot.pause()
        assert "project  feature-x" in t.plain_lines()[1]
        assert t.virtual_size.width <= t.scrollable_content_region.width


def check_fitted(t: AgentTable, width: int) -> None:
    """Every column shown is whole except project and activity, which are whole or end
    with "…"; nothing runs off the right edge."""
    assert t.virtual_size.width <= t.scrollable_content_region.width, width
    full = dict(layout_cells(t._lines, t.layout_shown))
    keys = [key for key, _ in t.layout_shown.columns]
    for key, cells in t._shown.items():
        for column, shown, whole in zip(keys, cells, full[key], strict=True):
            if column in ("project", "activity") and shown.plain != whole.plain:
                assert shown.plain.endswith("…"), (width, column, shown.plain)
                assert whole.plain.startswith(shown.plain[:-1]), (width, column)
            else:
                assert shown.plain == whole.plain, (width, column, shown.plain)


async def test_table_at_70_columns_drops_the_model_and_shortens_the_bar(app):
    async with app.run_test(size=(70, 24)) as pilot:
        await settle(pilot)
        await pilot.press("i")
        await pilot.pause()
        t = table(app)
        assert t.layout_shown == LAYOUTS[1]
        assert [str(c.label) for c in t.ordered_columns] == [
            "ST", "AGENT", "PROJECT", "CONTEXT", "SUB", "FOR", "ACTIVITY"
        ]  # fmt: skip
        assert t.plain_lines() == [
            "▲  copilot  project  featu…  ░░░░░  ~5%  0/2  ≥0s  task_complete…",
            "●  claude  project  featu…  ░░░░░  ~5%  1/5  ≥0s  Bash: REDACTED",
            "·  3 idle  (i to hide)",
            "·  claude  project  —    ≥0s  —",
            "·  claude  project  —    ≥0s  —",
            "·  claude  project  —    ≥0s  —",
        ]
        check_fitted(t, 70)
        # The model is still in the detail panel.
        assert "copilot opus-5.5" in detail(app)


async def test_table_fits_every_width_from_60_to_84(app):
    async with app.run_test(size=(84, 24)) as pilot:
        await settle(pilot)
        await pilot.press("i")
        layouts = []
        for width in range(84, 59, -1):
            await pilot.resize_terminal(width, 24)
            await pilot.pause()
            t = table(app)
            check_fitted(t, width)
            layouts.append(LAYOUTS.index(t.layout_shown))
            # The narrowest layout leaves the activity room for its header and more.
            assert t.ordered_columns[-1].get_render_width(t) >= MIN_ACTIVITY_WIDTH + 2
        # The fixture's values are short: wide from 81 columns, the short bar below.
        assert layouts == [0] * 4 + [1] * 21


def busy_line(activity: str, model="haiku-4.5", sub="10/12", since="≥12m05"):
    """A line with wide values in the columns that are not cut."""
    context = ContextUsage(850_000, 1_000_000, False)
    cells = [
        Text("●"),
        Text("copilot"),
        Text("a-long-project-name  feature/some-long-branch"),
        Text(model),
        context_cell(context, CONFIG),
        Text(sub),
        Text(since),
        Text(activity),
        context_cell(context, CONFIG, 5),
        context_cell(context, CONFIG, 0),
    ]
    return ("p", tuple(cells))


@pytest.mark.parametrize("width", range(60, 85))
def test_wide_values_fit_every_width_from_60_to_84(width):
    lines = [busy_line("Bash: " + "x" * 80), ("f", fold_cells(142, False))]
    region = width - 2  # the vertical scrollbar's gutter
    layout = pick_layout(lines, region)
    fitted = fit(lines, region, layout=layout)
    full = layout_cells(lines, layout)
    for (_, cells), (_, whole) in zip(fitted, full, strict=True):
        assert sum(c.cell_len + 2 for c in cells) <= region
        for (column, _), shown, text in zip(layout.columns, cells, whole, strict=True):
            if column not in ("project", "activity"):
                assert shown.plain == text.plain
    assert fitted[0][1][-1].plain.endswith("…")
    assert fitted[1][1][2].plain == "(i to show)"


def test_pick_layout_order():
    lines = [busy_line("Bash: " + "x" * 80)]
    picked = [LAYOUTS.index(pick_layout(lines, width - 2)) for width in (87, 86, 65, 64, 60)]
    assert picked == [0, 1, 1, 2, 2]
    assert pick_layout(lines, 30) == LAYOUTS[-1]  # too narrow for all: the last one
    assert pick_layout([], 70) == WIDE and pick_layout(lines, 0) == WIDE


def test_narrow_context_cells():
    cell = context_cell(ContextUsage(810_000, 1_000_000, True), CONFIG, 5)
    assert cell.plain == "████░  81%"
    assert style_of(cell, len(cell.plain) - 1) == "yellow"
    cell = context_cell(ContextUsage(850_000, 1_000_000, False), CONFIG, 0)
    assert (cell.plain, str(cell.style)) == ("~85%", "red")
    assert context_cell(ContextUsage(38_000, None, False), CONFIG, 0).plain == "38k"
    assert context_cell(None, CONFIG, 0).plain == "—"


async def test_columns_get_narrower_again(app):
    """When the activity gets longer, the project column gives room back (Textual
    narrows a column when its cells get shorter), so the activity stays on screen."""
    async with app.run_test(size=(85, 24)) as pilot:
        await settle(pilot)
        t = table(app)
        lines = table_lines(app.rows, NOW, CONFIG, False)

        def with_activity(activity):
            return [
                (key, (*cells[:7], Text(activity), *cells[8:]) if key != FOLD_KEY else cells)
                for key, cells in lines
            ]

        t.show(with_activity("—"))
        await pilot.pause()
        assert "project  feature-x" in t.plain_lines()[0]
        t.show(with_activity("Bash: " + "x" * 80))
        await pilot.pause()
        assert "project  featur…  opus" in t.plain_lines()[0]
        check_fitted(t, 85)


async def test_q_quits(app):
    async with app.run_test() as pilot:
        await settle(pilot)
        await pilot.press("q")
        await pilot.pause()
        assert not app.is_running


def test_table_lines_hide_idle_without_the_fold_when_none(adapters):
    rows = Collector(adapters=adapters, source=fixture_snapshot, config=CONFIG).refresh(NOW)
    busy = [r for r in rows if r.status != "idle"]
    assert [key for key, _ in table_lines(busy, NOW, CONFIG, show_idle=False)] == [COPILOT, CLAUDE]
    assert [key for key, _ in table_lines(rows, NOW, CONFIG, False, "no such")] == []


# Starting it


def test_drover_without_a_command_starts_the_tui(monkeypatch):
    started = []
    monkeypatch.setattr(ui_app, "run", lambda popup=False: started.append(popup) or 7)
    assert cli.main([]) == 7
    assert cli.main(["--popup"]) == 7
    assert started == [False, True]


def test_run_builds_the_app_from_the_user_config(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "drover").mkdir()
    (tmp_path / "drover" / "config.toml").write_text("[refresh]\npoll_seconds = 2\n")
    started = []
    monkeypatch.setattr(DroverApp, "run", lambda self: started.append(self))
    assert ui_app.run() == 0
    assert started[0].config.poll_seconds == 2.0 and not started[0].popup
    assert ui_app.run(popup=True) == 0
    assert started[1].popup
