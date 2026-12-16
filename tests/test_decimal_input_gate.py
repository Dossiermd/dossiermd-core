"""Decimal entry drift guard; marker membership is not runtime coverage."""

from pathlib import Path

import pytest

from scripts import check_decimal_inputs as gate

WEB = "web/src/components/NewForm.tsx"
KOTLIN = "android/app/src/main/java/com/dossiermd/ui/NewForm.kt"
SWIFT = "ios/DossierMD/Screens/NewForm.swift"


@pytest.mark.parametrize(
    ("path", "source"),
    [
        (WEB, "const save = (raw: string) => Number(raw);"),
        (WEB, "const n = Number.parseFloat(raw);"),
        (WEB, "const p = Number; const n = p(raw);"),
        (WEB, "const p = Number['parseFloat']; const n = p(raw);"),
        (WEB, "const {parseFloat: p} = Number; p(raw);"),
        (WEB, 'const n = globalThis["Number"](raw);'),
        (WEB, "const n = parseFloat(\n raw\n);"),
        (WEB, '<Input type="number" step="any" value={raw} />'),
        (WEB, '<Input inputMode="decimal" value={raw} />'),
        (WEB, '<Input {...{inputMode: "decimal"}} value={raw} />'),
        (WEB, 'const mode = "decimal"; <Input inputMode={mode} />'),
        (WEB, 'const props = {type: "number"}; <Input {...props} />'),
        (WEB, 'const props = {"type": "number"}; <Input {...props} />'),
        (WEB, 'const props = {"inputMode": "decimal"}; <Input {...props} />'),
        (WEB, "const parser = {parse: Number}; parser.parse(raw);"),
        (WEB, "const n = [Number][0](raw);"),
        (WEB, "const p = globalThis.Number; const n = p(raw);"),
        (WEB, "const p = window.Number; const n = p(raw);"),
        (
            WEB,
            'function Wrapper(p) { return <Other {...p}/> }; function Other(p) { return <Input type="number" {...p}/> }',
        ),
        (WEB, "const n = +event.target.value;"),
        (WEB, "const save = raw => +raw;"),
        (WEB, 'setValue(raw.replace(/[^0-9.]/g, ""));'),
        (KOTLIN, "fun save(raw: String) = raw.toDoubleOrNull()"),
        (KOTLIN, "fun save(raw: String) = raw.toDouble()"),
        (KOTLIN, "fun save(raw: String) = raw.toFloatOrNull()"),
        (
            KOTLIN,
            "import kotlin.text.toDoubleOrNull as number\nfun save(raw: String) = raw.number()",
        ),
        (KOTLIN, "val k = KeyboardType.Decimal"),
        (KOTLIN, "import androidx.compose.ui.text.input.KeyboardType as K\nval k = K.Decimal"),
        (KOTLIN, "val raw = value.filter { it.isDigit() || it == '.' }"),
        (KOTLIN, "val n = java.lang.Double.parseDouble(raw)"),
        (SWIFT, "func save(_ raw: String) -> Double? { Double(raw) }"),
        (SWIFT, "let values = drafts.compactMap(Double.init)"),
        (SWIFT, "let p = Double.init; let n = p(raw)"),
        (SWIFT, 'Field("Amount", text: $raw, keyboard: .decimalPad)'),
        (SWIFT, "let n = Float(raw)"),
        (SWIFT, 'raw = value.filter { $0.isNumber || $0 == "." }'),
    ],
)
def test_new_decimal_bypasses_are_refused(path, source):
    assert gate.check_source(Path(path), source)


@pytest.mark.parametrize("path", [WEB, KOTLIN, SWIFT])
def test_canonical_call_is_allowed(path):
    assert not gate.check_source(Path(path), "parseNumber(raw)")


def test_comments_literals_and_line_numbers():
    source = (
        '// Number(raw)\nconst text = "Double(raw)";\n/* parseFloat(raw) */\nconst n = Number(raw);'
    )
    assert gate.check_source(Path(WEB), source) == [gate.Violation(WEB, 4, "floating-conversion")]
    assert not gate.check_source(Path(WEB), "const regex = /Number(raw)/;")


