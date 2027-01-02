"""Walk the finished Android app: open every page, fill in and save every add form.

walk.py PART runs one part on a fresh account, `walk.py PART STEP...` only those steps of it.
start.sh brings up the server and the emulator first. tests/test_android_walk.py fails when a form
is added to the app and no step here saves it."""

import re
import sys
import time
import traceback
from collections.abc import Callable

import ui
from ui import (
    back,
    check,
    fields,
    fill,
    find,
    gone,
    has,
    key,
    launch,
    nodes,
    pick,
    pick_day,
    press,
    says,
    see,
    shell,
    shot,
    show,
    swipe,
    tap,
    write,
)

PASSWORD = "Violet-Tundra-Kettle-92"  # noqa: S105 - of an account that lives for one run
TABS = ("Today", "Track", "Records", "More")
NOT_LOADED = re.compile(
    r"(could|can)(n['’]t| not) (load|refresh|reach|check|open|read|build)"
    r"|something went wrong|unavailable",
    re.I,
)
# Said on a page that works: this server takes no email, and an emulator has no address to name.
WORKS = ("Email-in receiving is unavailable", "OS/browser unavailable", "IP unavailable")
STEPS: dict[str, dict[str, Callable[[], None]]] = {}


def step(part: str) -> Callable[[Callable[[], None]], Callable[[], None]]:
    def add(run: Callable[[], None]) -> Callable[[], None]:
        STEPS.setdefault(part, {})[run.__name__] = run
        return run

    return add


def signup() -> None:
    see("Change", 60)
    tap("Change", "Your own server")
    press(fields()[0])
    write("10.0.2.2:7443")
    tap("Connect", "Done", "Create account")
    fill("Your name", "Alex Walker")
    fill("What should we call", "Walkers")
    pick("Country picker", "Ireland", "Irel")
    tap("Continue")
    fill("Email", f"alex-{time.time():.0f}@example.org")
    fill("Password", PASSWORD)
    for box in ("I confirm that I am 18", "I agree to the Terms", "I explicitly consent"):
        check(box)
    tap("Create account")
    tap("Trust and continue")


def first_setup() -> None:
    tap("I've written it down", wait=60)
    check("I understand DossierMD does not")
    tap("I understand — continue", "Metric", "Continue")
    fill("Birth year", "1985")
    tap("Female", "Continue", "Open DossierMD")
    see("Records")


def tab_bar(seen: list[ui.Node]) -> dict[str, ui.Node]:
    return {n.text: n for n in seen if n.text in TABS and n.box[1] > 1900}


def open_tab(name: str) -> None:
    """The top of a tab, from wherever the walk is. Leaves an open form without saving."""
    for attempt in range(12):
        seen = nodes()
        if len(bar := tab_bar(seen)) == len(TABS):
            break
        if attempt % 2 and not any(n.ours for n in seen):
            launch()
        elif leave := ui.match("Discard", seen) or (
            attempt > 2 and ui.match("Close", seen, exact=True)
        ):
            press(leave)
        else:
            back()
    else:
        raise ui.Stuck("no way back to the tabs")
    press(bar[name])
    press(bar[name])
    for _ in range(3):
        swipe(up=False)


def page(tab: str, *rows: str) -> None:
    open_tab(tab)
    tap(*rows, exact=True)


def press_row(name: str) -> bool:
    """Look down the page once for the row [name], and open it."""
    seen: list[ui.Node] = []
    while (now := nodes()) != seen:
        if row := ui.match(name, now, exact=True):
            press(row)
            return True
        seen = now
        swipe(seen=seen)
    return False


def tracker(name: str) -> None:
    """A tracker's page: Track lists the ones in use, a page behind it the others. One that was
    just used for the first time moves while we look, so look more than once."""
    for _ in range(3):
        open_tab("Track")
        if press_row(name):
            return
        tap("Start tracking something new", exact=True)
        if press_row(name):
            return
    raise ui.Stuck(f"no tracker {name!r}")


def quick(name: str) -> None:
    """Open a form from the add button."""
    open_tab("Today")
    tap("Add something", name, exact=True)


