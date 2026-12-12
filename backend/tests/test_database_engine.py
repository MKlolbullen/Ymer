# ruff: noqa: F811  (pytest fixtures shared from test_databases are arguments here)
"""Database engine v2: formulas, filtered and two-step rollups, date ranges, files and
people by name, through the HTTP API. The full blueprints are in test_blueprints.py."""

import json
import math
import time
import uuid

import pytest

from tests.test_databases import (  # noqa: F401
    add_property,
    add_row,
    db_url,
    projects,
    rows,
    schema,
    team,
    title_id,
)
from ymer import databases
from ymer.databases import ITEM_SIZE, MAX_COMPUTED, ROLLUP_FUNCTIONS, computed_size, rollup
from ymer.formulas import LIST_ITEM, STEP
from ymer.models import DatabaseProperty, Page, PropertyType

pytestmark = pytest.mark.db


def patch_row(client, team, database_id, row_id, values, status=200):
    resp = client.patch(
        db_url(team, database_id, f"/rows/{row_id}"),
        json={"values": values},
        headers=team.owner.headers,
    )
    assert resp.status_code == status, resp.get_json()
    return resp.get_json()


def by_title(client, team, database_id, title_id):
    return {r["values"][title_id]: r["values"] for r in rows(client, team, database_id)}


def test_formulas_compute_rename_and_refuse_bad_expressions(client, team, projects):
    p = projects
    double = add_property(
        client,
        team,
        team.tasks,
        name="Double",
        type="formula",
        config={"expression": 'prop("Points") * 2'},
    )
    label = add_property(
        client,
        team,
        team.tasks,
        name="Label",
        type="formula",
        config={"expression": 'if(prop("Done"), "done: " + prop("Name"), prop("Double") + " pts")'},
    )
    got = by_title(client, team, team.tasks, p.t_title)
    assert got["one"][double["id"]] == 6 and got["one"][label["id"]] == "done: one"
    assert got["two"][label["id"]] == "10 pts"

    # Renaming a property keeps formulas pointing at it.
    resp = client.patch(
        db_url(team, team.tasks, f"/properties/{p.points}"),
        json={"name": "Story points"},
        headers=team.owner.headers,
    )
    assert resp.status_code == 200
    props = {
        x["id"]: x
        for x in client.get(db_url(team, team.tasks), headers=team.owner.headers).get_json()[
            "properties"
        ]
    }
    assert props[double["id"]]["config"]["expression"] == 'prop("Story points") * 2'
    assert by_title(client, team, team.tasks, p.t_title)["two"][double["id"]] == 10

    for expression, message in [
        ('prop("Nope") + 1', "no property called"),
        ("1 +", "ends too early"),
    ]:
        resp = client.post(
            db_url(team, team.tasks, "/properties"),
            json={"name": "Bad", "type": "formula", "config": {"expression": expression}},
            headers=team.owner.headers,
        )
        assert resp.status_code == 422
        assert message in str(resp.get_json())
    # Formulas are computed: they cannot be written.
    resp = client.patch(
        db_url(team, team.tasks, f"/rows/{p.t1['id']}"),
        json={"values": {double["id"]: 3}},
        headers=team.owner.headers,
    )
    assert resp.status_code == 422


def test_an_expensive_formula_is_empty_and_a_deep_one_is_refused(client, team, projects):
    p = projects
    # A formula runs for every row on every read, so it may not hold the worker: these
    # used to take minutes (10 ** digits) or gigabytes (text growing twentyfold per level).
    grow = '"x"'
    for _ in range(12):
        grow = f'replace({grow}, "", "{"y" * 20}")'
    slow = add_property(
        client,
        team,
        team.tasks,
        name="Slow",
        type="formula",
        config={"expression": 'round(prop("Points") + 0.5, 3000000)'},
    )
    big = add_property(
        client, team, team.tasks, name="Big", type="formula", config={"expression": grow}
    )
    after = add_property(
        client,
        team,
        team.tasks,
        name="After",
        type="formula",
        config={"expression": 'if(empty(prop("Big")), "empty", "text")'},
    )
    got = by_title(client, team, team.tasks, p.t_title)
    assert got["one"][slow["id"]] == 3.5
    assert got["one"][big["id"]] is None and got["one"][after["id"]] == "empty"

    # Longer chains than Python will recurse through: refused, or stored and empty.
    for expression, status in [
        ("-" * 1500 + "1", 422),
        ("2^" * 900 + "2", 422),
        ("+".join(["1"] * 999), 201),
    ]:
        resp = client.post(
            db_url(team, team.tasks, "/properties"),
            json={"name": "Deep", "type": "formula", "config": {"expression": expression}},
            headers=team.owner.headers,
        )
        assert resp.status_code == status, expression[:20]
    deep = resp.get_json()["property"]["id"]
    assert by_title(client, team, team.tasks, p.t_title)["one"][deep] in (999, None)