@pytest.mark.parametrize(
    "path",
    [
        "web/src/components/X.test.tsx",
        "web/src/test/helpers.ts",
        "web/src/lib/api.gen.ts",
        "android/app/src/test/java/com/dossiermd/Test.kt",
        "android/generated/ApiModels.generated.kt",
        "ios/DossierMDTests/Test.swift",
    ],
)
def test_explicit_nonproduction_paths(path):
    assert not gate.check_source(Path(path), "Number(raw)")


@pytest.mark.parametrize("path", [WEB, "web/src/components/Latest.tsx", KOTLIN, SWIFT])
def test_no_test_substring_or_canonical_file_immunity(path):
    assert gate.check_source(Path(path), "Number(raw)")


@pytest.mark.parametrize(
    "path",
    [
        "web/src/lib/utils.ts",
        "android/app/src/main/java/com/dossiermd/ui/PersonScreen.kt",
        "ios/DossierMD/UI/MeasurementChart.swift",
    ],
)
def test_parser_files_are_not_exempt(path):
    assert gate.check_source(Path(path), "fun surprise(raw: String) = Double(raw)")


def exception(**changes):
    return {
        "path": WEB,
        "symbol": "save",
        "expression": "Number ( count )",
        "count": 1,
        "reason": "E10: typed count used in chart math",
        **changes,
    }


def test_exact_exceptions_count_and_same_symbol(monkeypatch):
    monkeypatch.setattr(gate, "load_exceptions", lambda: [exception()])
    assert not gate.check_source(Path(WEB), "function save() { return Number(count); }")
    hits = gate.check_source(Path(WEB), "function save() { Number(count); Number(raw); }")
    assert any(hit.rule == "floating-conversion" for hit in hits)
    assert gate.check_source(Path(WEB), "function save() { Number(count); Number(count); }")
    assert gate.check_source(Path(WEB), "function save() { return parseNumber(raw); }")


@pytest.mark.parametrize(
    "changes",
    [
        {"reason": ""},
        {"reason": "E12: whole directory"},
        {"path": "web/src/*"},
        {"symbol": "*"},
        {"expression": "Number ( * )"},
        {"count": 0},
    ],
)
def test_invalid_exception_records_fail_closed(monkeypatch, changes):
    monkeypatch.setattr(gate, "load_exceptions", lambda: [exception(**changes)])
    assert gate.check_source(Path(WEB), "function save() { return Number(count); }")


def test_repository_inventory_is_clean():
    assert gate.check_paths(gate.production_paths()) == []


FORM_FIELDS = {
    "D01": ("value", "value2"),
    "D02": ("low", "high", "target", "v2Low", "v2High"),
    "D03": ("value", "value2"),
    "D04": ("value",),
    "D05": ("value", "value2", "water", "doseAmount", "quantity", "kcal", "distance"),
    "D06": ("value", "refLow", "refHigh"),
    "D07": ("dose", "defaultDose", "nutrients"),
    "D08": ("amount",),
    "D09": ("dose",),
    "D10": ("quantity",),
    "D11": ("quantity", "nutrients"),
    "D12": ("nutrients",),
    "D13": ("quantity", "nutrients"),
    "D14": ("nutrientTargets", "water"),
    "D15": ("water",),
    "D16": ("cigarettes", "years", "alcohol"),
    "D17": ("target",),
    "D18": ("hours", "minutes", "latency"),
    "D19": ("hours",),
    "D20": ("volume",),
    "D21": ("bbt",),
    "D22": ("deductible", "oopMax", "premium"),
    "D23": ("billed", "allowed", "insurerPaid", "patientOwes"),
    "D24": ("amount", "reimbursed"),
    "D25": ("weight", "distance", "rpe"),
    "D26": ("sessionDuration", "setDuration", "voiceHours", "voiceMinutes"),
}
WEB_FORMS = (
    "components/AddMeasurementDialog",
    "components/EditMeasurementDialog",
    "components/EditRangeDialog",
    "components/GettingStartedWizard",
    "components/VoiceReviewCard",
    "pages/ParseDocumentPage",
    "components/AddLabPanelDialog",
    "components/AddSupplementDialog",
    "components/DosesCard",
    "components/IntakeWizard",
    "components/AddFoodDialog",
    "components/NutritionGoalDialog",
    "pages/NutritionPage",
    "components/SocialHistoryCard",
    "components/WeightGoalCard",
    "components/AddSleepDialog",
    "pages/EpisodesPage",
    "pages/NewbornPage",
    "pages/CyclePage",
    "pages/InsurancePage",
    "components/AddWorkoutDialog",
)
NATIVE_FORMS = ("Measurement", "Medication", "Nutrition", "Lifestyle", "Insurance", "Workout")


