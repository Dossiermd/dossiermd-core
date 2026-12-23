"""Patient display boundaries, including aliases and executable interpolations."""

from pathlib import Path

import pytest

from scripts import check_patient_formatting as gate
from scripts.check_patient_formatting import check_source


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("web/src/pages/Bad.tsx", "new Intl.DateTimeFormat();"),
        ("web/src/pages/Bad.tsx", "date.toLocaleDateString();"),
        ("web/src/pages/Bad.tsx", "date?.toLocaleTimeString();"),
        ("web/src/pages/Bad.tsx", "const date = new Date(); date.toLocaleString();"),
        ("web/src/pages/Bad.tsx", "return <p>{row.birth_date}</p>;"),
        ("web/src/pages/Bad.tsx", 'return <Input type="datetime-local" value={at} />;'),
        ("android/app/src/main/java/com/dossiermd/ui/Bad.kt", "Text(dateOf(row.created_at))"),
        ("ios/DossierMD/Screens/Bad.swift", 'Text("When: \\(event.scheduled_for)")'),
        ("ios/DossierMD/Screens/Bad.swift", "let f = DateFormatter(); Text(f.string(from: date))"),
    ],
)
def test_rejects_patient_display_bypasses(path, source):
    assert check_source(Path(path), source)


@pytest.mark.parametrize(
    "source",
    [
        "const value = 123; value.toLocaleString();",
        "return <p>{formatDate(row.birth_date)}</p>;",
        'return <Input type="date" label="Recorded on" value={day} />;',
        "return <time dateTime={row.created_at}>{formatDateTime(row.created_at)}</time>;",
        "body.measured_at = date.toISOString();",
        'const day = row.created_at.slice(0, 10); return day < "2026-06-22";',
        '// date.toLocaleDateString();\nconst prose = "toLocaleTimeString and 08:05";',
    ],
)
def test_accepts_canonical_display_and_non_display_data(source):
    assert check_source(Path("web/src/pages/Good.tsx"), source) == []


@pytest.mark.parametrize(
    "source",
    [
        "const F = Intl.DateTimeFormat; const x = new F();",
        'const F = Intl["DateTimeFormat"]; new F();',
        "const { DateTimeFormat: F } = Intl; new F();",
        "const f = Date.prototype.toLocaleDateString; f.call(d);",
        'const f = Date.prototype["toLocaleTimeString"]; f.call(d);',
        'const method = "toLocaleTimeString"; d?.[method]();',
        "const { toLocaleDateString: f } = Date.prototype; f.call(d);",
        "const api = Intl; const F = api.DateTimeFormat; new F();",
        "const F = Intl.DateTimeFormat.bind(Intl); new F();",
        'const f = Date.prototype["toLocaleString"]; f.call(new Date());',
        'const date = new Date(); const alias = date; alias["toLocaleString"]();',
        "let value; value = new Date(); return <p>{value.toLocaleString()}</p>;",
        "const label = new Date().toLocaleString();",
        "const label = row.created_at.slice(0, 10); return <p>{label}</p>;",
        'let label = "OK"; label = row.created_at; return <p>{label}</p>;',
        "return <p aria-label={`${row.expires_at}`}>{row.birth_date}</p>;",
        "return <p aria-description={event.scheduled_time}/>;",
        "function rowLabel(value: Date) { return <p>{value.toLocaleString()}</p>; }",
        "return <p>{`${row.created_at.slice(0, 10)}`}</p>;",
        "return <p>{`${date?.toLocaleDateString()}`}</p>;",
        'const stamp = row["created_at"]; const label = stamp; return <p>{label}</p>;',
        "return <p title={\n row.created_at\n .substring(0, 10)\n}>Saved</p>;",
        'return <p>{row.scheduled_time ?? ""}</p>;',
        "return <p title={`Logged ${d.taken_at ? formatDateTime(d.taken_at) : `on ${d.taken_on}`}`} />;",
        'return <p>{"08:05"}</p>;',
        'return <input type="date" aria-label="Recorded on" />;',
        'return <input type="time" aria-label="Recorded at" />;',
    ],
)
def test_rejects_web_aliases_interpolations_and_multiline_sinks(source):
    assert check_source(Path("web/src/pages/Bad.tsx"), source)