def test_the_text_formulas_return_in_one_read_is_bounded(client, team, projects, monkeypatch):
    # One formula may build 100 000 characters, for every row and for every formula
    # property: a few thousand rows of that is gigabytes in one response. Past the limit
    # for one read the values still to come are empty. Numbers too: a length or a count
    # of text that was left empty would be a wrong number, not a missing one.
    p = projects
    wide = add_property(
        client,
        team,
        team.tasks,
        name="Wide",
        type="formula",
        config={"expression": f'prop("Name") + "{"w" * 60}"'},
    )
    count = add_property(
        client,
        team,
        team.tasks,
        name="Count",
        type="formula",
        config={"expression": 'length(prop("Wide"))'},
    )
    got = by_title(client, team, team.tasks, p.t_title)
    assert [got[t][count["id"]] for t in ("one", "two", "three")] == [63, 63, 65]

    monkeypatch.setattr("ymer.databases.MAX_COMPUTED", 130)
    got = by_title(client, team, team.tasks, p.t_title)
    assert [got[t][wide["id"]] for t in ("one", "two", "three")] == [
        "one" + "w" * 60,
        "two" + "w" * 60,
        None,
    ]
    assert [got[t][count["id"]] for t in ("one", "two", "three")] == [None, None, None]


def formula(client, team, database_id, name, expression):
    made = add_property(
        client, team, database_id, name=name, type="formula", config={"expression": expression}
    )
    return made["id"]


def rollup_of(client, team, database_id, name, relation, target, function, **config):
    config |= {
        "relation_property_id": relation,
        "target_property_id": target,
        "function": function,
    }
    return add_property(client, team, database_id, name=name, type="rollup", config=config)["id"]


def test_formulas_that_read_a_long_text_over_and_over_do_not_hold_the_read(client, team):
    # One evaluation being bounded was not enough: twenty formula properties that each
    # searched 87 000 dashes for a number 22 times took 50 ms for every row, ten seconds
    # to read ten rows, and as long again to add or change one.
    for _ in range(10):
        add_row(client, team, team.tasks)
    dashes = f'replace(replace("{"-" * 100}", "", "{"-" * 40}"), "", "{"-" * 20}")'
    text = formula(client, team, team.tasks, "D", dashes)
    scan = "+".join(['tonumber(prop("D"))'] * 22)
    scans = [formula(client, team, team.tasks, f"S{i}", scan) for i in range(20)]
    started = time.process_time()
    got = rows(client, team, team.tasks, who=team.viewer)
    took = time.process_time() - started
    assert took < 4, took  # of this process's own time: it is under a second now
    assert all(len(r["values"][text]) == 86_960 for r in got)
    assert all(r["values"][s] is None for r in got for s in scans)


def test_the_work_of_one_read_is_bounded(client, team, projects, monkeypatch, caplog):
    # A read computes every formula and rollup for every row. Each is counted
    # (ymer.formulas.Work), and when the read has done all it may, the values still to
    # come are empty: the rest of that property, and the computed properties after it.
    p = projects
    double = formula(client, team, team.tasks, "Double", 'prop("Points") * 2')  # three steps
    after = formula(client, team, team.tasks, "After", 'prop("Double") + 1')
    total = rollup_of(client, team, p.projects, "Total", p.reverse["id"], p.points, "sum")
    titles = ("one", "two", "three")
    got = by_title(client, team, team.tasks, p.t_title)
    assert [got[t][double] for t in titles] == [6, 10, 2]
    assert [got[t][after] for t in titles] == [7, 11, 3]
    assert "computed more" not in caplog.text

    monkeypatch.setattr("ymer.databases.MAX_READ_WORK", 7 * STEP)
    got = by_title(client, team, team.tasks, p.t_title)
    assert [got[t][double] for t in titles] == [6, 10, None]
    assert [got[t][after] for t in titles] == [None, None, None]
    assert caplog.text.count("computed more than one read may (work)") == 1

    # A rollup: a step for each row it reaches and a list item for each value it reads.
    monkeypatch.setattr("ymer.databases.MAX_READ_WORK", 2 * (STEP + LIST_ITEM) + 1)
    got = by_title(client, team, p.projects, p.p_title)
    assert (got["Alpha"][total], got["Beta"][total]) == (8, None)
    monkeypatch.setattr("ymer.databases.MAX_READ_WORK", 3 * (STEP + LIST_ITEM) + 1)
    got = by_title(client, team, p.projects, p.p_title)
    assert (got["Alpha"][total], got["Beta"][total]) == (8, 1)


def test_comparing_with_this_row_in_a_rollup_filter_is_counted_as_work(
    client, team, projects, monkeypatch
):
    # The filter runs for every pair of rows, and a value can be a long text or list.
    p = projects
    others = rollup_of(
        client,
        team,
        p.projects,
        "Others",
        p.reverse["id"],
        p.points,
        "sum",
        filters=[{"property_id": p.t_title, "op": "not_equals", "value": {"this": p.p_title}}],
    )
    reach = 2 * (STEP + LIST_ITEM)  # Alpha's two tasks and their points
    compare = 2 * STEP + len("Alpha") + len("one") + len("Alpha") + len("two")
    monkeypatch.setattr("ymer.databases.MAX_READ_WORK", reach + compare + 1)
    assert by_title(client, team, p.projects, p.p_title)["Alpha"][others] == 8
    monkeypatch.setattr("ymer.databases.MAX_READ_WORK", reach + compare)
    assert by_title(client, team, p.projects, p.p_title)["Alpha"][others] is None


