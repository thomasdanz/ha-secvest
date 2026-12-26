# Architecture

This document describes the target structure of the ABUS Secvest integration for Home Assistant. Decisions with alternatives are recorded as ADRs in [`adr/`](adr/).

The panel's API is documented separately in the `secvest-api` repository ("the specification"). This document only describes how the integration uses it.

Terms follow the manufacturer's wording, see the [glossary](glossary.md).

**Tested panel:** Secvest Touch FUAA50500 with firmware v3.01.31. Other firmware versions are untested ([ADR 0005](adr/0005-supported-panel-firmware.md)).

## Guiding principles

1. **The panel's stability comes first.** A full TLS handshake takes the panel about 6.5 s, it closes idle connections after 10 to 30 s, and parallel requests have not been shown to be safe (through a proxy, when the app sent four or more requests at once, the extra ones took about 3.4 s each). Every design decision puts the panel's stability first: one connection, strictly sequential requests, never more load than the official app, and back off on trouble.
2. **Verify, don't assume.** The panel's behaviour depends on its configuration. The same command can succeed, be silently ignored (200 with the old state) or be rejected (409, 403). The integration therefore never infers the outcome from a status code alone: after every command — also after an error response — it first reads the real state, and only then reports success or an error.
3. **Fail safe on authentication.** Failed logins at the panel's web interface and at the keypad are known to raise a code tamper alarm. At the REST API, three failed authentications in a row raised no alarm on the reference panel; whether more count is unknown and deliberately not tested. As a precaution, a failed authentication stops all requests until the user provides new credentials — the integration never causes several failed logins in a row.
4. **Logic never relies on texts.** Texts from the panel (`desc`, `ui-string`, zone and partition names) come from its language pack and user settings; they are only displayed. Logic uses structured fields such as `type`, `id` and states, without exception (the entry delay detection from the log, the one planned exception, was dropped: #36).
5. **No surprises for users.** Everything is configured in the UI. Every failure explains itself in the UI, in English or German.

## Layers

```text
┌──────────────────────────────────────────────────────────────┐
│ Home Assistant                                                │
│                                                               │
│  config_flow.py      alarm_control_panel.py  binary_sensor.py │
│  options_flow.py     switch.py  sensor.py  event.py           │
│  zone_group_flow.py  diagnostics.py  logbook.py               │
│  flow_helpers.py              │                               │
│        │                      ▼                               │
│        │               entity.py (base classes)               │
│        │                      │                               │
│        └──────────►  coordinator.py  ◄── __init__.py (setup)  │
│                              │                                │
└──────────────────────────────┼────────────────────────────────┘
                               │  only way to reach the panel
┌──────────────────────────────▼────────────────────────────────┐
│ API client (no Home Assistant imports)                        │
│                                                               │
│  client.py   high-level operations (get_partitions, arm, …)   │
│  transport.py  single connection, request queue, timeouts     │
│  models.py   dataclasses and enums parsed from JSON           │
│  errors.py   typed exceptions                                 │
│  parsing.py  lenient JSON, spelling variants, timestamps      │
└──────────────────────────────┬────────────────────────────────┘
                               │ HTTPS, Basic Auth
                               ▼
                         Secvest panel
```

Repair issues are raised by the coordinator itself.

### API client

The API client is a self-contained Python package without any Home Assistant dependency (see [ADR 0002](adr/0002-api-client-package.md)). It can be used and tested on its own.

| Module | Responsibility |
|---|---|
| `transport.py` | Owns the single HTTPS connection and the TLS session cache (ADR 0001). Serialises every request through one queue. Applies timeouts, maps responses to typed errors, measures timings and counts full handshakes and resumptions. Verifies the certificate (system's CA store, or a pinned fingerprint, #149) and reads it for the flows (`probe_certificate`, nothing sent). Blocks all requests after an authentication failure or an untrusted certificate. |
| `client.py` | One method per API operation the integration uses (push registration is deliberately not included): `get_system`, `get_partitions`, `get_zones`, `get_alarms`, `get_faults`, `get_log`, `get_log_since`, `set_partition_state`, `set_zone_omitted`, plus `hold()` for command sequences. The only place that knows paths, bodies and the log filter; refuses states the app never sends (alarm states) and invalid ids without a request. Returns models, raises errors. No retries, no verification — that is the coordinator's job. |
| `models.py` | Frozen dataclasses (`System`, `Partition`, `Zone`, `PanelEvent` for faults and alarms, `LogEntry`, `LogEvent`) and enums. Partitions are identified by their one-based number everywhere, although the log counts them from zero. Outputs and cameras aren't modelled, since the integration doesn't read them. Faults and alarms share one event model, because the panel emits both in the same format; all fields except the identifying ones are optional. Unknown enum values are kept as raw strings instead of failing. |
| `parsing.py` | Lenient JSON parsing (control characters, ids as strings), both spellings of alarm states, conversion of log timestamps from panel local time. |
| `errors.py` | `SecvestError` and subclasses: `AuthenticationError` (401) with its subclass `CertificateError` (untrusted certificate, nothing sent, #149), `InstallerLockedError` (403 installer), `NotAllowedError` (403 empty), `NotFoundError` (404), `InvalidRequestError` (400), `ArmingBlockedError` (409, carries the faults), `CommunicationError` (timeouts, connection errors, unexpected responses) with its subclass `ConnectionLostError` (the connection broke after a command was sent, so its outcome is unknown). |

### Web interface client

Reading the panel's web interface (#56) is a different interface with its own login, session and safety rules (documented in the specification's `openapi-webui.yaml`). It lives in the subpackage `webui/` next to the REST client, also without Home Assistant imports (a test enforces it), and sends through the same `Transport`: one connection, one queue.

| Module | Responsibility |
|---|---|
| `webui/client.py` | `WebClient.read()`: holding the queue, `POST /sec_login.cgi` (form, no Basic Auth), `POST /sec_zones.cgx` (the wireless zone list, `bus=0`, no CSRF token needed) and `POST /sec_about_panel.cgi` (Info → Zentrale, #194; if it fails, the read still counts) with the session cookie, and `POST /index.htm` (logout) once, whatever happened, never repeated. Refuses credentials the web interface can't take (a password with `&`, more than 16 characters) without a request. Never the main page or `events.cgx`: their scripts make the panel run commands (e.g. a firmware check). |
| `webui/parsing.py` | The session id from the login page (`0` or missing: failed login), firmware, language pack and serial number from Info → Zentrale (by the page's structure and the values' formats, #194) and the zone list's updates, matched as text (no XML parser, which is open to entity attacks); row n is zone 201 + n. By ids and value formats only, never by labels. Unknown values stay unknown and are reported for the log. |
| `webui/models.py` | `WebZoneStatus` per wireless zone: `signal` and `repeater_signal` (`Level`: current and lowest level, 0-9), `battery_low`, `supervision_fault`, `tamper`; `PanelInfo` (firmware, language pack, serial number); `WebRead`, one read's result. |
| `webui/errors.py` | `WebCredentialsError` (nothing sent), `WebLoginFailedError` (refused, or the login went out without an answer), `WebSessionEndedError` (401 for the data: the panel ended the session, not wrong credentials). |

`transport.py` sends these with `request_web()`: no Authorization header, form-encoded bodies, the cookie; it returns status and body unjudged. A 401 there doesn't block the transport. It tells a request that never went out (connecting failed, or the panel closed the connection before sending: sent once more) from one that went out without an answer (`ConnectionLostError`, never sent again), since a login that went out may have counted. After the REST API's 401 or an untrusted certificate nothing goes to the web interface either.

### Home Assistant integration

| Module | Responsibility |
|---|---|
| `__init__.py` | Sets up the client and coordinator per config entry, forwards platforms, unloads cleanly. |
| `coordinator.py` | The only user of the client. Schedules polling rounds and log polling, executes commands and verifies them, applies backoff and pause, tracks the installer lock and the authentication state. Holds the latest `PanelState`. |
| `entity.py` | Base entity classes: device info for the panel and per zone, availability rules, common attributes. |
| `alarm_control_panel.py` | One panel per selected partition. Maps the partition state to Home Assistant states; an alarm is detected from the partition state itself (`*-alarm`, `acknowledged`), `/alarms/` only adds details. Arm/disarm call `commands.py`. |
| `commands.py` | The command sequences (arm, disarm, switching between the armed modes, acknowledging before disarming, omitting): hold the queue, send through `SecvestCoordinator.async_command`, judge by the verified state, and turn failures into one translated error plus the `secvest_arming_failed` event, fired once for every failed arm or disarm, also without a verified state (installer lock, lost connection, wrong code, #126). The one exception is arming without any code while codes are configured: Home Assistant refuses it before the entity is called (#143). A connection problem at the read before a sequence is `unreachable`: nothing was sent (#128). The event carries the calling action's context and the code's user name, so automations can tell where a command came from (#120), the alarm panel's entity id, and whether omitting the open zones once would let it arm (#118). Also omitting the open zones that block arming once, then arming (`secvest.omit_and_arm`, #118). |
| `binary_sensor.py` | Zone open/closed, zone problem, arming blocked per partition, installer lock. |
| `switch.py` | Omit switch per omittable zone. |
| `sensor.py` | Faults count with details. |
| `event.py` | The log event entity: receives each batch of new log entries from the coordinator and fires one event per entry, oldest first; also fires `secvest_log_entry` for the logbook (#34). |
| `logbook.py` | Describes `secvest_log_entry` in Home Assistant's logbook: the entry's text with the panel's time, since the event entity's own logbook rows only show the type (#34). |
| `config_flow.py` | Setup (address and credentials, partition and zone selection), reauthentication, reconfiguration (address, credentials, certificate check, #138), the stored data's version, and the registration of the options and zone group flows (#147). |
| `options_flow.py` | The options: a menu with the settings (partitions, intervals, User-Agent, then the zones step), the codes (add, change, remove, #141) and taking over names from the panel (#137). |
| `zone_group_flow.py` | Adding and changing zone groups (subentry flow, #67). |
| `flow_helpers.py` | Form parts shared by the flows: partition selector and the zones step (excluded zones, device class per zone). |
| `log.py` | The log state (#11): the baseline, the entries of the overlap window, de-duplication by content and the stored state. |
| `schema.py` | The schema library of the forms and the action: voluptuous at runtime, which Home Assistant 2026.10 maps to probatio at startup (older versions use it as it is), and probatio's types for the type checks; goes once the minimum reaches 2026.10 (#187). |
| `certificates.py` | Subject, issuer, validity and fingerprint of a certificate for the flows (#149); only displayed. |
| `web.py` | The web interface's coordinator (#56), separate from the polling rounds (see "Web interface reads"); the dBm range of a level. |
| `repairs.py` | The repair flow that confirms a new web login after a failed one (#56). |
| `codes.py` | Codes for arming and disarming (in the options since 1.3, #141; config subentries before, #116): user name plus a salted hash (PBKDF2) of a four-digit code and its parameters (`kdf`; missing means `pbkdf2-sha256-100000`, as stored before 0.3); lookup by code, hashing all stored codes in one executor job so the event loop isn't blocked (#139). The hash protects against casual reading of the configuration only: four digits are 10,000 candidates. Home Assistant's own: they can't be checked against the panel (no API, and failed logins must be avoided). |
| `groups.py` | Zone groups as stored in their subentries; what a change of which reloads the entry. |
| `diagnostics.py` | Diagnostics download (#43): the raw answers of the last round (the transport keeps the last answer to each read, not the log), connection counters (handshakes, resumptions, reconnects), polling and backoff state, the log state without its entries, the stored settings and the tested firmware (ADR 0005). Redacted: address, credentials, codes (only their number and hash parameters remain) and every name and text (installation, partitions, zones, zone groups, users, fault texts). Sends nothing. |
| `translations/` | `en.json`, `de.json`. |
| `brand/` | `icon.png` and `icon@2x.png`, rendered from `assets/icon.svg` by `scripts/render_icon.py`; Home Assistant (2026.8 and later) serves them itself and falls back to the icon for the logo and dark mode. Own design, not ABUS artwork. |

## Request handling

All communication with one panel goes through one queue in `transport.py`:

- **One connection, resumed TLS sessions.** One HTTPS connection at a time. The panel closes idle connections after 10–30 s, so most polling rounds need a new connection; each reconnect resumes the previous TLS session (about 13 ms instead of a 6.5 s handshake). This needs a blocking client run in the executor (see [ADR 0001](adr/0001-http-client.md)).
- **Fresh connection when idle.** A connection idle for more than a few seconds, or already closed by the panel, is replaced before the next request, so a command is rarely sent into a connection the panel is just closing. Reads within a polling round share one connection.
- **Strict order.** A request starts only after the previous one has finished. User commands are placed ahead of pending polling requests but never interrupt a running request.
- **Timeouts.** A generous connect timeout covers the slow TLS handshake; shorter read timeouts afterwards; a longer one for the log.
- **Certificate (#149).** With the check on (the default), a certificate with a publicly trusted chain is verified against the system's CA store with host name check, so renewals pass; a self-signed one, such as the panel's own, is pinned by its SHA-256 fingerprint, which the transport compares right after the handshake and before anything is sent (also on resumed sessions). Its validity dates don't matter: OpenSSL rejects an expired trust anchor, and the panel certificate's validity is unknown. With the check off, nothing is verified (an escape hatch, e.g. for a panel that turned out to create a new certificate at every restart). An untrusted certificate is handled like a 401 (see "Error handling").
- **Headers.** Every request carries Basic Auth (preemptively, the panel sends no challenge), `Accept` and `Content-Type: application/json` and a User-Agent: `ha-secvest/<version>` unless the user overrides it (e.g. for a reverse proxy that filters by User-Agent). No `Connection: close`.
- **Authentication gate.** After a 401 the transport rejects every further request, also those already queued, without sending them. New credentials mean a new transport: the entry is reloaded after reauthentication.
- **Closed transport.** Once closed (the entry unloads), the transport rejects every request with a `CommunicationError` without sending it.
- **Direct access and reverse proxy.** The integration must work both directly against the panel (the design case) and through a TLS-terminating reverse proxy in front of it. A proxy holds its own TLS session to the panel, so the slow handshake doesn't occur on that path; session resumption towards the proxy is harmless. The load rules apply unchanged, since every request still reaches the panel.

### Don'ts

Other Secvest integrations were reviewed for this design. These patterns load the panel unnecessarily or act on guesses, and are not allowed here:

- **No `Connection: close`** and no new connection per request — every new connection without session resumption costs a 6.5 s handshake.
- **No path variants.** One request per operation with the exact path; no trying `/x/` and then `/x` on failure.
- **No automatic retries of commands** (arm, disarm, omit, and acknowledging while disarming). The outcome is determined by the verification refresh. Single exception: if the connection was lost after sending and the verification shows the target was not reached, the command is sent once more.
- **No retries after a failed login**, neither REST nor web interface.
- **No full log download per polling round.** The full log is fetched once, to set the baseline; after that only incrementally and rarely.
- **No guessed requests.** Only calls documented in the specification (observed on a panel or defined by the official app) are sent.

## Data flow

### Polling

```text
every status interval (default 30 s, minimum 24 s):
    partitions → alarms → faults → zones of each selected partition
every log interval (default 5 min, minimum 2 min), at the start of the next round:
    log entries from one hour before the newest known one
```

**Log polling without gaps:**

- **Baseline:** on the first start, and whenever the stored log state is missing, the full log (up to 600 entries) is fetched once. Its newest entry is the baseline; these entries fire no events. This doesn't depend on the panel clock matching Home Assistant's.
- **Increments:** `$filter=timestamp ge <newest known timestamp − 1 h>`. The overlap returns already known entries again on purpose: it covers entries written later within the same second, and the hour the panel's local clock repeats when daylight saving time ends.
- **De-duplication by content:** an entry counts as known if `id`, timestamp, text and event fields all match. The `id` alone isn't enough, since it seems to be derived from the timestamp and could repeat when the clock goes back.
- **Persistence:** the newest timestamp and the entries of the overlap window are stored (a Home Assistant `Store` per entry, removed with the entry), so a Home Assistant restart neither replays nor skips entries.
- **Schedule:** the log is read at the start of a regular round once the log interval is due (before the state, so the state the round publishes isn't delayed by the slow log read), on the round's connection, so it never runs in parallel to it and follows its backoff, the installer lock and the 401 gate. The first read comes about a minute after setup, so setup doesn't wait for the slow log. A failed log read doesn't fail the round (logged once); the log is read again after the next interval. Verification rounds after commands don't read the log. New entries go to listeners, oldest first: the log event entity (#34).
- **Time:** log timestamps are the panel's local wall-clock time; they are read in Home Assistant's time zone, which is assumed to be the panel's (#8). In the hour that repeats when daylight saving time ends, the earlier occurrence is used.
- **Limits (documented):** entries written after a panel restart before its clock is set (dated 2019-01-01), and more than 600 new entries between two log polls, can be missed.

The partition state alone tells whether a partition is in alarm, so an alarm is detected even if `/alarms/` fails. `/alarms/` is still part of the round for the alarm type and other details.

The coordinator merges the results into one immutable `PanelState` and notifies the entities. A round never overlaps with another round; if a round takes longer than the interval, the next one starts late instead of piling up.

- **Setup** runs the first round; the entry is loaded only once it succeeded. A 401 there stops the entry without a retry (reauthentication, see "Error handling"); other failures let Home Assistant retry the setup later.
- **Quick reloads:** a reload (changed options or zone groups) within the minimum spacing takes the last successful round's result instead of waiting for a new round, as long as the address and the selected partitions are the same (after a new address it may have been another panel's, #138); nothing is sent, and the next round keeps the spacing. The installer lock and the backoff go on from where the rounds since left them, so a reload after a locked or failed round shows neither an unlocked panel nor a fresh start. Both are kept per entry and dropped when the entry is removed.
- **Minimum spacing:** a round never starts sooner than 24 s after the previous one started, whatever triggers it (interval, a manual refresh, setup retry, reload after an options change). The time of the last round is kept outside the coordinator, so a new coordinator after a reload or setup retry keeps the spacing; a round that comes too early waits.
- **Manual refresh:** there is no refresh button; Home Assistant's `homeassistant.update_entity` action on any of the integration's entities runs a round, within the same minimum spacing.
- **Commands go first:** a round doesn't hold the request queue, so a command can go ahead between two of its reads.
- **Renames:** a regular round compares the names of the selected partitions and of the zones with those at setup, by partition number and zone id (principle 4). A rename reloads the entry once, which takes the round's result (quick reload): entity names, zone device names and attributes follow without another request, ids stay, and names set in Home Assistant are kept (entity registry name, device `name_by_user`). Verification rounds don't reload, so a reload never falls into a command; the next regular round does (#137).
- **Zones:** only the zone lists of the selected partitions that have zones (according to `/system/partitions/`) are read; a zone in several selected partitions is kept once. A selected partition without zones raises a repair issue (like all repair issues, only from a complete round) (it shows only its state and can't be armed), which leads to the options to deselect it and can be ignored if the partition is empty on purpose; it disappears once the partition has zones again or is deselected. A selected partition the panel doesn't report at all (not expected: the tested panel always reports its four partitions) is skipped and raises the same kind of issue. The issue is logged once per change.

### Commands and verification

```text
entity action (e.g. arm away)
  → coordinator.arm(partition, target)
      0. the whole sequence holds the request queue — no polling round in between,
         the entity keeps showing its previous state until the sequence ends
      1. if switching between armed modes: disarm first (verified);
         if disarming during an alarm (*-alarm): acknowledge first (verified)
      2. PUT partition state; keep the response (200, 409 with faults, 403, …)
      3. verification refresh: partition (+ faults, zones) — always, also after
         an error response
      4. target state reached?  yes → done (even if step 2 answered an error)
                                no  → arming_failed; the reason comes from the
                                      error response and the fresh state
                                      (see "Failed arming")
```

The verification refresh replaces the next regular polling round, so a command doesn't add a burst of extra requests: the schedule starts again from it, and the minimum spacing counts from it. A regular round that read part of the state before the command and finishes after it discards its result, so it can't overwrite the verified state with an older one. The verification is a full round (partitions, alarms, faults, zones), which covers every kind of command with one mechanism.

**Error responses are verified too.** An error response is never reported directly: the fresh state decides. If the target state was reached anyway (e.g. someone armed at the keypad at the same moment), the command counts as successful. The same applies to omitting zones: after a 403, the zone is read again, and its `omitted` and `omittable` decide the outcome and the message. Exceptions are the responses after which no further request is sent: a 401 (authentication gate) and the installer lock (every request fails); there the error is reported with the last known state.

**Disarming during an alarm:** the official app only allows `unset` from `set`/`partset` or from `acknowledged`. Disarming a partition in an alarm state (`set-alarm`, `partset-alarm`, `unset-alarm`) therefore first acknowledges the alarm and then disarms, each step verified, like switching between armed modes. A direct `unset` from an alarm state is never sent (see "No guessed requests"). Arming during an alarm (an alarm state or `acknowledged`) isn't sent at all; the message asks to disarm first. There is no separate acknowledge action: disarming covers it (decided 2026-09-28). The acknowledge step counts as done once the partition is no longer in an alarm state. Not tested at a real panel (it would need an alarm).

**Fresh state before a sequence:** what to send first (disarm before switching modes, acknowledge before disarming, or refusing to arm during an alarm) is decided from the partition read right before, within the same hold, not from the last round, which can be an interval old. A 401 or the installer lock at that read is handled like in a round. If the partition already is in the requested state, nothing is sent (the official app never sends such a request); the command succeeds, the entities show the partitions just read, and `changed_by` stays as it was (#142), unless the state changed since it was last shown.

**Connection lost after sending a command** (`ConnectionLostError`): the command may or may not have reached the panel. The integration first runs the verification refresh; only if the target state was not reached, it sends the command **once** more (verified again). This includes a command that first didn't go out because the panel had just closed the connection, and then broke off after going out on a new one. This is the single exception to "no automatic retries of commands" and is safe because a state change the panel already applied is not applied twice.

### Web interface reads (#56)

Off by default; turned on in the options, with an interval of 1 to 24 hours (default 12). Each read writes two of the panel's 600 log entries ("Log in (Web)", "Log out(Web)"), so it is rare. Values from the web interface and the REST API are never mixed in one entity, since they are read at very different intervals; the web interface has entities of its own.

- **Schedule:** the first read comes `FIRST_WEB_DELAY` (2 minutes) after setup, so setup doesn't wait; then every interval. A reload takes the last read's values (kept per entry outside the coordinator, like the rounds) and keeps its schedule. A manual read (`homeassistant.update_entity` on a web entity) never comes sooner than 5 minutes after the last one; it keeps the values instead. Nothing is read while the installer is logged in.
- **One read:** four requests, holding the queue (see the web interface client). The panel ends idle sessions after about 55 s, so no session is kept open.
- **Firmware and serial number** (#194): from Info → Zentrale in the same session, no extra log entries. The panel device gets `sw_version` and `serial_number` (a value the page doesn't show keeps the device's); the model stays "Secvest", the page's part number isn't exact. A firmware other than the tested one (ADR 0005) is logged once and raises a repair issue that can be ignored. The diagnostics leave the serial number out.
- **Failed login:** success is only a `200` with a session id other than `0`. Anything else, including a login that went out without an answer, sets `web_login_failed` in the entry data, stops all web reads (also after a restart) and raises a fixable repair issue; confirming it clears the flag and reloads, so the next read logs in once more. New credentials (reauthentication, reconfiguration) clear it too, the same credentials don't. Failed web logins count towards a code tamper alarm and leave no log entry at the panel, so the integration never logs in again on its own. The error text in the page is only logged.
- **Unusable credentials** (a password with `&` or longer than 16 characters, a user code longer than 16): nothing is sent; a repair issue says so, and the options refuse turning the web interface on.
- **Other failures** (a server error, an ended session's 401, no answer to the data request): the values stay, the error is logged and in the diagnostics, the next interval tries again.

### Omitting open zones once, then arming (#118)

The action `secvest.omit_and_arm` (an entity action of the alarm panels, registered at the integration's setup) is meant as the follow-up of a failed arming, e.g. from an actionable notification, since HomeKit can't ask a follow-up question. The whole sequence holds the queue:

1. The code is checked as for arming.
2. A fresh read of the partitions, the partition's zones and the faults (three requests). A partition that isn't disarmed is left to the regular command.
3. The open, not omitted zones of the partition block arming; at `partset` only those with `inner` (most likely "Intern überwacht"; unconfirmed, every zone of the reference panel has it). If one of them can't be omitted, or a fault other than an open zone prevents arming, nothing is sent (`not_omittable`).
4. Each blocking zone is omitted through the zone's verified omit command; if one fails, the zones omitted so far are included again (`omit_failed`).
5. The partition is armed like with the regular command, verified.
6. If arming fails, the zones omitted in step 4 are included again, each verified: the panel includes omitted zones only at the next disarm, so they would otherwise stay unguarded at the next arming. A zone that stays omitted gets its own event (`still_omitted`).

The `secvest_arming_failed` event says whether to offer the action (`can_omit_and_arm`: the failure named only open zones that can be omitted, and it wasn't the action's own) and marks the action's own failures (`omit_and_arm`), since an automation usually calls it and would otherwise filter its context out.

### Failed arming

The panel reports a refused arming in several ways: `409` with the blocking faults, `200` with the unchanged state ("silently ignored", depending on its configuration), or an empty `403` when the user may not operate the partition. All are **the same failure for the user** and are reported the same way:

- The action fails with one error type (`arming_failed`), shown in the UI like any failed action and visible in automation traces.
- An `arming_failed` event is fired with partition, requested state and reason, so automations can react (e.g. send a notification).
- The message always has the same structure: *"Partition X was not armed: <reason>"*, translated.

Only the reason differs:

| Panel answer | Reason in the message |
|---|---|
| `409` with faults | The blocking zones and faults from the response (certain). An empty list (partition without zones): "the panel refused without naming a reason". |
| `403`, empty body | The user has no permission for this partition (certain). |
| `200`, state unchanged | Derived in the background (likely): the zones of the partition that are open and not omitted; if there are none, the current faults with `prevents-set`; otherwise "the panel did not arm; reason unknown". The message marks this as the likely reason. |

## Error handling

| Error | Integration behaviour |
|---|---|
| `AuthenticationError` | Stop all requests, start the reauthentication flow (Home Assistant shows it prominently, so no separate repair issue); entities become unavailable. Never retried (precaution, see principle 3). The 401 is remembered in the config entry (`auth_failed`), so a restart of Home Assistant doesn't send the rejected credentials again: while it is set, setup starts the reauthentication without any request. The reauthentication asks for user code and password and checks them with exactly one request (`GET /system/`); only its success clears the flag and reloads the entry with a new transport. |
| `CertificateError` | Like a 401: nothing more is sent (the credentials never went out on that connection), the flag `certificate_changed` keeps setup from connecting after a restart, entities become unavailable, and the reauthentication starts. Its first step reads the certificate now presented (at most two handshakes, nothing sent, polling held) and shows it with what changed: another self-signed certificate (old and new fingerprint), a public certificate instead of the pinned one, or a self-signed one instead of a public one. Confirming stores the new verification and reloads; if the credentials were rejected too, they are asked for next and stored together. If the trusted certificate is back meanwhile, one click clears the flag; never without it, so a reload that fails again can't start a loop of handshakes. Commands fail with their own message. |
| `InstallerLockedError` | Keep last known states, mark the panel as locked (attribute and binary sensor), commands fail with a clear message; while the lock is known from the last round, before sending anything (#123). The polling round stops at the first request that reports the lock; the interval stays unchanged. While the lock lasts, each round therefore costs a single request, and the first round after the lock is lifted refreshes everything. The lock doesn't count towards the backoff and keeps the entities available. During setup it lets Home Assistant retry the setup later. |
| `ArmingBlockedError` | Command fails; the message lists the blocking faults and zones. |
| `NotAllowedError` | Command fails. The panel gives the same empty 403 for a zone that isn't omittable and for a partition the user may not operate (omitting zones and changing the partition state); for zones the message tells the two apart by the zone's `omittable`. |
| `InvalidRequestError`, `NotFoundError` | Indicate a bug or a panel that differs from the specification. The command fails, the response is logged; during polling they are handled like a `CommunicationError`. |
| `CommunicationError` | Backoff: after each failed round the delay before the next one is the status interval times two to the power of the failures in a row, up to 5 minutes (60, 120, 240, 300 s with the default interval); after 5 failed rounds in a row polling pauses for 15 minutes (one round per pause). The last state is kept through single failures, so entities don't flap; from the 3rd failed round in a row (about 3 minutes with the default interval) they are unavailable, since a stale state of an alarm panel misleads (#128). A manual refresh doesn't shorten the delay. A successful round resets everything. The backoff state is part of the diagnostics. A failed first round at setup uses Home Assistant's setup retry instead (its own growing delay), with the same minimum spacing. |
| Unknown values in responses | Kept raw, logged once, shown as attributes; never crash. |

## Entity model

The panel's partitions are independent of each other, so everything that belongs to a partition exists once per selected partition. Zones are detectors; a zone can belong to more than one partition, so zones are modelled on their own and reference their partitions.

**Panel device** (one per config entry; manufacturer ABUS, model "Secvest": the API reports no model, serial number or firmware, but only a Secvest speaks it; with the web interface turned on, firmware and serial number come from its Info page, #194; named after the installation: the entry's title from setup, or the name read on request in the options, `installation_name`, #137. Polling doesn't read `/system/`, so a rename of the installation is taken over only on request; the entry's title stays, since it is the first part of the suggested ids of entities added later)

| Entity | Platform | Content |
|---|---|---|
| Faults | sensor | Number of current faults **except "zone open"** (the panel lists every open omittable zone as a fault, even when disarmed; those are counted per partition as open zones); list and readable summary of the same faults as attributes |
| Problem | binary_sensor | On while the faults sensor is above 0, i.e. any fault other than an open zone is present |
| Installer lock | binary_sensor (diagnostic) | On while the installer is logged in at the panel |
| Round duration, connection setup, full handshakes, failed rounds | sensor (diagnostic) | #176: duration of the state reads of the last regular round (without the log read and verification rounds), the last connection setup time (s, device class duration), connection setups without TLS session resumption since the start (total increasing; plain reconnects happen about once per round and tell nothing), consecutive failed rounds (the backoff counter; attributes paused, last error). Durations rounded to two significant digits. Connection setup and full handshakes disabled by default. Always available, since they describe a failing connection too. Home Assistant notifies the entities only at the first failed round of a series; these sensors also register a failure listener (`async_add_failure_listener`), which the coordinator calls after every further failed round, so the other entities aren't written again for nothing. No extra request; mean, minimum and maximum come from Home Assistant's long-term statistics |
| Log | event | One event per new log entry (#34): event type `normal`, `alarm`, `trouble` (`unknown` for a type the client doesn't know); attributes `text` (displayed only), `time` (#8), `user`, `user_name`, `partition` (one-based), `zone`. The baseline fires nothing, and the stored log state keeps a restart from replaying entries. Each entry also gets a logbook row with its text and the panel's time |

**Per selected partition** (entities on the panel device, named after the partition)

| Entity | Platform | Content |
|---|---|---|
| Alarm panel (while codes are configured, a code is needed to arm and disarm, #116; with none configured, none is asked for and a code passed anyway is ignored, #131 — `code_format` and `code_arm_required` follow the configured codes; `changed_by` shows the code's user while that command made the last change; a state change from elsewhere (keypad, app, alarm) clears it, #144) | alarm_control_panel | disarmed / armed_home / armed_away / triggered (and optionally pending), unknown for an unknown state; named after the partition; attributes: panel state (raw, the app's underscore spelling normalised), acknowledged, alarm type of the first alarm `/alarms/` reports for the partition (translated; unknown codes raw) and its zones, the partition's omitted zones (`omitted_zones`, from the zones the round reads; also excluded ones, #119). An alarm `/alarms/` reports for a partition whose state isn't an alarm state (not observed) shows as triggered too and is logged once. A failing `/alarms/` doesn't fail the round (logged once); the partition state still shows the alarm. Unavailable while the panel doesn't report the partition. |
| Open zones | sensor | Number of the partition's zones that are open and not omitted; ids and names as attributes |
| Arming | binary_sensor | "Blocked" / "Free", named "<partition> arming" (until 0.2.5 "arming blocked" with "Possible"; existing entity ids keep `…_arming_blocked`) (no device class: open windows are a state, not a problem). On while open zones is above 0, or a fault other than an open zone with `prevents-set` affects the partition; attributes: the open zones and those faults. Open zones count whether or not the panel lists them as faults: an open entry door is no fault on the reference panel, but arming via the API fails then (configuration-dependent) |

**Per selected zone** (one device per zone, named after the zone with its kind — "Funkzone Keller", "Wireless zone …" in English — with the kind as its model (in Home Assistant's language, German or else English, since the model can't be translated like the name), and linked to the panel device via its device id, so each detector can be assigned to an area; the panel device is registered at setup before the platforms)

| Entity | Platform | Content |
|---|---|---|
| Zone | binary_sensor | Open / closed, unknown for any other zone state; the device's main entity (named after the zone); device class from the options (`zone_device_classes`: door, window, garage door, motion, smoke, …), none by default since the API has no detector type; attributes: zone id, raw zone state, all partitions the zone belongs to, `omittable`, `omitted`, `inner` |
| Zone problem | binary_sensor (problem, diagnostic) | On for any zone state other than open/closed (tamper, fault, …) or a fault affecting the zone; "zone open" faults (type 5000) are ignored, since they appear for every open omittable zone and the zone sensor already shows them; attribute `faults`: the zone's other faults as displayed (type/id without a text) |
| Omit zone | switch | Only for omittable zones (and not excluded ones); on = omitted; turns off by itself when the panel includes the zone again at disarm. Sent without a partition number (`PUT /system/partitions/zones-{zone}/`, like the panel's web interface), so a zone in several partitions doesn't depend on one of them, and the panel checks the user's rights itself (which partition's rights for a shared zone is untested, #193); only a zone of the last round is sent; verified by the zone read afterwards; after an empty 403 the fresh `omittable` decides between "can't be omitted" and "no permission". Hidden with the other entities of grouped zones |

**Per selected wireless zone, from the web interface** (only while it is turned on, #56; on the zone's device, diagnostic; never the REST API's values)

| Entity | Platform | Content |
|---|---|---|
| Signal strength | sensor | The level 0-9 the panel received the zone's last message with, `state_class: measurement`; no unit and no device class: a level is a 3 dB range with open ends, not a measured dBm value. Attributes: `lowest_level` (since the readings were last reset), `dbm_from`/`dbm_to` (the level's range per the installer manual's table, assumed to apply; open ends None), `last_read` |
| Signal strength via repeater | sensor | The same as received by the RF repeater (inferred from the panel's data); unknown for zones no repeater repeats |
| Battery | binary_sensor (battery) | Battery low, from the zone list's column |
| Supervision | binary_sensor (problem) | Supervision fault |
| Tamper | binary_sensor (problem) | Tamper |

The status columns follow the page's column guide; only "omitted" was observed (see the specification). Before the first read the values are unknown; a failed read keeps them; after a failed web login or with unusable credentials the entities are unavailable. Turning the web interface off removes them. Unique ids `<entry>_zone_<zone>_signal_strength`, `…_signal_strength_repeater`, `…_battery`, `…_supervision`, `…_tamper`.

**Zone groups** (optional, configured manually as config subentries, #67): several zones that belong to one opening, e.g. the two wings of a window. A zone group is a Home Assistant concept, not one of the panel, so it stays separate: the group gets its own device "Zone group <name>" / "Zonengruppe <name>" (manufacturer ABUS, like its detectors, since an empty one shows as unknown; model "Zone group" in Home Assistant's language; linked to the panel device; #200), and the member zones keep their devices, entities and names.

| Entity | Platform | Content |
|---|---|---|
| Group | binary_sensor | The group device's main entity, suggested as `binary_sensor.<installation>_<group>`; on while at least one member zone is open, off while all are closed, unknown otherwise (e.g. a member in tamper); device class from the group (window, door, …); attributes: member zone ids, open member zones. Belongs to the group's subentry |
| Omit | switch | Only if at least one member is omittable (and not excluded); suggested as `switch.<installation>_<group>_omit`. On while all omittable members are omitted (a member included again elsewhere turns it off; turning it on omits the rest). Turning it on or off sends the members one after another through the zone's omit command, each verified, holding the queue; members already in the target state and members that can't be omitted get nothing sent. A failure stops the sequence with one message naming the members not changed; changed members stay (no rollback, which would be further commands). Attributes: omitted members, members that can't be omitted. Belongs to the group's subentry; not hidden with the members (#136) |
| Problem | binary_sensor (problem, diagnostic) | #200: on while a listed member has a problem as its zone problem sensor defines it (a zone state other than open or closed, or a fault other than "zone open"), off while all listed members are read and have none, unknown otherwise (e.g. a listed member not read); unavailable without any listed member, like the group; from the REST API only. Attribute `problem_zones`. Belongs to the group's subentry; not hidden with the members |
| Battery, Supervision, Tamper | binary_sensor (battery / problem, diagnostic) | #200, only while the web interface is on: on while a listed member's web value is on, off while all are off, unknown otherwise (e.g. before the first read or for a member missing from the zone list); from the web interface only, like the members' (#56). Attributes `battery_low_zones`, `supervision_fault_zones` or `tamper_zones` (the members reporting it, named like `open_zones`; the group sensor's `zones` lists all members), `last_read`. Unavailable while the web interface is blocked; removed when it is turned off. No signal strength: each member has its own radio path |

A group has a name (unique), at least two zones of the selected partitions (none preselected) and a device class, by default "same as the zones": the class all member zones show (the user's "Show as" or the options), followed when it changes; if the zones differ, the user has to choose one; a zone belongs to at most one group. An area can be chosen: a new group device gets it; reconfiguring shows the device's current area and sets it, otherwise the device page manages it. "Hide grouped zones" marks the member zones' entities as hidden by the integration (they keep working); unticking it or removing a zone shows them again, while entities the user hid stay hidden. Adding, changing or deleting a group reloads the entry; deleting it removes its device and sensor. A member zone that the selected partitions no longer list (deleted at the panel, or its partition deselected) is ignored by the group sensor and raises a repair issue for the group, which points to reconfiguring it; the group is never changed automatically. A listed member that just wasn't read makes the sensor unknown instead, and without any listed member the sensor is unavailable. Groups are never formed from zone names (principle 4). The group flow sends nothing to the panel.

**Entity ids** (suggested at registration; users can rename them): `<domain>.<installation>_<partition>[_<entity>]` for partition entities, `<domain>.<installation>_<entity>` for the panel's own and `<domain>.<installation>_<zone>[_<entity>]` for zone entities, with the installation being the entry's title (the panel's system name) and all parts slugified. Home Assistant creates entity names, and so the `<entity>` part, in its language at the time (e.g. `sensor.alarmanlage_storungen` in German). The kind of zone in the device name (wireless, wired or IP zone, from the documented zone numbering 201–248, 301–304 and 101–106; other numbers keep the plain name) is not part of the entity id. Partition and panel entities get this from Home Assistant (panel device name plus entity name); zone entities, whose device is named after the zone, and group sensors suggest it explicitly (`<domain>.<installation>_<group>`).

**Unique ids:** `<config entry id>_partition_<partition id>_<entity>`, `<config entry id>_zone_<zone id>_<entity>` and `<config entry id>_group_<group id>_<entity>`. The group id is the subentry id. The API reports no serial number, so ids are tied to the config entry: removing and re-adding the integration creates new entities (entity ids can be renamed back in Home Assistant).

## Configuration

| Stored in | Content |
|---|---|
| Config entry data | Address, user code, password, certificate check (`verify_ssl`) and, for a self-signed certificate, its pinned fingerprint (`cert_fingerprint`, #149; missing or empty: the system's CA store), User-Agent override (advanced; empty = `ha-secvest/<version>`), `auth_failed` after a 401, `certificate_changed` after an untrusted certificate, `web_login_failed` after a failed web login (#56), `installation_name` once taken over in the options (#137; missing: the entry's title) |
| Config entry options | Selected partitions (`partitions`), status interval (`scan_interval`), excluded zones (`excluded_zones`), device class per zone (`zone_device_classes`), log interval (`log_interval`), codes for arming and disarming (`codes`, #116, #141: user name, salt, hash and `kdf` each), reading the web interface (`web_interface`, `web_interval` in hours, #56) |
| Config subentries | Zone groups (`zone_group`, #67); codes were subentries (`code`) until 1.2 |

**Address:** stored normalised as `https://host:port[/path]`. Without a scheme the panel's own port 4433 applies unless one is given; an https URL without a port means 443 (e.g. a reverse proxy). The normalised address (host, port and path) is the entry's unique id, since the API reports no serial number; it follows a reconfiguration. Setup validates the credentials with exactly one request (`GET /system/`) and takes the entry's title from the installation name. Only once the credentials are accepted, it reads the partitions (`GET /system/partitions/`) and the zone lists of the partitions that have zones, on the same connection, for the selection and the zones step; nothing else is sent during setup.

**Certificate at setup (#149):** with the check on, the address is followed by a certificate step before any credentials are sent. The certificate is read with a handshake that verifies it against the system's CA store, and only if that fails with a second one that accepts it (nothing is sent). A public certificate is shown for information (subject, issuer, validity, SHA-256 fingerprint); a self-signed one is shown the same way and has to be confirmed, then its fingerprint is pinned. The check of the credentials afterwards resumes the probe's TLS session. Reconfiguration shows the step only if the certificate or the kind of verification differs from what is stored.

**Reconfiguration** (#138): address, user code, password (empty keeps it; never prefilled) and certificate check can be changed without setting up again, so entities, names and settings stay. The User-Agent stays in the options. The new settings are checked with exactly one request (`GET /system/`) on a transport of their own; while the entry is loaded, the check holds its request queue ahead of polling and closes its connection first, so no round runs in between and there is never a second connection to the panel. A failed check changes nothing, starts no reauthentication (the 401 concerns the new credentials only) and polling goes on. On success the data is stored, `auth_failed` and `certificate_changed` are cleared, the unique id follows the address (refused if another entry has it), and the entry reloads: a loaded one through its update listener, one that isn't loaded (e.g. after a 401 at setup) from the flow. Another panel at the new address isn't noticed, since the API has no serial number; the form asks to add a new entry for one.

The user selects **partitions**, not zones. The zones are derived from the selected partitions (union; a zone in several partitions is created once), so new detectors in a selected partition appear automatically after a reload. Partitions without zones are deselected by default; at least one has to be selected. The selection is stored in the options as partition numbers (`partitions`). Individual zones can be excluded in the advanced options.

**Panel user:** a separate panel user of level "normal user" is enough — with rights for a partition, it reads, omits zones, arms and disarms like an administrator. The panel's partition rights are not visible in reads (every user sees all partitions), so the flow can't hide partitions the user may not operate; a command there fails with an empty 403 and is reported as "no permission". The documentation recommends giving the Home Assistant user rights for exactly the partitions it should operate.

Changing options, zone groups or the connection reloads the entry: one update listener compares the options (except the codes), the subentries, the User-Agent, the address, the credentials and the certificate check (with the pinned fingerprint) with the state at setup (Home Assistant doesn't allow its reloading options flow together with an update listener). A change of the codes doesn't reload: the alarm panels read the codes at each command, and the listener only lets them write their state, so whether they ask for a code shows at once (#141). The options flow starts with a menu: settings, codes, or taking over names. Taking over names is the one step of the options that sends a request: `GET /system/` once, like the app at its start, through the same queue; a 401 or the installer lock count as in a round; then the entry reloads (#137). Codes don't need the entry to be loaded (e.g. after a 401); add, change (choose the user, then name and code; an empty code keeps it) and remove each end the flow. The options flow sends nothing to the panel: it offers what the last polling round returned (zones of a newly selected partition are listed by id until the next round). The settings have two steps: partitions, status interval, log interval, the web interface and its interval (#56; turning it on is refused for credentials the web interface can't take) and (advanced) the User-Agent override, which is stored in the entry data; then the zones: excluded zones and a device class per zone (none by default). Setup ends with the same zones step (shared code), so zone types can be set right away; Home Assistant's own "Show as" still overrides the device class per entity. Device classes of zones that aren't shown, e.g. of a partition deselected for now, are kept.

Devices follow the configuration: at setup, zone devices that are no longer selected or are excluded are removed. This is decided from the partitions' zone lists, not from the zones read, so a zone the panel briefly doesn't report keeps its device and settings. Zone groups are never changed automatically: a member zone that is no longer listed raises a repair issue (see "Zone groups").

## Updates

Users install new versions over their existing config entry; an update never requires setting up again.

- **Stored data is versioned.** `VERSION` changes break compatibility, `MINOR_VERSION` changes don't. `async_migrate_entry` brings older entries up step by step (1.1 → 1.2 adds the zone settings' defaults, which setup stores since 0.1.7; 1.2 → 1.3 moves the codes from their subentries into the options and removes the subentries, #141; 1.3 → 1.4 only marks that a pinned fingerprint may be stored, existing entries keep their certificate check, #149; 1.4 → 1.5 adds the web interface's options, off, #56). Home Assistant refuses an entry of a newer major version itself, so a downgrade never misreads data; a newer minor version loads as it is.
- **Unique ids are stable** (see "Unique ids"); the entity registry test catches accidental changes.
- **Removed kinds of entities** are removed from the entity registry at setup, instead of staying as "no longer provided". The kinds are matched by unique id; entities of zones or partitions that are only temporarily missing are kept.
- **Devices** get their name and model at every start, so such changes need no migration.
- **Test set:** `tests/upgrade/stored_entries.json` holds the entry as each released version stored it, with the unique ids it registered and, from 0.3.0, its stored log state. The update test loads each with the current code: it has to load, keep every entity, take over the log state (so nothing is replayed) and send nothing beyond a normal round.

## Testing

- **API client:** unit tests against the fixtures of the specification (see [ADR 0004](adr/0004-fixtures.md)), including every error response.
- **Integration:** tests with Home Assistant's test helpers (`pytest-homeassistant`, before 2026.11 `pytest-homeassistant-custom-component`, imported through `tests/ha/`, #218) against a **fake panel**: a small HTTPS server that answers with the fixtures and simulates the observed behaviour (state changes and their rules, 409, ignored commands, omitted zones, alarms, installer lock, error responses, timeouts). It also closes idle connections and issues TLS session tickets, so session resumption is tested, and it fails a test if requests arrive in parallel. Requests whose answer the specification doesn't know (undocumented paths or filters, alarm states in a command, a direct `unset` during an alarm, repeating credentials after a 401, `Connection: close`) fail the test as well, instead of the fake guessing an answer. It also simulates the web interface (#56): the form login with a session id (or `0` and an error text), the zone list in the captured format, Info → Zentrale with neutral values (#194), sessions that end after idling, and the logout; Basic Auth sent to it, a repeated failed login, any other page (the main page, `events.cgx`) and a request while the installer is logged in fail the test. It lives in `tests/fake_panel.py`. It mirrors the reference installation (all zones in partition 1); `split_partitions()` gives partition 2 zones of its own and one shared with partition 1, for scenarios across partitions (#148).
- **Deprecations:** every test fails when Home Assistant reports a deprecated call by the integration, and a test looks up the names it imports from Home Assistant, so a deprecation shows up in CI and in the weekly beta run (#231).
- **CI:** linting (ruff), type checks (mypy), tests against the current and previous Home Assistant release and the declared minimum (ADR 0003), coverage of lines and branches at least 95 % (#151), hassfest and HACS validation (the Marketplace, HACS as part of Home Assistant from 2026.11, reads the same `hacs.json`, #219). Actions are pinned by commit; Dependabot proposes updates of actions and `uv.lock` weekly, except the Home Assistant pin, which moves with the release window.
- **Real panel:** the maintainer's manual tests against the reference panel go through a reverse proxy. They don't exercise the panel's TLS handshake or session resumption; those are covered by the measurements in ADR 0001 and by the fake panel.

## Open points

- None at the moment.