@pytest.mark.parametrize(
    ("suffix", "source"),
    [
        ("kt", 'import java.time.format.DateTimeFormatter as DF\nval f = DF.ofPattern("HH:mm")'),
        ("kt", 'val F = java.time.format.DateTimeFormatter; val f = F.ofPattern("HH:mm")'),
        ("kt", 'import java.text.SimpleDateFormat as Clock\nval f = Clock("HH:mm")'),
        ("kt", 'Text("When: ${event.scheduled_time}")'),
        ("kt", 'Text("When: $scheduled_time")'),
        ("kt", 'var time by remember { mutableStateOf("20:00") }; MutedText("Time: $time")'),
        ("kt", 'var time by remember(memberId) { mutableStateOf("20:00") }; Text("Time: ${time}")'),
        (
            "kt",
            'var startedOn by remember { mutableStateOf(existing?.started_on ?: today()) }; MutedText("Started on: $startedOn")',
        ),
        (
            "kt",
            'Text(if (date.isBlank()) "Add document date (optional)" else "Document date: $date")',
        ),
        ("kt", 'Text(if (date.isBlank()) "No date" else "Document date: ${date}")'),
        (
            "kt",
            'val label = row.created_at.substring(0, 10)\nDetailRow(title = "Created", subtitle = label)',
        ),
        ("kt", "semantics { contentDescription = row.created_at }"),
        ("kt", "Text(\n dateOf(row.created_at)\n)"),
        ("kt", "TimePicker(state = state)"),
        ("kt", "val label = date.month.getDisplayName(TextStyle.FULL, Locale.getDefault())"),
        ("swift", "let names = Calendar.current.monthSymbols"),
        ("swift", "let label = Date().formatted()"),
        ("swift", "let Factory = DateFormatter.self; let f = Factory()"),
        ("swift", "typealias Factory = DateFormatter\nlet f = Factory()"),
        ("swift", "Text(date.formatted(date: .numeric, time: .shortened))"),
        ("swift", 'Text(row.created_at.map { $0 } ?? "")'),
        ("kt", 'Text(row.created_at?.let { it } ?: "")'),
        ("swift", "MutedText(String(row.created_at.prefix(10)))"),
        ("swift", '.accessibilityLabel("When: \\(row.created_at)")'),
        ("swift", "let label = event.scheduled_time\nText(label)"),
        ("swift", 'DatePicker("Started", selection: $date)'),
    ],
)
def test_rejects_native_aliases_raw_labels_and_native_inputs(suffix, source):
    root = (
        "android/app/src/main/java/com/dossiermd/ui" if suffix == "kt" else "ios/DossierMD/Screens"
    )
    assert check_source(Path(f"{root}/Bad.{suffix}"), source)


