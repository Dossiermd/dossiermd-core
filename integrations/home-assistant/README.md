# DossierMD for Home Assistant

Brings a DossierMD family into Home Assistant: vitals as sensors, appointments as a
calendar, today's medications as a to-do list — and, with a write-scoped key, a way to
push readings from the health devices Home Assistant already talks to back into the
record.

That last direction is the point. Home Assistant speaks to smart scales, blood-pressure
cuffs, thermometers, pulse oximeters and wearables; without something like this, those
readings live in HA's recorder database and nowhere else. With it, they land in the
person's actual health record.

---

## What you get

Every entity belongs to a Home Assistant **device per tracked person**, so one family
member's vitals, calendar and medication list are grouped together.

| Entity | Per | What it is |
|---|---|---|
| `sensor.*` (one per series) | series | The latest reading — blood glucose, weight, heart rate, a custom metric… Blood pressure becomes two sensors (systolic + diastolic). |
| `sensor.*_next_appointment` | person | Timestamp of the next scheduled event, with title/type/location as attributes. |
| `sensor.*_doses_outstanding` | person | How many medication/supplement doses are still due today. |
| `sensor.*_medication_adherence` | person | Mean 30-day adherence across the scheduled regimen. |
| `binary_sensor.*_dose_due` | person | On while anything is still due today. |
| `binary_sensor.*_event_today` | person | On when something is on today's calendar. |
| `binary_sensor.*_abnormal_lab_result` | person | On when the **most recent** lab panel has an out-of-range result. |
| `calendar.*_health_calendar` | person | Appointments, tests, vaccinations and reminders. Creates events too, with a write key. |
| `todo.*_medications_supplements` | person | Today's doses. **Ticking an item logs a real intake in DossierMD.** |

Plus three services: `dossiermd.log_measurement`, `dossiermd.log_dose`,
`dossiermd.create_event`.

## Install

**HACS (custom repository)** — this integration lives inside the DossierMD monorepo, and
HACS expects `custom_components/<domain>/` at a repository root, so it must be added from
a split-out mirror repository rather than this path directly.

**Manually** — copy `custom_components/dossiermd/` into your Home Assistant
`config/custom_components/` directory and restart Home Assistant.

Then: **Settings → Devices & services → Add integration → DossierMD**.

## Set up

1. In DossierMD, go to **Settings → Advanced → Developer → Create API key**. Re-enter your current password and, when two-factor is on, an authenticator or recovery code.
   - Choose **Read-only** to just display data.
   - Choose **Read & write** to also log readings and doses from Home Assistant.
   - The key is shown once. It is bound to one family and can never reach another.
   - Confirm with your current password and, if enabled, a two-factor or recovery code.
     Keys expire after 90 days by default; explicitly choose **Never** for a long-lived integration.
2. In Home Assistant, enter your **server URL** (the address you sign in at, for example
   `https://dossiermd.example.com`) and paste the key.

If you hand-pick scopes instead of using the presets, **`profile:read` is required** —
every entity here belongs to a person, and that scope is what lists them. Setup refuses a
key without it rather than installing to an empty integration. Everything else is
optional and simply omits its entities.

The key alone decides what Home Assistant can see and do — the integration hides
whatever it was not granted. A read-only key produces a read-only to-do list and a
calendar with no "add event" button, rather than controls that fail when used.

## Options

**Settings → Devices & services → DossierMD → Configure**

- **Update interval** (default 10 min). API keys are rate limited (60 requests/minute per
  key); a refresh costs about five requests.
- **Calendar lookahead** (default 60 days) — how far ahead the *sensors* load. The
  calendar entity always fetches whatever range you are actually viewing.
- **Show readings logged within** (default 365 days) — a series with nothing newer stops
  appearing as a sensor.

## Mirroring a Home Assistant device into DossierMD

The blueprint in `blueprints/automation/dossiermd/` does this in a few clicks: pick a
sensor, pick a person, pick the metric. Copy it into
`config/blueprints/automation/dossiermd/` and import it.

By hand, the same thing:

```yaml
automation:
  - alias: Log bathroom scale to DossierMD
    triggers:
      - trigger: state
        entity_id: sensor.bathroom_scale_weight
    conditions:
      - condition: template
        value_template: "{{ is_number(trigger.to_state.state) }}"
    actions:
      - action: dossiermd.log_measurement
        target:
          device_id: <the person's DossierMD device>
        data:
          metric: weight
          value: "{{ trigger.to_state.state | float }}"
          unit: kg
          measured_at: "{{ trigger.to_state.last_changed.isoformat() }}"
```

Repeated identical readings are safe: `log_measurement` sends an `Idempotency-Key`
derived from the reading itself, so when a restart or a flapping sensor sends the same
reading again, DossierMD records it once (it keeps these keys for a year). A reading that
differs in any field, such as its time, value, unit or notes, still lands.

A few more things worth automating:

```yaml
# Announce tomorrow's appointments at dinner time.
- triggers:
    - trigger: time
      at: "18:30:00"
  conditions:
    - condition: template
      value_template: >-
        {{ (state_attr('sensor.jane_next_appointment', 'title') is not none)
           and (as_timestamp(states('sensor.jane_next_appointment')) - as_timestamp(now())) < 86400 }}
  actions:
    - action: notify.family
      data:
        message: >-
          Tomorrow: {{ state_attr('sensor.jane_next_appointment', 'title') }}
          at {{ states('sensor.jane_next_appointment') | as_datetime | as_local }}

# Log a dose from an NFC tag stuck on the pill box.
- triggers:
    - trigger: tag
      tag_id: pill-box-morning
  actions:
    - action: dossiermd.log_dose
      target:
        device_id: <the person's DossierMD device>
      data:
        supplement: Vitamin D

# Nudge if the evening meds are still outstanding.
- triggers:
    - trigger: time
      at: "21:00:00"
  conditions:
    - condition: state
      entity_id: binary_sensor.jane_dose_due
      state: "on"
  actions:
    - action: notify.mobile_app_jane
      data:
        message: "{{ state_attr('sensor.jane_doses_outstanding', 'outstanding') | join(', ') }} still to take"
```

## Privacy notes

- Home Assistant talks **only to your DossierMD server** — no third-party service, no
  telemetry, nothing leaves your network beyond that one connection.
- The integration reads through the public API, which is an **egress path**: records and
  medications marked "Keep private" in DossierMD are filtered server-side and never
  appear in Home Assistant. That is deliberate: every egress path holds the "Keep private" rule.
- Every call is audited in DossierMD against the specific key, visible under the Activity
  log. Revoking the key in the app cuts access off at the next refresh.
- Diagnostics downloads are redacted to counts and metric names only — never values,
  people's names, or the token.
- Home Assistant's own recorder will keep a history of whatever these sensors report.
  If that matters to you, exclude them in your `recorder:` configuration.

## Troubleshooting

- **"That token was rejected"** — the key was revoked or has expired. Mint a new one; the
  integration will ask for it via the reauth prompt.
- **Some entities are missing** — the key was not granted that scope. Check which scopes
  it holds in the app, or mint a broader key.
- **A sensor shows a plain number with no nice unit handling** — the reading's unit is not
  one Home Assistant recognises for that kind of measurement, so the device class is
  dropped rather than the entity breaking. The value is still correct.
- **Nothing updates** — check the Home Assistant log for `custom_components.dossiermd`.
  Rate-limited refreshes retry on the next interval on their own.

### Measurement unit compatibility

Known metrics now refuse unknown units with HTTP 422 `measurement_unit_unsupported`
in API v1. Use an allowed unit or spelling alias from authenticated
`GET /measurement-reference` on the app API (the reference lists all metrics, aliases
and bounds). For example weight accepts `kg`, `lb`/`lbs`/`pounds`, `st` and `g`;
glucose accepts `mmol/L` or `mg/dL` (case and surrounding whitespace are accepted).
Blank or null means the metric's canonical unit. Free-text units belong to `other`.

The `profile:read` roster contains exactly `id`, `display_name`, and nullable
`relationship_label`. Home Assistant uses the id and display name and needs no
broader scope. The selected family's current `public_api` policy applies to every
request: policy-off returns 404; expired/revoked credentials return 401 and missing
scopes return 403. Existing keys remain visible and revocable in DossierMD Settings
when new API work is disabled.