def view_of(client, team, database_id, **config):
    resp = client.post(
        db_url(team, database_id, "/views"),
        json={"name": "V", "type": "table", "config": config},
        headers=team.owner.headers,
    )
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()["view"]["id"]


def test_filters_and_sorts_on_thousands_of_options_do_not_hold_the_read(client, team):
    # A compare looked an option's name up by reading through the property's options,
    # once for every option a row had selected: with 1 000 options, all selected, ten
    # filters of one rollup over a hundred pairs of rows took ten seconds, and four times
    # as long for twice the options. A view's filters and sorts did the same.
    source = team.new_database("Source")
    tags = add_property(
        client,
        team,
        source,
        name="Tags",
        type="multi_select",
        config={"options": [{"name": f"o{i}"} for i in range(2000)]},
    )
    ids = [o["id"] for o in tags["config"]["options"]]
    late = add_row(client, team, source, {tags["id"]: ids[-1:]})["id"]
    linked = [add_row(client, team, source, {tags["id"]: ids})["id"] for _ in range(5)]
    relation = add_property(
        client, team, team.tasks, name="Rel", type="relation", config={"database_id": source}
    )
    mine = add_property(client, team, team.tasks, name="Mine", type="text")
    for _ in range(5):
        add_row(client, team, team.tasks, {relation["id"]: linked, mine["id"]: "o7"})
    s_title = next(
        x["id"] for x in schema(client, team, source)["properties"] if x["type"] == "title"
    )
    this = {"property_id": tags["id"], "op": "contains", "value": {"this": mine["id"]}}
    constant = {"property_id": tags["id"], "op": "not_contains", "value": "zzz"}
    counted = rollup_of(
        client,
        team,
        team.tasks,
        "Counted",
        relation["id"],
        s_title,
        "count",
        filters=[this] * 5 + [constant] * 5,
    )
    view = view_of(
        client, team, source, filters=[constant] * 20, sorts=[{"property_id": tags["id"]}]
    )
    started = time.process_time()
    got = rows(client, team, team.tasks, who=team.viewer)
    shown = rows(client, team, source, who=team.viewer, view_id=view)
    took = time.process_time() - started
    assert took < 2, took  # of this process's own time: it is a tenth of a second now
    assert [r["values"][counted] for r in got] == [5] * 5
    # Sorted by the first of a row's options, in the order the property lists them.
    assert [r["id"] for r in shown] == [*linked, late]


def test_every_compare_of_a_filter_is_counted_as_work(client, team, projects, monkeypatch, caplog):
    # Also with a value written in the filter: it is compared with every row a relation
    # leads to, and both it and the row's value can be long lists.
    p = projects
    long = rollup_of(
        client,
        team,
        p.projects,
        "Long",
        p.reverse["id"],
        p.points,
        "sum",
        filters=[{"property_id": p.t_title, "op": "not_in", "value": ["one", "seven"]}],
    )
    reach = 2 * STEP + LIST_ITEM  # Alpha's two tasks, and the points of the one that passes
    listed = 2 * LIST_ITEM + len("one") + len("seven")
    compare = 2 * (STEP + listed) + 2 * (len("one") + len("two"))
    monkeypatch.setattr("ymer.databases.MAX_READ_WORK", reach + compare + 1)
    assert by_title(client, team, p.projects, p.p_title)["Alpha"][long] == 5
    monkeypatch.setattr("ymer.databases.MAX_READ_WORK", reach + compare)
    assert by_title(client, team, p.projects, p.p_title)["Alpha"][long] is None

    # A view's filters may do as much again. The row the work runs out on is left out
    # with those after it, as computed values are empty past the limit.
    monkeypatch.undo()
    caplog.clear()
    view = view_of(
        client,
        team,
        team.tasks,
        filters=[{"property_id": p.t_title, "op": "not_in", "value": ["two", "seven"]}],
    )

    def names():
        return [r["values"][p.t_title] for r in rows(client, team, team.tasks, view_id=view)]

    assert names() == ["one", "three"] and "computed more" not in caplog.text
    listed = 2 * LIST_ITEM + len("two") + len("seven")
    compare = 3 * (STEP + listed) + 2 * (len("one") + len("two") + len("three"))
    monkeypatch.setattr("ymer.databases.MAX_READ_WORK", compare + 1)
    assert names() == ["one", "three"] and "computed more" not in caplog.text
    monkeypatch.setattr("ymer.databases.MAX_READ_WORK", compare)
    assert names() == ["one"]
    assert caplog.text.count("computed more than one read may (view)") == 1

    # A row is shown when it has passed every filter: none has, once the work ran out
    # before the last of them.
    caplog.clear()
    passes = {"property_id": p.t_title, "op": "is_not_empty"}
    resp = client.patch(
        db_url(team, team.tasks, f"/views/{view}"),
        json={"config": {"filters": [passes, passes, passes]}},
        headers=team.owner.headers,
    )
    assert resp.status_code == 200, resp.get_json()
    monkeypatch.setattr("ymer.databases.MAX_READ_WORK", 3 * (STEP + len("None")) + 1)
    assert names() == []
    assert caplog.text.count("computed more than one read may (view)") == 1


