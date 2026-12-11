"""The formula language (ymer.formulas) on its own."""

import pytest

from ymer.formulas import (
    MAX_TEXT,
    MAX_WORK,
    STEP,
    FormulaError,
    Work,
    compile_formula,
    evaluate,
    references,
    rename_property,
)


def run(text: str, **values):
    values = {k.replace("_", " "): v for k, v in values.items()}
    return evaluate(compile_formula(text), values.get)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1 + 2 * 3", 7),
        ("(1 + 2) * 3", 9),
        ("2 ^ 3 ^ 2", 512),
        ("-2 ^ 2", -4),
        ("7 % 4", 3),
        ("10 / 4", 2.5),
        ("1 / 0", None),
        ('"a" + 1', "a1"),
        ('concat("x", 2, true)', "x2true"),
        ("1 == 1 and 2 > 1", True),
        ("not (1 > 2) && !false", True),
        ("1 = 1", True),
        ('"ABC" == "abc"', True),
        ("round(2.345, 2)", 2.35),
        ("round(-2.5)", -3),
        ("floor(2.7) + ceil(2.1)", 5),
        ("min(3, 1, 2) + max(1, 5)", 6),
        ('if(true, "yes", "no")', "yes"),
        ('if(false, "yes")', None),
        ("ifs(false, 1, false, 2, 3)", 3),
        ("ifs(false, 1)", None),
        ('length("hello")', 5),
        ('upper("a") + lower("B")', "Ab"),
        ('contains("Systems Security", "security")', True),
        ('replace("a-b", "-", "+")', "a+b"),
        ('toNumber("about 42 points")', 42),
        ('dateBetween("2026-12-04", "2026-11-02", "days")', 32),
        ('dateBetween("2026-12-04", "2026-11-02", "months")', 1),
        ('dateAdd("2026-01-31", 1, "months")', "2026-02-28"),
        ('dateAdd("2026-11-02", 2, "weeks")', "2026-11-16"),
        ('year("2026-11-02") * 100 + month("2026-11-02")', 202611),
        ("null", None),
    ],
)
def test_expressions(text, expected):
    assert run(text) == expected


def test_properties_lookups_and_empty_values():
    pct = 'prop("Score") / prop("Max Points") * 100'
    assert run(pct, Score=58, Max_Points=[100]) == 58  # a lookup of one value
    assert run(pct, Score=None, Max_Points=[100]) is None
    assert run(pct, Score=5, Max_Points=[]) is None
    letter = 'if(empty(prop("G")), "", ifs(prop("G") >= 90, "A", prop("G") >= 80, "B", "F"))'
    assert run(letter, G=93.7) == "A"
    assert run(letter, G=80) == "B"
    assert run(letter, G=None) is None  # "" is empty
    assert run('prop("G") > 3', G=None) is False
    assert run('sum(prop("L")) / length(prop("L"))', L=[1, 2, 3]) == 2
    assert run('start(prop("D"))', D={"start": "2026-01-01", "end": "2026-02-01"}) == "2026-01-01"
    assert run('end(prop("D"))', D={"start": "2026-01-01", "end": None}) == "2026-01-01"
    assert run('contains(prop("Tags"), "b")', Tags=["a", "B"]) is True


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "Write a formula"),
        ("1 +", "ends too early"),
        ("1 2", "Unexpected"),
        ("score * 2", 'prop("Name")'),
        ("nope(1)", "Unknown function"),
        ("round()", "takes 1 to 2"),
        ("prop(1)", "prop() takes a property name"),
        ("1 # 2", "Unexpected character"),
        ("(" * 100 + "1" + ")" * 100, "nested too deeply"),
    ],
)
def test_errors_say_what_is_wrong(text, message):
    with pytest.raises(FormulaError, match=message.replace("(", r"\(").replace(")", r"\)")):
        compile_formula(text)