@pytest.mark.parametrize(
    ("path", "source"),
    [
        (
            "web/src/pages/Good.tsx",
            'return <p>{row.created_at ? formatDate(row.created_at) : "—"}</p>;',
        ),
        ("web/src/pages/Good.tsx", "return <p>{row.created_at && formatDate(row.created_at)}</p>;"),
        (
            "web/src/pages/Good.tsx",
            'return <p>{formatDate(row.created_at, { dateStyle: "ymd" })}</p>;',
        ),
        ("web/src/pages/Good.tsx", "return <p>{formatClock(fmtClock(schedule.bedtime))}</p>;"),
        (
            "web/src/pages/Good.tsx",
            '{ const label = row.created_at; } const label = "OK"; return <p>{label}</p>;',
        ),
        (
            "web/src/pages/Good.tsx",
            "const { value } = row; return <p>{value.toLocaleString()}</p>;",
        ),
        (
            "web/src/pages/Good.tsx",
            '/* Intl.DateTimeFormat */ return <p>{"Discuss toLocaleDateString here"}</p>;',
        ),
        (
            "web/src/pages/Good.tsx",
            'const row = { created_at: "2026-06-22", title: "Saved" }; return <p>{row.title}</p>;',
        ),
        (
            "web/src/pages/Good.tsx",
            "const x = useState<Record<string, number>>({}); function f() { const day = row.created_at; return 1; }",
        ),
        (
            "web/src/pages/Good.tsx",
            'return <p>{open && (<Input type="date" value={row.birth_date} />)}</p>;',
        ),
        (
            "web/src/pages/Good.tsx",
            "function A() { return <p>You'll see <strong>your dates</strong> here.</p>; } function B() { const day = row.created_at; return 1; }",
        ),
        (
            "web/src/pages/Good.tsx",
            'const [clock, suffix] = formatClock(time).split(" "); return <p>{clock} {suffix}</p>;',
        ),
        (
            "web/src/pages/Good.tsx",
            "const label = row.created_at; function f(label) { return <p>{label}</p>; }",
        ),
        (
            "web/src/pages/Good.tsx",
            "const label = row.created_at; const f = (label) => <p>{label}</p>;",
        ),
        (
            "web/src/pages/Good.tsx",
            "const label = row.created_at; return list.map(label => <p>{label}</p>);",
        ),
        ("web/src/pages/Good.tsx", "return <p>{count_per_day}</p>;"),
        (
            "web/src/pages/Good.tsx",
            "const year = entry.occurred_on.slice(0, 4); return <p>{year}</p>;",
        ),
        ("web/src/pages/Good.tsx", "const count = countByDay[day]; return <p>{count}</p>;"),
        (
            "web/src/pages/Good.tsx",
            "const day = row.created_at.slice(0, 10); return <p>{formatDate(day)}</p>;",
        ),
        ("android/app/src/main/java/com/dossiermd/ui/Good.kt", "Text(fmtDate(row.created_at))"),
        (
            "android/app/src/main/java/com/dossiermd/ui/Good.kt",
            'var time by remember { mutableStateOf("20:00") }; MutedText("Time: ${fmtTime(time)}")',
        ),
        (
            "android/app/src/main/java/com/dossiermd/ui/Good.kt",
            'Text(if (date.isBlank()) "No date" else "Document date: ${fmtDate(date)}")',
        ),
        (
            "android/app/src/main/java/com/dossiermd/ui/Good.kt",
            'var time by remember { mutableStateOf("Take with food") }; Text(time)',
        ),
        (
            "android/app/src/main/java/com/dossiermd/ui/Good.kt",
            'Text(if (date.isBlank()) "No date" else "Choose a date")',
        ),
        (
            "android/app/src/main/java/com/dossiermd/ui/Good.kt",
            "val day = dateOf(row.created_at)\nval n = day.compareTo(other)\nText(n.toString())",
        ),
        (
            "android/app/src/main/java/com/dossiermd/ui/Good.kt",
            'DateField(label = "Recorded on", value = day)',
        ),
        (
            "android/app/src/main/java/com/dossiermd/ui/Good.kt",
            "Text(date.dayOfMonth.toString(), color = if (date < today) red else gray)",
        ),
        (
            "android/app/src/main/java/com/dossiermd/ui/Good.kt",
            'MutedText(buildString { row.lastSync?.let { append("Synced ${fmtDate(it)}") } })',
        ),
        (
            "android/app/src/main/java/com/dossiermd/ui/Good.kt",
            "fun Face(value: String) { Field(value = fmtDate(value)); Text(fmtDate(value)) }",
        ),
        ("ios/DossierMD/Screens/Good.swift", 'Text("When: \\(fmtDate(event.scheduled_for))")'),
        (
            "ios/DossierMD/Screens/Good.swift",
            'let day = dateOf(row.created_at)\nif day < today { Text("Earlier") }',
        ),
        ("ios/DossierMD/Screens/Good.swift", 'DateField("Recorded on", value: $day)'),
        (
            "ios/DossierMD/Screens/Good.swift",
            'Text({ var line = "Started"; if let day = row.start_date { line += fmtDate(day) }; return line }())',
        ),
    ],
)
def test_accepts_formatted_branches_scope_boundaries_and_iso_arithmetic(path, source):
    assert check_source(Path(path), source) == []


def test_line_numbers_survive_comments_and_interpolations():
    source = (
        "/* ignore\n Intl.DateTimeFormat() */\nreturn <p>{`Created ${\nrow.created_at\n}`}</p>;"
    )
    issues = check_source(Path("web/src/pages/Bad.tsx"), source)
    assert issues and issues[0].line == 3