def counted(monkeypatch, name):
    """Counts the calls of a function of ymer.databases, in ``calls[0]``."""
    real, calls = getattr(databases, name), [0]

    def counting(*args, **kwargs):
        calls[0] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(databases, name, counting)
    return calls


def test_the_options_of_a_select_are_looked_up_once_for_a_read(client, team, projects, monkeypatch):
    # A "top_option" rollup put the options of its target in order again for every row
    # of its database, linked or not, and every filter of every rollup made their names
    # again. None of that is counted as work: with 10 000 options, thirty such rollups
    # held a read of 2 000 rows for half a minute, and nothing was logged.
    p = projects
    status = add_property(
        client,
        team,
        team.tasks,
        name="Status",
        type="select",
        config={"options": [{"name": f"o{i}"} for i in range(40)]},
    )
    ids = [o["id"] for o in status["config"]["options"]]
    patch_row(client, team, team.tasks, p.t1["id"], {status["id"]: ids[7]})
    patch_row(client, team, team.tasks, p.t2["id"], {status["id"]: ids[3]})
    is_o3 = {"property_id": status["id"], "op": "equals", "value": "O3"}
    mine = {"property_id": status["id"], "op": "not_equals", "value": {"this": p.p_title}}
    tops, counts = [], []
    for i in range(3):
        tops.append(
            rollup_of(
                client, team, p.projects, f"Top {i}", p.reverse["id"], status["id"], "top_option"
            )
        )
        counts.append(
            rollup_of(
                client,
                team,
                p.projects,
                f"Count {i}",
                p.reverse["id"],
                p.t_title,
                "count",
                filters=[is_o3] * 5 + [mine] * 5,
            )
        )
    for _ in range(20):
        add_row(client, team, p.projects)

    order, names = counted(monkeypatch, "_option_order"), counted(monkeypatch, "_option_names")
    got = by_title(client, team, p.projects, p.p_title)
    assert [got["Alpha"][top] for top in tops] == ["o3"] * 3
    assert [got["Beta"][top] for top in tops] == [None] * 3
    assert [got["Alpha"][count] for count in counts] == [1] * 3
    # Once for the property: not for each of 22 rows, 3 rollups or 30 filters.
    assert (order[0], names[0]) == (1, 1)

    # A view's filters make the names once as well, however many of them there are.
    view = view_of(client, team, team.tasks, filters=[is_o3] * 20)
    names[0] = 0
    assert [r["id"] for r in rows(client, team, team.tasks, view_id=view)] == [p.t2["id"]]
    assert names[0] == 1


def test_what_rollups_return_is_bounded_with_what_formulas_return(
    client, team, projects, monkeypatch, caplog
):
    # A rollup hands on what it reads once for every linked row, so "show original" over
    # a formula's text multiplied it by the number of links, outside the formulas' limit.
    p = projects
    w = "w" * 60
    wide = formula(client, team, team.tasks, "Wide", f'prop("Name") + "{w}"')
    every = rollup_of(client, team, p.projects, "Every", p.reverse["id"], wide, "show_original")
    last = rollup_of(client, team, p.projects, "Last", p.reverse["id"], wide, "max")
    count = rollup_of(client, team, p.projects, "Count", p.reverse["id"], p.points, "count_values")
    got = by_title(client, team, p.projects, p.p_title)
    assert got["Alpha"][every] == ["one" + w, "two" + w] and got["Beta"][every] == ["three" + w]
    assert (got["Alpha"][last], got["Alpha"][count]) == ("two" + w, 2)

    # The formula's three texts, and Alpha's list of two of them.
    monkeypatch.setattr("ymer.databases.MAX_COMPUTED", 63 + 63 + 65 + 2 * (ITEM_SIZE + 63))
    got = by_title(client, team, p.projects, p.p_title)
    assert got["Alpha"][every] == ["one" + w, "two" + w] and got["Beta"][every] is None
    # Nothing after that is computed: a count of values would be of what was left out.
    assert (got["Alpha"][last], got["Alpha"][count]) == (None, None)
    assert caplog.text.count("computed more than one read may (size)") == 1


def test_a_rollup_does_not_read_more_values_than_a_read_could_return(
    client, team, projects, monkeypatch, caplog
):
    # Also when it only counts them: two relations can lead to the same rows many times
    # over, each time with all their values.
    p = projects
    count = rollup_of(client, team, p.projects, "Count", p.reverse["id"], p.points, "count_values")
    monkeypatch.setattr("ymer.databases.MAX_COMPUTED", 2 * ITEM_SIZE)
    got = by_title(client, team, p.projects, p.p_title)
    assert (got["Alpha"][count], got["Beta"][count]) == (2, 1)
    monkeypatch.setattr("ymer.databases.MAX_COMPUTED", 2 * ITEM_SIZE - 1)
    got = by_title(client, team, p.projects, p.p_title)
    assert (got["Alpha"][count], got["Beta"][count]) == (None, None)
    assert caplog.text.count("computed more than one read may (size)") == 1