def test_references_and_renames():
    text = 'prop("A") + prop("B") * prop( "A" ) + "prop(\\"A\\")"'
    assert references(compile_formula(text)) == {"A", "B"}
    renamed = rename_property(text, "A", 'Say "hi"')
    assert references(compile_formula(renamed)) == {'Say "hi"', "B"}
    assert renamed.endswith('"prop(\\"A\\")"')  # text that only looks like a reference


# --- a formula stays cheap whatever it says ---------------------------------------------
# These run for every row on every read, so one formula must not be able to hold a worker
# or its memory. A result that would cost too much is empty, like a division by zero.


def nested_replace(depth: int) -> str:
    # Each level puts 20 characters between every character of the level below.
    text = '"x"'
    for _ in range(depth):
        text = f'replace({text}, "", "{"y" * 20}")'
    return text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # More decimals than a number has: nothing to round. This used to build 10**digits.
        ("round(1.5, 3000000)", 1.5),
        ("round(-2.25, 1e15)", -2.25),
        ("round(1234.5, -400)", 0),
        ("round(1234.5, -2)", 1200),
        ("round(2.345, 20)", 2.345),
        ("pow(10, 1000000)", None),
        ("2 ^ 1e10", None),
        ('dateAdd("2026-01-01", 1e300, "years")', None),
        ('dateAdd("2026-01-01", 1e300, "days")', None),
    ],
)
def test_numbers_have_no_slow_path(text, expected):
    assert run(text) == expected


def test_text_a_formula_builds_is_capped():
    assert len(run(nested_replace(2))) == 881 and run(nested_replace(2)).count("x") == 1
    assert len(run(nested_replace(3))) == 18_521 < MAX_TEXT
    # 21**5 characters and growing twentyfold per level: empty instead of gigabytes.
    for depth in (5, 12):
        assert run(nested_replace(depth)) is None
    assert run(f"length({nested_replace(5)})") is None

    long = "a" * 10_000  # as long as a text property gets
    assert run('prop("T") + prop("T")', T=long) == long * 2
    assert run("+".join(['prop("T")'] * 11), T=long) is None
    assert run("concat(" + ", ".join(['prop("T")'] * 11) + ")", T=long) is None
    assert run('join(prop("L"), prop("T"))', L=["a"] * 12, T=long) is None
    assert run('join(prop("L"), " / ")', L=["a", "b", 3]) == "a / b / 3"
    assert run('replace(prop("T"), "a", "bbbbbbbbbbb")', T=long) is None
    assert run('replace(prop("T"), "a", "bb")', T=long) == "b" * 20_000


def test_one_evaluation_handles_a_bounded_amount_of_data():
    long = "a" * 10_000
    grow = 'length(replace(prop("T"), "a", "bbb"))'  # reads 10 000 characters, makes 30 000
    assert run(" + ".join([grow] * 4), T=long) == 120_000
    assert run(" + ".join([grow] * 30), T=long) is None
    # A branch that is not taken costs nothing.
    assert run(f"if(true, 1, {' + '.join([grow] * 30)})", T=long) == 1
    # Ordinary work over a big list is fine.
    assert run('sum(prop("L")) + length(prop("L"))', L=list(range(4000))) == 8_002_000


@pytest.mark.parametrize(
    "text",
    ["-" * 1500 + "1", "!" * 1500 + "true", "2^" * 900 + "2", "not " * 450 + "true"],
)
def test_long_chains_of_operators_are_refused_not_crashed(text):
    with pytest.raises(FormulaError, match="nested too deeply"):
        compile_formula(text)


def test_a_long_sum_can_be_read_and_never_raises():
    text = " + ".join(['prop("A")'] * 150)
    assert references(compile_formula(text)) == {"A"}
    assert run(text, A=1) == 150
    flat = "+".join(["1"] * 999)  # deeper than Python will recurse: empty, not an error
    assert references(compile_formula(flat)) == set()
    assert run(flat) in (999, None)