@pytest.mark.parametrize("platform", ["web", "android", "ios"])
def test_real_form_case_inventory_has_no_gaps(platform):
    import re
    from collections import Counter

    if platform == "web":
        files = [gate.ROOT / f"web/src/{name}.test.tsx" for name in WEB_FORMS]
    elif platform == "android":
        files = [
            gate.ROOT / f"android/app/src/test/java/com/dossiermd/ui/Decimal{name}FormsTest.kt"
            for name in NATIVE_FORMS
        ]
        files.append(
            gate.ROOT / "android/app/src/test/java/com/dossiermd/ui/LabPanelClearingTest.kt"
        )
    else:
        files = [
            gate.ROOT / f"ios/DossierMDTests/Decimal{name}FormsTests.swift" for name in NATIVE_FORMS
        ]
        files.append(gate.ROOT / "ios/DossierMDTests/LabPanelDecimalInputTests.swift")
    expected = {f"{key}.{field}" for key, fields in FORM_FIELDS.items() for field in fields}
    if platform != "ios":
        expected.add("D04.value2")
    actual = {
        marker
        for path in files
        for marker in re.findall(r"// DECIMAL_FORM_CASE (D\d+\.\w+)", path.read_text())
    }
    assert actual == expected, (platform, sorted(expected - actual), sorted(actual - expected))
    counts = Counter(
        marker
        for path in files
        for marker in re.findall(r"// DECIMAL_FORM_CASE (D\d+\.\w+)", path.read_text())
    )
    assert counts == Counter(
        {
            marker: 2 if platform == "web" and marker in {"D01.value", "D01.value2"} else 1
            for marker in expected
        }
    )  # Only the separate web measurement create/edit suites repeat these markers.


@pytest.mark.parametrize(
    "path,source",
    [
        (WEB, "const p = Number\nconst n = p(raw)"),
        (WEB, 'const n = Number["parseFloat"](raw)'),
        (WEB, "const p = Number; const q = p; q(raw)"),
        (KOTLIN, "import kotlin.text.toFloat as parse\nfun save(raw: String) = raw.parse()"),
        (WEB, 'setValue(raw.replace(",", ""))'),
        (WEB, 'const mode = "decimal"; const alias = mode; <Input inputMode={alias} />'),
    ],
)
def test_additional_alias_and_filter_bypasses(path, source):
    assert gate.check_source(Path(path), source)


@pytest.mark.parametrize(
    "path,source",
    [
        (WEB, 'setValue(raw.replace(/,/g, ""));'),
        (WEB, r'setValue(raw.replace(/\./g, ""));'),
        (WEB, 'setValue(raw.replaceAll(/[.,]/g, ""));'),
        (WEB, 'setValue(raw.replace(new RegExp("[.,]", "g"), ""));'),
        (WEB, 'setValue(raw.replace(/,/g, () => ""));'),
        (WEB, 'setValue(raw.replace(",", () => ""));'),
        (KOTLIN, 'val value = raw.replace(Regex("[.,]"), "")'),
        (KOTLIN, 'val value = raw.replace(Regex("[.,]"), transform = { "" })'),
        (KOTLIN, 'val value = raw.replace(newValue = "", oldValue = ",")'),
        (KOTLIN, r'val value = raw.replace(Regex("\\."), "")'),
        (KOTLIN, 'val value = raw.replace("[.,]".toRegex(), "")'),
        (
            SWIFT,
            'let value = raw.replacingOccurrences(of: "[.,]", with: "", options: .regularExpression)',
        ),
        (
            SWIFT,
            r'let value = raw.replacingOccurrences(of: #"\."#, with: "", options: .regularExpression)',
        ),
    ],
)
def test_regex_punctuation_removal_is_refused(path, source):
    assert gate.check_source(Path(path), source) == [gate.Violation(path, 1, "numeric-filter")]