def person_details(relation: str, name: str) -> None:
    """The fields of Add a person and Add a relative."""
    pick("Relation picker", relation)
    fill("Full name", name)
    press(next(n for n in nodes() if n.text == "Unknown"))  # the birth date; a later one is the sex
    tap("Female")
    check("I'm recording health information")


def confirm_password() -> None:
    """Answer the request for the password. It does not come twice within a few minutes."""
    for _ in range(10):
        if has("Current password"):
            fill("Current password", PASSWORD)
            return tap("Confirm", exact=True)
        time.sleep(1)


def rows() -> list[str]:
    """The names of everything a menu page opens, top to bottom."""
    found: list[str] = []
    last: list[ui.Node] = []
    while (seen := nodes()) != last:
        page = next((n.box for n in seen if n.scrollable), (0, 0, ui.WIDTH, ui.HEIGHT))
        said = [n for n in seen if n.text]
        for control in (n for n in seen if n.clickable and n.box[2] - n.box[0] > 800):
            if control.box[1] < page[1] or control.box[3] > page[3]:
                continue  # cut off by the edge of the page: seen whole after the next swipe
            inside = [n for n in said if control.box[1] <= n.middle[1] <= control.box[3]]
            if inside and inside[0].text not in (*found, "Sign out"):
                found.append(inside[0].text)
        last = seen
        swipe(seen=seen)
    return found


def not_loaded(seen: list[ui.Node]) -> str | None:
    """What the screen says about something it could not load."""
    return next(
        (
            n.text
            for n in seen
            if NOT_LOADED.search(n.text) and not any(known in n.text for known in WORKS)
        ),
        None,
    )


def read_page() -> None:
    """Show a page from top to bottom. A page that says it could not load fails the walk: that is
    how the app reports an answer it cannot read, which the shrinking can cause without a crash."""
    last: list[ui.Node] = []
    for _ in range(8):
        seen = nodes()
        if seen == last:
            break
        print("     ", [n.text[:50] for n in seen if n.text and n not in last])
        if not_loaded(seen):
            time.sleep(5)  # it may still be trying
            if broken := not_loaded(nodes()):
                raise ui.Stuck(f"the page says {broken!r}")
        last = seen
        swipe(seen=seen)


def every_page(tab: str, at_least: int, *menu: str) -> None:
    """Open everything a menu lists. [at_least] catches a menu that lost its rows."""
    page(tab, *menu)
    names = rows()
    print(f"    {tab}: {names}")
    if len(names) < at_least:
        raise ui.Stuck(f"{tab} lists {len(names)} pages, fewer than {at_least}")
    for name in names:
        page(tab, *menu)
        find(name, exact=True)
        before = nodes()
        tap(name, exact=True)
        print(f"  -- {name}")
        if nodes() == before:
            raise ui.Stuck(f"{name} opens nothing")
        read_page()


@step("start")
def open_again_and_again() -> None:
    """A crash while opening can need many tries: one shipped at 1 start in 10."""
    for _ in range(60):
        shell(f"am force-stop {ui.PACKAGE}")
        launch()
        see("Today")  # still signed in


@step("start")
def offline_reading() -> None:
    shell("svc wifi disable; svc data disable")
    try:
        for _ in range(30):
            if "Active default network: none" in shell("dumpsys connectivity"):
                break
            time.sleep(1)
        add_reading()
        see("Offline · 1 entry waiting to sync")
    finally:
        shell("svc wifi enable; svc data enable")
    gone("Offline", wait=90)
    gone("1 entry waiting to sync", wait=90)
    tracker("Blood pressure")
    find("121/79")
    for tag in ("Queued", "Needs review"):  # still on the phone, or refused by the server
        gone(tag)


@step("track")
def track_pages() -> None:
    every_page("Track", 8)


@step("track")
def new_tracker_pages() -> None:
    every_page("Track", 25, "Start tracking something new")


@step("menus")
def records_pages() -> None:
    every_page("Records", 12)


@step("menus")
def more_pages() -> None:
    every_page("More", 15)


@step("menus")
def settings_pages() -> None:
    every_page("More", 9, "Settings")