def test_schedule_owned_iso_exception_never_suppresses_display_sinks():
    path = Path("web/src/lib/doseSchedule.ts")
    pure = 'function todayIn(tz) { return new Intl.DateTimeFormat("en-CA", {timeZone: tz}).format(now); }'
    assert check_source(path, pure) == []
    rendered = pure.replace(
        "return new", "const label = row.created_at; return <p>{label}</p>; new"
    )
    assert any(
        issue.rule == "raw-date-display"
        for issue in check_source(
            path.with_suffix(".ts"), rendered.replace("<p>{label}</p>", "Text(label)")
        )
    )
    outside = pure + "\nfunction display() { return new Intl.DateTimeFormat().format(now); }"
    assert any(issue.rule == "platform-date-api" for issue in check_source(path, outside))


def test_exception_records_are_precise_and_stale_operations_fail(tmp_path, monkeypatch):
    import scripts.check_patient_formatting as gate

    records = getattr(gate, "EXCEPTIONS", ())
    assert records, "non-display APIs require reviewed declaration-specific exceptions"
    assert all(
        record.path and record.declaration and record.reason and record.rule == "platform-date-api"
        for record in records
    )
    assert len({(r.path, r.declaration, r.rule) for r in records}) == len(records)
    path = tmp_path / "pure.ts"
    record = gate.ExceptionRecord(
        str(path), "dayKey", "platform-date-api", "ISO request key, never presentation"
    )
    monkeypatch.setattr(gate, "EXCEPTIONS", (record,))
    path.write_text('function dayKey() { return new Intl.DateTimeFormat("en-CA").format(now); }')
    assert gate.check_paths([path]) == []
    path.write_text("function dayKey() { return isoDay(now); }")
    assert any(issue.rule == "stale-exception" for issue in gate.check_paths([path]))


@pytest.mark.parametrize(
    "source",
    [
        "return <p>{row.performed_on}</p>;",
        'const sub = [row.created_at.slice(0,10), row.kind].join(" · "); return {sub};',
        "return <p>{formatDate(row.created_at.slice(0, 10))}</p>;",
        "return <p>{formatDate(formatDate(row.created_at))}</p>;",
        "return <p>You'll see your records: {row.created_at}</p>;",
    ],
)
def test_rejects_additional_record_days_and_lost_instant_or_double_formatting(source):
    assert check_source(Path("web/src/pages/Bad.tsx"), source)


@pytest.mark.parametrize(
    "source",
    [
        "Text(fmtDate(dateOf(row.created_at)))",
        "Text(fmtDate(fmtInstant(millis)))",
        "Text(fmtDate(fmtDay(millis)))",
        "Text(fmtDate(row.created_at).let(::fmtDate))",
    ],
)
def test_rejects_native_extraction_or_double_formatting(source):
    assert check_source(Path("android/app/src/main/java/com/dossiermd/ui/Bad.kt"), source)


@pytest.mark.parametrize(
    "source",
    [
        "MutedText(buildString { append(row.created_at) })",
        "Text({ var line = row.created_at; return line }())",
        'RowItem(title = "Created", subtitle = buildString { append(row.performed_on) })',
        "Text(row.created_at.let { it })",
    ],
)
def test_rejects_raw_display_builder_results(source):
    assert check_source(Path("android/app/src/main/java/com/dossiermd/ui/Bad.kt"), source)


@pytest.mark.parametrize("record", gate.EXCEPTIONS, ids=lambda r: f"{r.path}:{r.declaration}")
def test_each_exception_is_limited_to_its_path_declaration_and_api_rule(record):
    if record.path.endswith(".swift"):
        declaration = record.declaration.rsplit(".", 1)[-1]
        pure = f"func {declaration}() {{ let f = DateFormatter(); return f }}"
        raw = f"func {declaration}() {{ let f = DateFormatter(); Text(row.created_at) }}"
        if "." in record.declaration:
            owner = record.declaration.rsplit(".", 1)[0]
            pure, raw = f"struct {owner} {{ {pure} }}", f"struct {owner} {{ {raw} }}"
    elif record.path.endswith(".kt"):
        pure = f'fun {record.declaration}() {{ val f = DateTimeFormatter.ofPattern("HH:mm") }}'
        raw = pure[:-1] + "Text(row.created_at) }"
    else:
        pure = f"function {record.declaration}() {{ new Intl.DateTimeFormat(); }}"
        raw = pure[:-1] + "Text(row.created_at); }"
    assert check_source(Path(record.path), pure) == []
    assert any(issue.rule == "raw-date-display" for issue in check_source(Path(record.path), raw))
    api_display = (
        pure.replace("return f", "Text(f.string(from: date)); return f")
        if record.path.endswith(".swift")
        else pure[:-1] + "Text(f.format(date)); }"
    )
    if record.path.endswith(".ts"):
        api_display = pure.replace(
            "new Intl.DateTimeFormat();",
            "const f = new Intl.DateTimeFormat(); Text(f.format(date));",
        )
    assert any(
        issue.rule == "raw-date-display" for issue in check_source(Path(record.path), api_display)
    )
    other = pure.replace(record.declaration.rsplit(".", 1)[-1], "unreviewedDeclaration")
    assert any(
        issue.rule == "platform-date-api" for issue in check_source(Path(record.path), other)
    )
    assert any(
        issue.rule == "platform-date-api"
        for issue in check_source(Path("web/src/pages/Unreviewed.tsx"), pure)
    )