@pytest.mark.parametrize(
    "source",
    [
        'val value = raw.replace(Regex("[.,]")) { "" }',
        'val value = raw.replace(regex = Regex("[.,]")) { "" }',
        'val value = raw.replace("[.,]".toRegex()) { "" }',
        'val value = raw.replace(Regex("[.,]")) transform@ { return@transform "" }',
        'val value = raw.replace(Regex("[.,]")) @Suppress("UNUSED_PARAMETER") { match -> "" }',
        'val value = raw.replace(Regex("[.,]")) @Suppress("UNUSED_PARAMETER") transform@ { "" }',
        'val value = raw.replace(Regex("[.,]")) @example.Marker { "" }',
        'val value = raw.replace(Regex("[.,]")) @First @Second("note") { "" }',
        'val value = raw.replace(Regex("[.,]")) @[First Second("note")] { "" }',
        'val value = raw.replace(Regex("[.,]")) /* replacement */\n'
        '{ match -> if (match.value == ",") { "" } else { match.value } }',
    ],
)
def test_kotlin_trailing_replacement_lambdas_cannot_remove_punctuation(source):
    assert gate.check_source(Path(KOTLIN), source) == [gate.Violation(KOTLIN, 1, "numeric-filter")]


@pytest.mark.parametrize(
    "prefix,normalized_prefix",
    [
        ("", ""),
        (
            '@Suppress("UNUSED_PARAMETER") transform@ ',
            '@ Suppress ( "UNUSED_PARAMETER" ) transform @ ',
        ),
    ],
)
def test_kotlin_trailing_replacement_exception_pins_the_whole_lambda(
    monkeypatch, prefix, normalized_prefix
):
    source = f'fun display() = label.replace(Regex("[.,]")) {prefix}{{ "" }}'
    expression = f'label . replace ( Regex ( "[.,]" ) ) {normalized_prefix}{{ "" }}'
    assert [e.expression for e in gate.entries(Path(KOTLIN), source)] == [expression]
    monkeypatch.setattr(
        gate,
        "load_exceptions",
        lambda: [exception(path=KOTLIN, symbol="display", expression=expression)],
    )
    assert not gate.check_source(Path(KOTLIN), source)
    assert any(
        hit.rule == "numeric-filter"
        for hit in gate.check_source(
            Path(KOTLIN),
            f'fun display() = label.replace(Regex("[.,]")) {prefix}{{ match -> '
            'if (match.value == ",") { "" } else { match.value } }',
        )
    )


@pytest.mark.parametrize(
    "path,old,new",
    [
        (
            "web/src/components/DecimalInput.tsx",
            "const raw = e.currentTarget.value;",
            'const raw = e.currentTarget.value.replace(/,/g, "");',
        ),
        (
            "android/app/src/main/java/com/dossiermd/ui/DecimalField.kt",
            "onChange(next.text, parseNumber(next.text))",
            'onChange(next.text.replace(Regex("[.,]"), ""), parseNumber(next.text))',
        ),
        (
            "android/app/src/main/java/com/dossiermd/ui/DecimalField.kt",
            "onChange(next.text, parseNumber(next.text))",
            'onChange(next.text.replace(Regex("[.,]")) { "" }, parseNumber(next.text))',
        ),
        (
            "android/app/src/main/java/com/dossiermd/ui/DecimalField.kt",
            "onChange(raw, parseNumber(raw))",
            'onChange(raw.replace(Regex("[.,]")) { "" }, parseNumber(raw))',
        ),
        (
            "android/app/src/main/java/com/dossiermd/ui/DecimalField.kt",
            "onChange(raw, parseNumber(raw))",
            'onChange(raw.replace(Regex("[.,]")) @Suppress("UNUSED_PARAMETER") { match -> "" }, parseNumber(raw))',
        ),
        (
            "ios/DossierMD/UI/DecimalField.swift",
            "text = raw; onChange(raw, parseNumber(raw))",
            'text = raw.replacingOccurrences(of: "[.,]", with: "", options: .regularExpression); onChange(raw, parseNumber(raw))',
        ),
    ],
)
def test_canonical_controls_cannot_gain_regex_punctuation_removal(path, old, new):
    source = (gate.ROOT / path).read_text()
    assert not gate.check_source(Path(path), source)
    assert old in source
    assert any(
        hit.rule == "numeric-filter"
        for hit in gate.check_source(Path(path), source.replace(old, new, 1))
    )