@step("menus")
def settings_subpages() -> None:
    for path in (
        ("Security & privacy", "Open security settings"),
        ("Security & privacy", "Signed-in devices"),
        ("Security & privacy", "Activity log"),
        ("Security & privacy", "Help & support"),
        ("Security & privacy", "Third-party licences"),
        ("Your data", "Import data"),
        ("Your data", "Integrations and connected services"),
        ("Your data", "Download and back up your data"),
        ("Advanced", "Open AI assistants"),
    ):
        page("More", "Settings", *path)
        print(f"  -- {path[-1]}")
        read_page()


@step("add")
def add_reading() -> None:
    quick("Reading")
    tap("Systolic value")
    write("121")
    tap("Diastolic value")
    write("79")
    tap("Save reading")
    gone("Save reading")


@step("add")
def set_reference_range() -> None:
    tracker("Blood pressure")
    tap("Choose a range")
    fill("Systolic high", "130")
    tap("Save", exact=True)
    gone("Systolic high")


@step("add")
def add_medication() -> None:
    quick("Medication")
    tap("Custom")
    fill("Name", "Metformin")
    tap("Dose not known", "Add medication")
    see("Metformin")
    gone("Dose not known")


@step("add")
def add_supplement() -> None:
    quick("Supplement")
    tap("Custom")
    fill("Name", "Vitamin D")
    tap("Dose not known", "Add supplement")
    see("Vitamin D")
    gone("Dose not known")


@step("add")
def log_dose() -> None:
    quick("Dose")
    see("0 of 1 today")
    tap("Metformin", "Log dose")
    see("1 of 1 today")


@step("add")
def log_earlier_dose() -> None:
    page("Track", "Regimen")
    tap("Medications", "Metformin", "Earlier…")
    tap("Log", exact=True)
    gone("Log earlier dose")
    find("✓ 2/1 today")


@step("add")
def edit_medication() -> None:
    page("Track", "Regimen")
    tap("Medications", "Metformin", "Edit", "Twice a day", "Save changes")
    gone("Edit medication")
    find("Every day · twice a day")


@step("add")
def add_dose_change() -> None:
    page("Track", "Regimen")
    tap("Medications", "All regimens", "Log a change")
    fill("Medication", "Metformin")
    fill("From", "500 mg")
    fill("To", "850 mg")
    tap("Save", exact=True)
    gone("Log a dose change")


@step("add")
def add_food() -> None:
    quick("Food")
    tap("Lunch", "Custom")
    fill("Food name", "Porridge")
    fill("Calories", "320")
    tap("Add to Lunch")
    gone("Log food")
    find("Porridge")


@step("add")
def scan_barcode() -> None:
    shell(f"pm grant {ui.PACKAGE} android.permission.CAMERA")
    quick("Food")
    tap("Scan")
    see("Point the camera at a product barcode")
    back()


@step("add")
def add_event() -> None:
    quick("Event")
    fill("Title", "Dentist")
    tap("Save")
    gone("Add event")
    see("Dentist")


@step("add")
def add_sleep() -> None:
    quick("Log sleep")
    tap("4", exact=True)
    tap("Save")
    gone("Bed & wake time")


@step("add")
def add_cycle_day() -> None:
    quick("Cycle day")
    tap("Light", "cramps", "Save")
    find("Update day")


@step("add")
def add_intimacy() -> None:
    quick("Intimacy")
    tap("Protected")
    tap("Done")
    gone("Log intimacy")


@step("add")
def add_person() -> None:
    quick("Person")
    person_details("Child", "Mia Walker")
    tap("Add Mia")
    gone("Add Mia")
    see("Mia")


@step("add")
def add_document() -> None:
    shot("letter")
    ui.adb("push", str(ui.OUT / "letter.png"), "/sdcard/Download/letter.png")
    shell("content call --uri content://media --method scan_volume --arg external_primary")
    quick("Document")
    tap("Choose a file", "Choose file")
    see("letter.png")
    for name in ("TAB", "TAB", "TAB", "DPAD_DOWN", "ENTER"):  # Android's file picker ignores taps
        key(name)
    fill("Name (optional)", "Clinic letter")
    tap("Upload", exact=True)
    gone("Belongs to")
    page("Records", "Documents")
    tap("Clinic letter")
    see("Linked records")
    tap("Open", exact=True)
    see("View full screen")  # under the picture, once it is drawn