def test_rollups_of_rollups_cannot_multiply_without_end(client, team, monkeypatch):
    # Two databases linked both ways, and rollups that each show the one before: every
    # level is as many times larger as a row has links (ten rows a side reached 40 MB
    # at the sixth level, with nothing but one-letter titles).
    a, b = team.tasks, team.new_database("B")
    resp = client.post(
        db_url(team, a, "/properties"),
        json={
            "name": "To B",
            "type": "relation",
            "config": {"database_id": b},
            "two_way": True,
            "reverse_name": "To A",
        },
        headers=team.owner.headers,
    )
    to_b, to_a = resp.get_json()["property"]["id"], resp.get_json()["reverse_property"]["id"]
    b_title = next(x["id"] for x in schema(client, team, b)["properties"] if x["type"] == "title")
    b_rows = [add_row(client, team, b, {b_title: "x"})["id"] for _ in range(3)]
    for _ in range(3):
        add_row(client, team, a, {to_b: b_rows})
    r1 = rollup_of(client, team, a, "R1", to_b, b_title, "show_original")
    r2 = rollup_of(client, team, b, "R2", to_a, r1, "show_original")
    r3 = rollup_of(client, team, a, "R3", to_b, r2, "show_original")
    r4 = rollup_of(client, team, b, "R4", to_a, r3, "show_original")
    got = rows(client, team, b)
    assert [len(r["values"][r2]) for r in got] == [9, 9, 9]
    assert [len(r["values"][r4]) for r in got] == [81, 81, 81]

    # Each value is "x" and a list item; R1 to R3 for three rows, and one row of R4.
    one = 1 + ITEM_SIZE
    monkeypatch.setattr("ymer.databases.MAX_COMPUTED", 3 * (3 + 9 + 27) * one + 81 * one)
    got = rows(client, team, b)
    assert [len(r["values"][r2]) for r in got] == [9, 9, 9]
    assert [r["values"][r4] and len(r["values"][r4]) for r in got] == [81, None, None]


def test_text_other_than_ascii_is_counted_as_the_response_sends_it(client, team):
    # 20 million emoji are 240 MB of JSON: a limit in characters is twelve times too kind.
    # Nor are quotes, backslashes and control characters: "\u0001" is six bytes too.
    for text in ("plain", "smörgås", "😀" * 5, "a😀å", "", 'say "hi"', "a\\b", "\x01\x1f\x7f\n\t"):
        assert computed_size(text) == len(json.dumps(text)) - 2, text  # less the quotes
    assert computed_size(["å", 2, None, "x"]) == 4 * ITEM_SIZE + 6 + 1 + 1
    assert computed_size([0.333333, 1.5e30, True]) == 3 * ITEM_SIZE + 8 + 7
    assert computed_size([{"start": "2026-01-01", "end": None}]) == 3 * ITEM_SIZE + 10

    # Five rows of 86 960 emoji each, shown by six rows that link to all five: 31 MB.
    source = team.new_database("Source")
    linked = [add_row(client, team, source)["id"] for _ in range(5)]
    relation = add_property(
        client, team, team.tasks, name="Rel", type="relation", config={"database_id": source}
    )
    for _ in range(6):
        add_row(client, team, team.tasks, {relation["id"]: linked})
    emoji = f'replace(replace("{"😀" * 100}", "", "{"😀" * 40}"), "", "{"😀" * 20}")'
    big = formula(client, team, source, "Big", emoji)
    every = rollup_of(client, team, team.tasks, "All", relation["id"], big, "show_original")
    resp = client.get(db_url(team, team.tasks, "/rows"), headers=team.viewer.headers)
    assert resp.status_code == 200 and len(resp.data) < MAX_COMPUTED
    shown = [r["values"][every] for r in resp.get_json()["rows"]]
    assert [v and len(v) for v in shown] == [5, 5, None, None, None, None]


def test_control_characters_are_counted_as_the_response_sends_them(client, team):
    # 86 960 characters of U+0001 are 522 kB in the response, and were counted as 87 kB:
    # a read stopped at 120 MB, not at 20.
    for _ in range(60):
        add_row(client, team, team.tasks)
    c = "\x01"
    big = formula(
        client,
        team,
        team.tasks,
        "Big",
        f'replace(replace("{c * 100}", "", "{c * 40}"), "", "{c * 20}")',
    )
    resp = client.get(db_url(team, team.tasks, "/rows"), headers=team.viewer.headers)
    assert resp.status_code == 200 and len(resp.data) < 1.1 * MAX_COMPUTED
    shown = [r["values"][big] for r in resp.get_json()["rows"]]
    assert shown[0] == c * 86_960 and shown[-1] is None


def test_properties_that_depend_on_each_other_come_back_empty(client, team, projects):
    p = projects
    a = add_property(client, team, team.tasks, name="A", type="formula", config={"expression": "1"})
    b = add_property(
        client, team, team.tasks, name="B", type="formula", config={"expression": 'prop("A") + 1'}
    )
    resp = client.patch(
        db_url(team, team.tasks, f"/properties/{a['id']}"),
        json={"config": {"expression": 'prop("B") + 1'}},
        headers=team.owner.headers,
    )
    assert resp.status_code == 200
    one = by_title(client, team, team.tasks, p.t_title)["one"]
    assert one[a["id"]] is None or one[b["id"]] is None  # no endless loop, no error