@pytest.mark.parametrize(
    "path,source",
    [
        (WEB, 'const text = raw.replace("", ",");'),
        (WEB, 'const text = raw.replace(/,/g, ".");'),
        (WEB, "const text = raw.replace(` ${year}`, `, ${year}`);"),
        (KOTLIN, 'val text = raw.replace(Regex("[,]"), ".")'),
        (KOTLIN, 'val text = raw.replace(Regex("[,]")) { "." }'),
        (KOTLIN, 'val text = raw.replace(Regex("[,]")) { "." }; val empty = ""'),
        (KOTLIN, 'val text = raw.replace(Regex("[,]")) @Suppress("") { "." }'),
        (
            SWIFT,
            'let text = raw.replacingOccurrences(of: "[,]", with: ".", options: .regularExpression)',
        ),
    ],
)
def test_punctuation_insertion_and_substitution_are_not_removal(path, source):
    assert not gate.check_source(Path(path), source)


@pytest.mark.parametrize("conversion", ["toDouble", "toDoubleOrNull", "toFloat", "toFloatOrNull"])
@pytest.mark.parametrize(
    "source",
    [
        "fun save(raw: String) = raw.let(String::{conversion})",
        "val parse = String::{conversion}\nfun save(raw: String) = parse(raw)",
        "val parse = raw::{conversion}\nval alias = parse\nval value = alias()",
        "val value = drafts.map(String :: {conversion})",
    ],
)
def test_kotlin_floating_callable_references_are_refused(conversion, source):
    assert gate.check_source(Path(KOTLIN), source.format(conversion=conversion)) == [
        gate.Violation(KOTLIN, 1, "floating-conversion")
    ]


def test_kotlin_callable_exception_pins_callback_input_and_bound_receiver(monkeypatch):
    numeric = "fun save() = counts.map(Int::toDouble)"
    assert [e.expression for e in gate.entries(Path(KOTLIN), numeric)] == [
        "counts . map ( Int : : toDouble )"
    ]
    monkeypatch.setattr(
        gate,
        "load_exceptions",
        lambda: [exception(path=KOTLIN, expression="counts . map ( Int : : toDouble )")],
    )
    assert not gate.check_source(Path(KOTLIN), numeric)
    assert gate.check_source(Path(KOTLIN), "fun save() = drafts.map(String::toDouble)")
    assert gate.check_source(Path(KOTLIN), "fun save() = drafts.map(Int::toDouble)")
    assert [e.expression for e in gate.entries(Path(KOTLIN), "val parse = raw::toDouble")] == [
        "raw : : toDouble"
    ]


@pytest.mark.parametrize(
    "path,source",
    [
        (KOTLIN, "fun plot(v: Pair<Double, Double>) { println(v) }"),
        (SWIFT, "func plot(_ v: (Double, Double)) { print(v) }"),
        (WEB, 'const url = "https://example.com/Number(raw)"; const text = "= /Number(raw)/";'),
        (WEB, 'const labels = ["Number", "parseFloat"];'),
        (WEB, 'function labels() { return ["Number"]; }'),
        (WEB, '["Number"]'),
    ],
)
def test_type_annotations_and_quoted_regex_are_not_calls(path, source):
    assert not gate.check_source(Path(path), source)


def test_exception_is_not_transferred_to_a_different_symbol(monkeypatch):
    monkeypatch.setattr(gate, "load_exceptions", lambda: [exception()])
    assert gate.check_source(Path(WEB), "function other() { return Number(count); }")


def test_in_memory_removed_adoption_is_detected():
    source = (gate.ROOT / "web/src/components/DecimalInput.tsx").read_text()
    assert gate.check_source(
        Path("web/src/components/DecimalInput.tsx"),
        source.replace("parseNumber(raw)", "Number(raw)"),
    )


def test_onboarding_year_helper_has_no_bare_decimal_branch():
    path = Path("android/app/src/main/java/com/dossiermd/ui/OnboardingScreens.kt")
    assert not [
        e
        for e in gate.entries(path, (gate.ROOT / path).read_text())
        if e.rule == "decimal-keyboard"
    ]


def test_receiver_is_part_of_the_exact_exception(monkeypatch):
    monkeypatch.setattr(
        gate,
        "load_exceptions",
        lambda: [exception(path=KOTLIN, expression="readings [ 0 ] ! ! . toDouble ( )")],
    )
    assert not gate.check_source(Path(KOTLIN), "fun save() = readings[0]!!.toDouble()")
    assert gate.check_source(Path(KOTLIN), "fun save() = raw[0]!!.toDouble()")