@step("health")
def add_provider() -> None:
    page("Records", "Care team")
    tap("Add provider")
    fill("Name", "Dr Byrne")
    tap("Add provider")
    see("Dr Byrne")
    gone("Specialty")


@step("health")
def add_policy() -> None:
    page("Records", "Insurance")
    tap("Add policy")
    fill("Insurer", "Laya")
    tap("Add policy")
    gone("Insurer")
    see("Laya")


@step("health")
def add_claim() -> None:
    page("Records", "Insurance")
    tap("Manage claims", "Add claim")
    fill("Provider", "Mater")
    tap("Add claim")
    gone("Provider (who billed)")
    find("Mater")


@step("health")
def add_expense() -> None:
    page("Records", "Insurance")
    tap("Expenses & spending", "Add expense")
    fill("Amount", "45")
    fill("Paid to", "Pharmacy")
    tap("Add expense")
    gone("Paid to")
    find("Edit expense")


@step("health")
def add_labs() -> None:
    page("Records", "Lab results")
    tap("Add lab panel")
    fill("Analyte name", "Ferritin")
    fill("Value", "48")
    fill("Unit", "ug/L")
    tap("Save results")
    gone("Save results")
    see("Ferritin")


@step("health")
def add_variant() -> None:
    page("Records", "Genetics")
    tap("Add variant")
    fill("Gene", "BRCA1")
    tap("Add variant")
    gone("Gene", exact=True)
    see("BRCA1")


@step("health")
def add_condition() -> None:
    page("Records", "Medical history")
    tap("Add a condition")
    fill("Title", "Asthma")
    tap("Save", exact=True)
    gone("Save")
    see("Asthma")


@step("health")
def add_allergy() -> None:
    page("Records", "Medical history")
    tap("Add an allergy")
    fill("Title", "Penicillin")
    tap("Save", exact=True)
    gone("Save")
    see("Penicillin")


@step("health")
def add_vaccination() -> None:
    page("Records", "Immunisations")
    tap("Record a dose", "Record dose", exact=True)
    page("Records", "Immunisations")
    find("Given")


@step("health")
def schedule_screening() -> None:
    page("Records", "Screening")
    tap("Dental check-up", "Schedule")
    pick_day("Date picker")
    tap("Schedule", exact=True)
    see("Scheduled")


@step("health")
def add_hub() -> None:
    page("Records", "Condition hubs")
    tap("New hub")
    fill("Name", "My sugar")
    tap("Diabetes", "Create")
    gone("Start from a template")
    see("Add to shortcuts")


@step("health")
def log_hub_dose() -> None:
    page("Records", "Condition hubs")
    tap("My sugar", "Log dose")
    fill("Name", "Novorapid")
    fill("Amount", "4")
    tap("Save dose")
    gone("Save dose")
    find("Novorapid")


@step("health")
def hub_checks() -> None:
    page("Records", "Condition hubs")
    tap("New hub")
    fill("Name", "Standing")
    tap("POTS / dysautonomia", "Create")
    gone("Start from a template")
    tap("Log a test")
    fill("Resting (lying) heart rate", "64")
    fill("1 min", "98")
    tap("Save test")
    gone("Save test")
    tap("Check in", "3", "Save check-in")
    gone("Save check-in")


@step("health")
def add_relative() -> None:
    page("Records", "Family history")
    tap("Add a relative")
    person_details("Mother", "Rose Walker")
    tap("Save relative")
    see("Add record")  # the next sheet asks for the relative's first condition
    page("More", "People")
    find("Rose Walker")


@step("health")
def add_relationship() -> None:
    page("Records", "Profile & emergency info")
    tap("Profile", exact=True)
    find("Tap a relationship to remove it")
    tap("Parent", "Remove")
    find("No relationships recorded")
    tap("Add relationship", "Child", "Save")
    gone("This person is the")
    find("Tap a relationship to remove it")