def chain_of_formulas(db, team, length):
    """F0 = 1 and every next one the one before plus 1, listed last one first."""
    tasks = db.get(Page, uuid.UUID(team.tasks))
    made = [
        DatabaseProperty(
            workspace_id=tasks.workspace_id,
            database_id=tasks.id,
            name=f"F{i}",
            type=PropertyType.FORMULA,
            config={"expression": f'prop("F{i - 1}") + 1' if i else "1"},
            position=-i,
        )
        for i in range(length)
    ]
    db.add_all(made)
    db.commit()
    return [str(prop.id) for prop in made]


def test_a_long_chain_of_formulas_is_computed_from_its_far_end(client, team, db):
    # A property is computed when the first one that builds on it asks for it, and
    # that one when its own is asked for: 240 formulas that each add to the one before,
    # read last one first, went deeper than Python calls can, and every read of the
    # database was a server error until someone deleted a property.
    add_row(client, team, team.tasks)
    chain = chain_of_formulas(db, team, 400)
    (row,) = rows(client, team, team.tasks, who=team.viewer)
    assert [row["values"][prop] for prop in chain] == list(range(1, 401))


def test_a_long_loop_of_formulas_comes_back_empty(client, team, db, monkeypatch):
    # A loop longer than the chain that is computed in one go still ends.
    monkeypatch.setattr("ymer.databases.MAX_NESTED", 4)
    add_row(client, team, team.tasks)
    chain = chain_of_formulas(db, team, 30)
    db.get(DatabaseProperty, uuid.UUID(chain[0])).config = {"expression": 'prop("F29") + 1'}
    db.commit()
    (row,) = rows(client, team, team.tasks, who=team.viewer)
    assert {row["values"][prop] for prop in chain} == {None}

    # Without the loop the chain is right, however few are taken at a time.
    db.get(DatabaseProperty, uuid.UUID(chain[0])).config = {"expression": "1"}
    db.commit()
    (row,) = rows(client, team, team.tasks, who=team.viewer)
    assert [row["values"][prop] for prop in chain] == list(range(1, 31))


def test_thousands_of_computed_properties_are_not_looked_up_one_by_one(client, team, db):
    # Every formula listed all the properties of its database by name to find the ones
    # it reads: with 3 000 formulas a read took three seconds, with 10 000 half a minute.
    add_row(client, team, team.tasks)
    tasks = db.get(Page, uuid.UUID(team.tasks))
    for i in range(3000):
        db.add(
            DatabaseProperty(
                workspace_id=tasks.workspace_id,
                database_id=tasks.id,
                name=f"N{i}",
                type=PropertyType.FORMULA,
                config={"expression": 'prop("name") + "!"'},
                position=i + 1,
            )
        )
    db.commit()
    title = title_id(client, team, team.tasks)
    started = time.process_time()
    (row,) = rows(client, team, team.tasks, who=team.viewer)
    took = time.process_time() - started
    assert took < 1.5, took  # of this process's own time: a fifth of a second now
    assert len(row["values"]) == 3001 and set(row["values"].values()) == {None, "!"}
    assert row["values"][title] is None


def test_rollups_filter_follow_two_relations_and_build_on_formulas(client, team, projects):
    p = projects
    # Projects <- Tasks: points of tasks not done; a weighted average; a formula's sum.
    open_points = add_property(
        client,
        team,
        p.projects,
        name="Open points",
        type="rollup",
        config={
            "relation_property_id": p.reverse["id"],
            "target_property_id": p.points,
            "function": "sum",
            "filters": [{"property_id": p.done, "op": "is_empty"}],
        },
    )
    double = add_property(
        client,
        team,
        team.tasks,
        name="Double",
        type="formula",
        config={"expression": 'prop("Points") * 2'},
    )
    doubled = add_property(
        client,
        team,
        p.projects,
        name="Doubled",
        type="rollup",
        config={
            "relation_property_id": p.reverse["id"],
            "target_property_id": double["id"],
            "function": "sum",
        },
    )
    weighted = add_property(
        client,
        team,
        p.projects,
        name="Weighted",
        type="rollup",
        config={
            "relation_property_id": p.reverse["id"],
            "target_property_id": p.points,
            "weight_property_id": p.points,
            "function": "weighted_average",
        },
    )
    got = by_title(client, team, p.projects, p.p_title)
    assert got["Alpha"][open_points["id"]] == 5
    assert got["Alpha"][doubled["id"]] == 16
    assert got["Alpha"][weighted["id"]] == pytest.approx((3 * 3 + 5 * 5) / 8)
    assert got["Beta"][open_points["id"]] == 1

    # Tasks -> Project -> Tasks: the points of the other tasks in the same project.
    siblings = add_property(
        client,
        team,
        team.tasks,
        name="Project points",
        type="rollup",
        config={
            "relation_property_id": p.forward["id"],
            "through_property_id": p.reverse["id"],
            "target_property_id": p.points,
            "function": "sum",
            "through_filters": [
                {
                    "property_id": p.forward["id"],
                    "op": "contains",
                    "value": {"this": p.forward["id"]},
                }
            ],
        },
    )
    tasks = by_title(client, team, team.tasks, p.t_title)
    assert tasks["one"][siblings["id"]] == 8 and tasks["three"][siblings["id"]] == 1

    # Bad configs are refused.
    for config in [
        {**doubled["config"], "function": "weighted_average"},  # no weight
        {**doubled["config"], "through_property_id": p.points},  # not a relation
        {**doubled["config"], "filters": [{"property_id": p.p_title, "op": "equals"}]},
        {**doubled["config"], "function": "top_option"},  # not a select
    ]:
        resp = client.post(
            db_url(team, p.projects, "/properties"),
            json={"name": "Bad", "type": "rollup", "config": config},
            headers=team.owner.headers,
        )
        assert resp.status_code == 422, config