def test_browser_decimal_acceptance_is_isolated_and_has_three_engines():
    config = (gate.ROOT / "web/e2e/decimal.playwright.config.ts").read_text()
    source = (gate.ROOT / "web/e2e/tests/onboarding-locale.spec.ts").read_text()
    base = (gate.ROOT / "web/e2e/playwright.config.ts").read_text()
    assert '"**/onboarding-locale.spec.ts"' in base
    assert "testIgnore: []" in config
    assert 'from "./playwright.config"' in config
    for engine in ("chromium", "firefox", "webkit"):
        assert f'"{engine}"' in config
    for key in ("trace", "video", "screenshot"):
        assert f'{key}: "off"' in config
    assert "workers: 1" in config and 'locale: "de-DE"' in config
    assert 'timezoneId: "Europe/Berlin"' in config
    assert '"onboarding-locale.spec.ts"' in config
    assert '"en-US"' in source
    assert (
        "pressSequentially" in source
        and "compositionstart" in source
        and "compositionend" in source
    )
    assert "clipboard.writeText" in source and "ControlOrMeta+V" in source
    assert "removeEventListener" in source
    assert "postDataJSON" in source


@pytest.mark.parametrize(
    "suite,method,capture",
    [
        ("DecimalWorkoutFormsTest", "decimalSetDarkLarge", "decimal-workout-set-dark-large"),
        ("DecimalInsuranceFormsTest", "expenseDarkLarge", "decimal-insurance-expense-dark-large"),
        (
            "DecimalMedicationFormsTest",
            "intakeDoseHighContrast",
            "decimal-intake-dose-high-contrast",
        ),
    ],
)
def test_named_android_acceptance_capture_is_authored(suite, method, capture):
    source = (gate.ROOT / f"android/app/src/test/java/com/dossiermd/ui/{suite}.kt").read_text()
    assert f"@Test fun {method}()" in source
    assert f'compose.capture("{capture}")' in source


def test_cli_emits_locations_only(tmp_path, monkeypatch, capsys):
    path = tmp_path / WEB
    path.parent.mkdir(parents=True)
    path.write_text('const n = Number("synthetic-private-value");')
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    monkeypatch.setattr(gate, "load_exceptions", lambda: [])
    monkeypatch.setattr(gate.sys, "argv", ["check_decimal_inputs.py", str(path)])
    assert gate.main() == 1
    assert capsys.readouterr().out == WEB + ":1/floating-conversion\n"


def test_removed_exception_path_is_stale(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    monkeypatch.setattr(gate, "load_exceptions", lambda: [exception()])
    assert gate.check_paths([]) == [gate.Violation(WEB, 1, "exception-count")]


def test_multiline_regex_preserves_following_call_line():
    assert gate.check_source(
        Path(WEB), "const regex =\n /Number(raw)/;\nconst n = Number(raw);"
    ) == [gate.Violation(WEB, 3, "floating-conversion")]


@pytest.mark.parametrize(
    ("source", "expression"),
    [
        ("const bound = Number.POSITIVE_INFINITY;", "Number . POSITIVE_INFINITY"),
        ("const days = Number.parseInt(raw, 10);", "Number . parseInt ( raw , 10 )"),
        ('const days = iso.split("-").map(Number);', 'iso . split ( "-" ) . map ( Number )'),
    ],
)
def test_number_references_pin_the_complete_member_or_callback(source, expression):
    assert [e.expression for e in gate.entries(Path(WEB), source)] == [expression]


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (
            "web/src/components/StickySectionNav.tsx",
            "Number.POSITIVE_INFINITY",
            '(() => Number)()("1e3")',
        ),
        (
            "web/src/components/AddSupplementDialog.tsx",
            "Number.parseInt(regimen.courseDays, 10)",
            "(() => Number)()(regimen.courseDays)",
        ),
    ],
)
def test_reviewed_member_cannot_authorize_a_constructor_alias(path, old, new):
    source = (gate.ROOT / path).read_text()
    assert old in source
    assert gate.check_source(Path(path), source.replace(old, new))


def test_swift_numeric_callback_cannot_authorize_a_string_decoder():
    path = Path("ios/DossierMD/Screens/SleepScreen.swift")
    source = (gate.ROOT / path).read_text()
    assert "$0.quality.map(Double.init)" in source
    assert gate.check_source(
        path, source.replace("$0.quality.map(Double.init)", '["1e3"].compactMap(Double.init).first')
    )