@step("health")
def add_travel_medicine() -> None:
    page("Records", "Travel health")
    tap("Add", exact=True)
    find("Added")


@step("health")
def add_social_history() -> None:
    page("Records", "Profile & emergency info")
    tap("Profile", exact=True)
    tap("Edit social history", "Never")
    fill("Alcohol (units / week)", "4")
    tap("Save", exact=True)
    gone("Substance use")
    find("Never smoked")


@step("health")
def edit_person() -> None:
    page("Records", "Profile & emergency info")
    tap("Edit details", "O+", "Save")
    gone("Edit person")


@step("health")
def send_intake_questionnaire() -> None:
    page("Records", "Profile & emergency info")
    tap("Manage", "Send intake questionnaire")
    fill("Email to", "sam@example.org")
    tap("Create link")
    confirm_password()
    see("New link")


@step("plans")
def add_several_readings() -> None:
    tracker("Weight")
    tap("Enter several readings")
    fill("Weight", "70")
    tap("Time picker", "OK", "Save readings")
    see("1 of 1 reading saved")
    tap("Done")


@step("plans")
def set_weight_goal() -> None:
    page("Records", "Profile & emergency info")
    tap("Profile", exact=True)
    tap("Set a goal")
    fill("Target weight", "68")
    tap("Save", exact=True)
    gone("Target date")
    find("Edit goal")


@step("plans")
def add_workout() -> None:
    quick("Workout")
    fill("Workout name", "Morning lift")
    fill("Search exercises to add", "Bench press")
    tap("Barbell Bench Press")
    fill("reps", "8")
    tap("Save as routine")
    tap("Log", exact=True)
    tap("Done")
    gone("Ready to log")
    see("Overview")


@step("plans")
def add_plan() -> None:
    page("Track", "Exercise")
    tap("Workouts, goals & details", "Manage routines, plans & goal", "New plan")
    fill("Plan name", "Strength")
    tap("Create")
    gone("New training plan")
    tap("Weekly goal")
    fill("Workouts per week", "4")
    tap("Save", exact=True)
    gone("Weekly training goal")


@step("plans")
def add_journal() -> None:
    page("Track", "Journal")
    tap("Good", "More tags", "+ outdoors", "Done", "Save today")
    says(" · Saved")


@step("plans")
def add_treatment() -> None:
    page("Track", "Regimen")
    tap("Treatment cycles", "Add treatment")
    fill("Regimen", "FOLFOX")
    fill("Cycle length", "14")
    tap("Add treatment")
    gone("Add a treatment")
    see("FOLFOX")


@step("plans")
def add_pregnancy() -> None:
    tracker("Pregnancy")
    pick_day("Estimated due date picker")
    tap("Start tracking", "Start & count first kick", "Record a kick", "Finish & save")
    gone("Finish & save")
    tap("Start a contraction", "Stop")
    see("Start a contraction")


@step("plans")
def add_newborn() -> None:
    tracker("Newborn")
    tap("Feed", "Bottle")
    fill("Volume (ml)", "90")
    tap("Log", exact=True)
    see("Saved")


@step("plans")
def add_episode() -> None:
    tracker("Episodes")
    tap("Log episode")
    pick("What kind picker", "Migraine")
    tap("Ongoing", "Save")
    see("End now")


@step("plans")
def rate_mood() -> None:
    tracker("Assessments")
    tap("Rate Mood")
    tap("4", exact=True)
    says(" · 4/10")


@step("plans")
def add_assessment() -> None:
    tracker("Assessments")
    tap("Take questionnaire", "MRC Dyspnoea Scale", "I am short of breath when hurrying")
    tap("Save", exact=True)
    tap("Every month")  # the offer of a reminder to take it again
    gone("No thanks")
    see("2/5")


@step("plans")
def set_food_goals() -> None:
    page("Track", "Nutrition")
    tap("Set your daily goals")  # the page starts with this offer
    fill("Protein", "110")
    tap("Micronutrients")
    fill("Fiber daily target", "30")
    tap("Save targets")
    gone("Save targets")