def test_date_ranges_files_and_people_by_name(client, team, projects):
    p = projects
    dates = add_property(client, team, team.tasks, name="When", type="date_range")
    files = add_property(client, team, team.tasks, name="Files", type="file")
    people = add_property(client, team, team.tasks, name="People", type="person")
    row = patch_row(
        client,
        team,
        team.tasks,
        p.t1["id"],
        {
            dates["id"]: {"start": "2026-11-02", "end": "2026-12-04"},
            files["id"]: [{"url": "s3://bucket/roe/ENG-001.pdf"}, "https://example.com/a.pdf"],
            people["id"]: [{"name": "Editor"}, {"name": "Ada Outsider"}, str(team.viewer.id)],
        },
    )["row"]["values"]
    assert row[dates["id"]] == {"start": "2026-11-02", "end": "2026-12-04"}
    assert row[files["id"]] == [
        {"name": "ENG-001.pdf", "url": "s3://bucket/roe/ENG-001.pdf"},
        {"name": "a.pdf", "url": "https://example.com/a.pdf"},
    ]
    # "Editor" is a member's name: stored as that member. The other name stays a name.
    assert row[people["id"]] == [
        {"id": str(team.editor.id), "display_name": "Editor"},
        {"id": None, "display_name": "Ada Outsider"},
        {"id": str(team.viewer.id), "display_name": "Viewer"},
    ]
    for bad in [
        {dates["id"]: {"start": "2026-12-04", "end": "2026-11-02"}},
        {files["id"]: [{"url": "javascript:alert(1)"}]},
        {files["id"]: [{"file_id": "00000000-0000-0000-0000-000000000000"}]},
        {people["id"]: ["not-a-member"]},
    ]:
        patch_row(client, team, team.tasks, p.t1["id"], bad, status=422)

    # Views filter and sort the new types; "is any of" works on selects and text.
    view = client.post(
        db_url(team, team.tasks, "/views"),
        json={
            "name": "In range",
            "type": "table",
            "config": {
                "filters": [
                    {"property_id": dates["id"], "op": "equals", "value": "2026-11-20"},
                    {"property_id": people["id"], "op": "contains", "value": "Ada Outsider"},
                    {"property_id": p.t_title, "op": "in", "value": ["one", "two"]},
                ],
                "sorts": [{"property_id": dates["id"], "direction": "desc"}],
            },
        },
        headers=team.owner.headers,
    ).get_json()["view"]
    shown = rows(client, team, team.tasks, view_id=view["id"])
    assert [r["values"][p.t_title] for r in shown] == ["one"]

    # Text becomes people (matched by name) and date ranges become dates.
    note = add_property(client, team, team.tasks, name="Who", type="text")
    patch_row(client, team, team.tasks, p.t2["id"], {note["id"]: "Owner, Someone Else"})
    resp = client.patch(
        db_url(team, team.tasks, f"/properties/{note['id']}"),
        json={"type": "person"},
        headers=team.owner.headers,
    )
    assert resp.status_code == 200
    two = by_title(client, team, team.tasks, p.t_title)["two"]
    assert two[note["id"]] == [
        {"id": str(team.owner.id), "display_name": "Owner"},
        {"id": None, "display_name": "Someone Else"},
    ]
    resp = client.patch(
        db_url(team, team.tasks, f"/properties/{dates['id']}"),
        json={"type": "date"},
        headers=team.owner.headers,
    )
    assert resp.status_code == 200
    assert by_title(client, team, team.tasks, p.t_title)["one"][dates["id"]] == "2026-11-02"


def test_rollups_survive_their_target_changing_type(client, team, projects):
    """A rollup is checked against its target when it is saved; the target can change
    type afterwards, and a value of another shape may not fail the whole database."""
    p = projects
    status = add_property(
        client,
        team,
        team.tasks,
        name="Status",
        type="select",
        config={"options": [{"name": "Open"}, {"name": "Done"}]},
    )
    open_, done = (o["id"] for o in status["config"]["options"])
    patch_row(client, team, team.tasks, p.t1["id"], {status["id"]: done})
    patch_row(client, team, team.tasks, p.t2["id"], {status["id"]: open_})
    rollups = {
        function: add_property(
            client,
            team,
            p.projects,
            name=function,
            type="rollup",
            config={
                "relation_property_id": p.reverse["id"],
                "target_property_id": status["id"],
                "weight_property_id": p.points,
                "function": function,
            },
        )["id"]
        for function in sorted(ROLLUP_FUNCTIONS)
    }
    alpha = by_title(client, team, p.projects, p.p_title)["Alpha"]
    assert alpha[rollups["top_option"]] == "Open"

    values = {
        "date_range": {"start": "2026-01-01", "end": "2026-01-05"},
        "multi_select": None,
        "number": 4,
        "checkbox": True,
        "text": "plain",
        "date": "2026-02-01",
        "url": "https://example.com",
        "person": [str(team.editor.id)],
        "file": [{"name": "spec", "url": "https://example.com/spec.pdf"}],
        "select": None,
    }
    for new_type, value in values.items():
        resp = client.patch(
            db_url(team, team.tasks, f"/properties/{status['id']}"),
            json={"type": new_type},
            headers=team.owner.headers,
        )
        assert resp.status_code == 200, resp.get_json()
        if value is not None:
            patch_row(client, team, team.tasks, p.t1["id"], {status["id"]: value})
        alpha = by_title(client, team, p.projects, p.p_title)["Alpha"]
        assert alpha[rollups["count"]] == 2, new_type
        if new_type == "date_range":
            assert alpha[rollups["top_option"]] is None
            assert alpha[rollups["max"]] == "2026-01-05"