def test_reviewed_exception_operations_are_still_present():
    issues = gate.check_paths(sorted({gate.ROOT / record.path for record in gate.EXCEPTIONS}))
    assert [issue for issue in issues if issue.rule == "stale-exception"] == []


def test_production_inventory_covers_all_shipped_roots_and_excludes_test_roles(tmp_path):
    shipped = [
        "web/src/pages/Page.tsx",
        "viewer/src/sections/Page.tsx",
        "shared/src/components/face.tsx",
        "web/src/preview/fixtures.ts",
        "android/app/src/main/java/Face.kt",
        "android/wear/src/release/kotlin/Face.kt",
        "android/other/src/flavour/java/Face.kt",
        "ios/DossierMD/UI/Face.swift",
        "ios/DossierMDWidgets/Face.swift",
        "ios/DossierMDWidgetsShared/Face.swift",
    ]
    excluded = [
        "web/src/lib/api.gen.ts",
        "web/src/pages/Page.test.tsx",
        "web/src/pages/Page.stories.tsx",
        "web/src/pages/Page.fixtures.ts",
        "web/src/__tests__/Face.tsx",
        "android/app/src/test/java/Face.kt",
        "android/wear/src/testRelease/java/Face.kt",
        "android/app/src/androidTest/java/Face.kt",
        "android/app/src/debug/java/Face.kt",
        "android/app/src/main/java/ApiModels.kt",
        "ios/DossierMDTests/Face.swift",
        "android/operator/src/main/java/Face.kt",
        "admin/src/Page.tsx",
        "brand/src/Page.tsx",
    ]
    for name in shipped + excluded:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    assert {p.relative_to(tmp_path).as_posix() for p in gate.production_paths(tmp_path)} == set(
        shipped
    )


def test_cli_reports_only_path_line_and_rule(tmp_path, monkeypatch, capsys):
    path = tmp_path / "Bad.tsx"
    path.write_text("// ignore this\nreturn <p>{row.created_at}</p>; // private fixture prose")
    monkeypatch.setattr(gate.sys, "argv", ["check_patient_formatting.py", str(path)])
    assert gate.main() == 1
    assert capsys.readouterr().out == f"{path}:2/raw-date-display\n"
    path.write_text("return <p>{formatDate(row.created_at)}</p>;")
    assert gate.main() == 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "source",
    [
        "return <p>2026-06-22</p>;",
        "return <p>08:05</p>;",
        "return <p>\n  2026-06-22\n</p>;",
    ],
)
def test_rejects_standalone_jsx_date_and_clock_text(source):
    issues = check_source(Path("web/src/pages/Bad.tsx"), source)
    assert issues
    assert issues[0].line == (2 if "\n" in source else 1)


@pytest.mark.parametrize(
    "source",
    [
        "return <p>Your appointment date appears here.</p>;",
        "return <p>Use YYYY-MM-DD and HH:mm when describing the wire format.</p>;",
        "return <p>The example 2026-06-22 explains ISO storage.</p>;",
        "return <p>{formatDate(row.created_at)}</p>;",
    ],
)
def test_accepts_jsx_prose_format_instructions_and_canonical_text(source):
    assert check_source(Path("web/src/pages/Good.tsx"), source) == []