@step("plans")
def add_saved_meal() -> None:
    page("Track", "Nutrition")
    tap("New saved meal")
    fill("Name", "Usual lunch")
    fill("Calories", "450")
    tap("Save", exact=True)
    gone("Cancel")
    see("Usual lunch")


@step("plans")
def add_meal_slot() -> None:
    page("Track", "Nutrition")
    tap("Meal slots", "Add meal")
    press(fields()[-1])
    write("supper")
    tap("Save", exact=True)
    gone("Customise your meal slots")
    find("Supper")


@step("plans")
def add_calendar_event() -> None:
    page("More", "Calendar")
    tap("Add an event")
    fill("Title", "Blood test")
    tap("Save", exact=True)
    gone("Add event")
    see("Blood test")


@step("plans")
def add_measurement_reminder() -> None:
    page("More", "Calendar")
    tap("Calendar options", "Measurement reminders")
    tap("Add", exact=True)
    tap("Measurement")
    pick("What to record each time picker", "Weight")
    tap("Save", exact=True)
    gone("What to record")
    find("Measure Weight")


@step("plans")
def add_reminder() -> None:
    page("More", "Calendar")
    tap("Calendar options", "Measurement reminders")
    tap("Add", exact=True)
    tap("Custom")
    fill("Title", "Change the filter")
    tap("Save", exact=True)
    gone("Every N")
    find("Change the filter")


@step("plans")
def add_report_template() -> None:
    page("More", "Reports")
    tap("Custom report", "Save as template")
    fill("Template name", "For Dr Byrne")
    tap("Save", exact=True)
    gone("Save report template")
    page("More", "Reports")
    find("For Dr Byrne")


@step("plans")
def review_doctor_report() -> None:
    """As far as the app goes: the last step is not built on the phones yet and says so."""
    page("More", "Reports")
    tap("Share with a doctor", "Continue", "Review what your doctor will see")
    find("Use the web app to review and share")


@step("plans")
def send_invite() -> None:
    page("More", "Settings", "Family & access", "People with sign-in access")
    tap("Invite", exact=True)
    fill("Email", "sam@example.org")
    tap("Send invite")
    confirm_password()
    see("Invite created")
    tap("Done")


@step("plans")
def add_api_key() -> None:
    page("More", "Settings", "Advanced", "API keys")
    tap("Create API key")
    fill("Name", "Weight script")
    fill("Current password", PASSWORD)
    tap("Create key", "Done")
    see("Weight script")


@step("plans")
def add_connection_code() -> None:
    page("More", "Connections")
    tap("Connect with a relative", "Create code")
    confirm_password()
    see("Copy code")


def run(name: str, steps: Callable[[], None]) -> bool:
    print(f"=== {name}", flush=True)
    started = time.time()
    try:
        steps()
        if crash := ui.crash_log():
            raise ui.Crashed(crash)
        print(f"ok  {name} ({time.time() - started:.0f} s)", flush=True)
        return True
    except (ui.Stuck, ui.Crashed) as problem:
        shot(f"failed-{name}")
        (ui.OUT / f"failed-{name}.log").write_bytes(ui.adb("logcat", "-d", "-b", "all"))
        traceback.print_exc(limit=-3, file=sys.stdout)
        print(f"FAILED  {name}: {type(problem).__name__}: {str(problem)[:3000]}", flush=True)
        if isinstance(problem, ui.Stuck):
            show()
        else:
            # The next step answers for its own crash.
            shell("logcat -b crash -c; logcat -b events -c")
        return False


def server_errors() -> list[str]:
    """Requests the server itself failed on (5xx)."""
    log = ui.OUT / "server.log"
    return [
        line[:300] for line in log.read_text(errors="replace").splitlines() if '"status": 5' in line
    ]


if __name__ == "__main__":
    part, *only = sys.argv[1:]
    launch()
    if not (run("signup", signup) and run("first_setup", first_setup)):
        sys.exit("failed: no account to walk with")
    failed = [
        name
        for name, steps in STEPS[part].items()
        if (not only or name in only) and not run(name, steps)
    ]
    if errors := server_errors():
        print("\n".join(["the server failed on:", *errors]))
        failed.append("server")
    sys.exit(f"failed: {', '.join(failed)}" if failed else 0)