# --- the formulas of one read share one budget -------------------------------------------
# One evaluation being cheap is not enough: a read runs every formula property for every
# row, so twenty properties over a hundred rows is two thousand evaluations.


def test_the_evaluations_of_one_read_share_a_budget():
    tree = compile_formula('prop("N") * 2')  # three steps: the product, prop("N") and 2
    work = Work(7 * STEP)
    got = [evaluate(tree, {"N": 3}.get, work) for _ in range(4)]
    assert got == [6, 6, None, None]
    assert work.left <= 0
    # Text and lists count by their size, on top of the steps.
    work = Work(1000)
    exclaim = compile_formula('prop("T") + "!"')
    assert evaluate(exclaim, {"T": "a" * 100}.get, work) == "a" * 100 + "!"
    assert work.left == 1000 - 3 * STEP - 100 - 1 - 101  # T, "!" and the two joined
    # Without a shared budget each evaluation only has its own.
    assert [evaluate(tree, {"N": 3}.get) for _ in range(4)] == [6] * 4


def test_the_steps_of_a_formula_count_as_work():
    # A long sum is well within one evaluation's budget...
    long = compile_formula("+".join(["1"] * 450))  # 450 numbers and 449 additions
    assert 899 * STEP < MAX_WORK / 4
    work = Work(10 * MAX_WORK)
    assert evaluate(long, {}.get, work) == 450
    assert work.left == 10 * MAX_WORK - 899 * STEP
    # ...and a read that runs it over and over stops when what they share is spent.
    work = Work(3 * 899 * STEP)
    assert [evaluate(long, {}.get, work) for _ in range(5)] == [
        450,
        450,
        450,
        None,
        None,
    ]


def test_one_evaluation_cannot_scan_a_long_text_over_and_over():
    # 86 960 dashes, what two nested replace() calls build: reading it 22 times used to
    # fit in one evaluation, and tonumber() looked for a number at every dash each time.
    dashes = "-" * 86_960
    scan = compile_formula("+".join(['tonumber(prop("D"))'] * 22))
    work = Work(100 * MAX_WORK)
    assert evaluate(scan, {"D": dashes}.get, work) is None
    assert 100 * MAX_WORK - work.left <= MAX_WORK + len(dashes)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("about 42 points", 42),
        ("-12,5 kr", -12.5),
        ("a-b --7.25c", -7.25),
        ("- 3", 3),
        ("1-2", 1),
        ("no number", None),
        ("-", None),
        ("x" * 5000 + "-8", -8),
    ],
)
def test_tonumber_finds_the_first_number(text, expected):
    assert run('toNumber(prop("T"))', T=text) == expected


def test_changing_case_cannot_grow_text_past_the_cap():
    assert run('upper("straße")') == "STRASSE"
    # "ß" is "SS" in capitals: twice the length.
    assert run('upper(prop("T"))', T="ß" * (MAX_TEXT // 2)) == "S" * MAX_TEXT
    assert run('upper(prop("T"))', T="ß" * (MAX_TEXT // 2 + 1)) is None
    assert run('lower(prop("T"))', T="İ" * (MAX_TEXT // 2 + 1)) is None


def test_writing_out_a_long_list_cannot_make_text_past_the_cap():
    names = ["n" * 48] * 2000  # 50 characters each with the ", " between them
    assert len(run('format(prop("L"))', L=names)) == MAX_TEXT - 2
    assert run('format(prop("L"))', L=[*names, "x"]) is None
    assert run('toText(prop("L"))', L=[*names, "x"]) is None
    assert run('format(prop("L"))', L=["a", 2, True]) == "a, 2, true"


def test_rounding_to_the_last_digit_a_number_can_have():
    assert run("round(2, 308)") == 2
    assert run("round(1.5, 308)") == 1.5
    assert run("round(1e300, 308)") == 1e300
    assert run("round(2, 309)") == 2