def strict_json(resp):
    """The body as a browser reads it: NaN and Infinity are not JSON."""

    def not_json(name):
        raise ValueError(name)

    return json.loads(resp.get_data(as_text=True), parse_constant=not_json)


def test_a_rollup_or_chart_too_large_for_a_number_is_empty(client, team, projects):
    # A number can be as large as 1.8e308, and two of those add up to more than a
    # number can be. PostgreSQL hands such numbers back whole, and adding them up failed
    # in the rollup: every read of the database was a server error. As fractions the sum
    # was sent as Infinity, which is not JSON.
    p = projects
    huge = 1.5e308
    for task in (p.t1, p.t2):
        patch_row(client, team, team.tasks, task["id"], {p.points: huge})
    made = {
        function: rollup_of(
            client,
            team,
            p.projects,
            function,
            p.reverse["id"],
            p.points,
            function,
            weight_property_id=p.points,
        )
        for function in ("sum", "average", "median", "weighted_average", "max", "count_values")
    }
    resp = client.get(db_url(team, p.projects, "/rows"), headers=team.viewer.headers)
    assert resp.status_code == 200
    alpha, beta = (r["values"] for r in strict_json(resp)["rows"])
    assert alpha[made["sum"]] is None and alpha[made["weighted_average"]] is None
    assert [float(alpha[made[f]]) for f in ("average", "median", "max")] == [huge] * 3
    assert alpha[made["count_values"]] == 2
    assert [beta[made[f]] for f in ("sum", "average", "median", "weighted_average")] == [1] * 4

    for function in ROLLUP_FUNCTIONS:
        numbers = [int(huge), int(huge), huge, -huge, 2**70, 0.5]
        got = rollup(function, numbers, 6, pairs=[(v, v) for v in numbers], options=[])
        assert got is None or isinstance(got, list) or math.isfinite(got), function

    chart = {"kind": "bar", "aggregate": "sum", "measure": p.points}
    for config in (chart, chart | {"aggregate": "average"}):
        resp = client.post(
            db_url(team, team.tasks, "/chart"), json={"config": config}, headers=team.viewer.headers
        )
        assert resp.status_code == 200
        assert strict_json(resp)["chart"]["series"][0]["data"] == [None]

    # Sorting the groups by value adds up their series. Two numbers that large are
    # whole numbers when they are sent, and adding a fraction to their sum failed.
    patch_row(client, team, team.tasks, p.t2["id"], {p.points: 0.5})
    patch_row(client, team, team.tasks, p.t3["id"], {p.points: huge})
    by_value = chart | {"aggregate": "max", "split_by": p.t_title, "sort": "value_desc"}
    resp = client.post(
        db_url(team, team.tasks, "/chart"), json={"config": by_value}, headers=team.viewer.headers
    )
    assert resp.status_code == 200
    series = {s["name"]: float(s["data"][0]) for s in strict_json(resp)["chart"]["series"]}
    assert series == {"one": huge, "three": huge, "two": 0.5}


def test_a_chart_groups_by_a_formula_that_is_a_list_in_some_rows_only(client, team, projects):
    # The groups of a list were put in order as (0, text) and those of one value as
    # (0, 0, number) or (0, 1, text): sorting a chart that had both compared a text
    # with a number, a server error.
    p = projects
    mixed = formula(
        client, team, p.projects, "Mixed", 'if(prop("Name") == "Alpha", prop("Tasks"), 5)'
    )
    values = by_title(client, team, p.projects, p.p_title)
    assert (values["Alpha"][mixed], values["Beta"][mixed]) == (["one", "two"], 5)
    resp = client.post(
        db_url(team, p.projects, "/chart"),
        json={"config": {"x": mixed}},
        headers=team.viewer.headers,
    )
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["chart"]["labels"] == ["5", "one", "two"]
    assert resp.get_json()["chart"]["series"][0]["data"] == [1, 1, 1]


def test_every_rollup_function_takes_any_mix_of_values():
    mixed = [{"start": "2026-01-01", "end": None}, "text", 3, 2.5, True, {"odd": [1]}, "Open"]
    for function in ROLLUP_FUNCTIONS:
        rollup(function, mixed, 4, pairs=[(v, v) for v in mixed], options=["Done", "Open"])
        rollup(function, [], 0, pairs=[], options=None)
    assert rollup("top_option", mixed, 4, options=["Done", "Open"]) == "Open"
