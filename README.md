# GloBird HA

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz)
[![Validate](https://github.com/bolagnaise/globird-ha/actions/workflows/validate.yaml/badge.svg)](https://github.com/bolagnaise/globird-ha/actions/workflows/validate.yaml)

Read-only Home Assistant custom integration for the GloBird Energy customer portal.

This integration logs in to `https://myaccount.globirdenergy.com.au` and exposes account, balance, invoice, meter, usage, cost, and weather data as Home Assistant sensors.

## Install

### HACS

1. Open HACS in Home Assistant.
2. Go to **Custom repositories**.
3. Add `https://github.com/bolagnaise/globird-ha` as an **Integration** repository.
4. Install **GloBird HA** from HACS.
5. Restart Home Assistant.
6. Add the integration from **Settings > Devices & services > Add integration > GloBird HA**.

[Open this repository in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=bolagnaise&repository=globird-ha&category=integration)

If **GloBird HA** does not appear in the Add integration search after installing through HACS:

1. Confirm HACS installed version `0.1.3` or newer.
2. Restart Home Assistant, not just HACS.
3. Search **GloBird HA** from **Settings > Devices & services > Add integration**.
4. Check that `/config/custom_components/globird_ha/manifest.json` exists.
5. Check `home-assistant.log` for `globird_ha` or `config_flow` import errors.

### Manual

1. Copy `custom_components/globird_ha` into your Home Assistant `custom_components` directory.
2. Restart Home Assistant.
3. Add the integration from **Settings > Devices & services > Add integration > GloBird HA**.
4. Enter your GloBird portal email address and password.

## Entities

The integration creates one config entry and discovers all active services returned by the portal.

Account-level sensors include:

- Account balance
- Dashboard balance and recent transactions
- Latest invoice
- Signup services
- Last successful refresh
- Refresh status
- One account summary sensor per returned account

Service-level sensors include:

- Service status
- Meter info
- Latest data date
- Latest data status
- Recent usage total
- Latest day usage
- Recent solar export total
- Latest day solar export
- Recent cost total
- Latest daily cost
- ZeroHero status
- Expected monthly cost
- Billing period days
- Billing period cost
- Weather summary

### Home Assistant Energy dashboard

`Latest Day Usage` is a daily total returned by the GloBird portal, not a live
intraday meter. GloBird usage data normally trails by at least one day and the
entity only changes when a newer portal result is available. Electricity grid
history comes from the imported statistics described below, not from that
sensor. Use a live cumulative meter entity from your meter or another
integration when the Energy dashboard needs current-day coverage.

Gas service-level sensors include:

- Service status
- Meter info
- Latest gas reading
- Latest gas reading date

Recorder-safe daily summaries, the latest interval array, compact usage register totals, cost category totals, daily net cost totals, and incomplete cost days are exposed as sensor attributes. Daily usage and cost attributes keep the most recent rows and include count/truncation flags; full cached snapshots are available through Home Assistant diagnostics with sensitive fields redacted.

For gas services, historical basic-meter readings are also imported into Home Assistant recorder long-term statistics so historical charts can be populated from existing portal read history. Meter replacements and corrected lower reads are handled without losing subsequent consumption.

Electricity interval history is imported the same way, without extra portal requests. Each refresh turns the cached interval readings (5, 15 or 30 minutes) into hourly external statistics:

- **GloBird Grid import** is general import plus controlled load.
- **GloBird General import** is the general register, usually E1.
- **GloBird Controlled load** is controlled load, usually E2, and is omitted when the service has none.

Statistic IDs are scoped to the config entry and electricity service, with `globird_ha` as the source. A second electricity service is labelled `(2)`.

In **Settings > Dashboards > Energy > Electricity grid**, add either the grid-import statistic or the separate general and controlled statistics. Adding the combined statistic together with its components counts the same electricity twice. The existing usage sensors are rolling portal totals, so they are not the Energy Dashboard source.

The portal cache is about 31 days. A corrected day still inside that cache updates the affected hours and every later cumulative sum. A correction older than the cache is not visible and is left unchanged. The current local day is not imported. Importing can be turned off from the integration options; existing statistics are left in place.

### Daily usage bar graph

Meters that report every 5, 15 or 30 minutes are supported. The import stores hourly totals, which a statistics-graph card can roll up into daily bars.

1. On the GloBird HA entry in **Settings > Devices & services**, open the ⚙️ cog and turn on **Import electricity statistics**.
2. Restart or reload the integration if you have just copied an update, then wait for the log line `Imported grid_import electricity statistics`.
3. The first successful grid import also creates a persistent notification titled **GloBird daily usage graph**. It contains paste-ready card YAML with your statistic ID already filled in.

To add the card from that notification, or by hand:

1. Open a dashboard, click **Edit**, then **+** (Add card).
2. Scroll to the bottom of the card list and pick **Manual**.
3. Paste the YAML from the notification. If you no longer have it, go to **Developer tools > Statistics**, search for `grid`, and copy the ID under **GloBird Grid import**. It starts with `globird_ha:` and ends in `_grid_import`. Then paste this card and replace `globird_ha:REPLACE_ME` with that ID:

```yaml
type: statistics-graph
title: Daily grid import
chart_type: bar
period: day
days_to_show: 30
stat_types:
  - change
entities:
  - globird_ha:REPLACE_ME
```

You can also add **GloBird Grid import** in **Settings > Dashboards > Energy > Electricity grid > Grid consumption**. Add only that combined statistic, not the separate general and controlled statistics at the same time, or the same electricity is counted twice.

## Updates and data freshness

Home Assistant polls the GloBird portal every 30 minutes until all discovered electricity services have `ready` latest data for yesterday or newer. Gas services do not block that readiness check because basic-meter reads are not published daily. Once the electricity data is ready, or after a successful refresh for a gas-only account, polling slows until the configured daily polling start time on the next day to avoid unnecessary portal requests and repeated recorder updates for data that will not change again that day. The default start time is 00:05 local Home Assistant time, and it can be changed from the integration options if your GloBird account normally publishes data later. You can still force a check at any time with Home Assistant's standard **Update entity** action on any GloBird entity. Refresh Status only reports whether the latest portal fetch completed; it does not mean GloBird has finished publishing all derived daily usage, cost, and ZeroHero values.

GloBird usage and cost data normally trails by at least one day, and the portal can publish a fixed supply-charge row before the rest of that day's usage/export rows are ready. To avoid showing that early partial value as the latest daily cost, the integration only advances Latest Daily Cost to the newest cost date that has more than the fixed `SUPPLY` row. Latest Data Date only advances when usage and complete cost data are aligned for the same day. Latest Data Status reports `ready`, `waiting_for_cost`, `waiting_for_usage`, or `no_data` for automations that need to wait until a daily notification can safely use the latest date, cost, and ZeroHero sensors. If a newer incomplete date is visible from the portal, it is exposed in attributes on Latest Data Date, Latest Data Status, and cost sensors as `latest_available_day`, `latest_available_day_complete`, and `incomplete_days`.

ZeroHero status reports the latest complete portal result as `achieved` or `missed`, and exposes date-aware attributes so automations can tell whether that result is for the current Home Assistant local day. It reports `unknown` before any usable complete cost day is available.

Expected Monthly Cost projects the current billing period from completed daily net cost totals, using the latest invoice issue date as the billing-period start and a 30-day period. Billing Period Cost uses the same daily net totals so it matches the projection inputs. Billing Period Days uses Home Assistant's local date rather than the host process timezone.

Pricing/rate-plan sensors are not currently exposed. The portal exposes product metadata, but not enough rate detail has been validated to provide EMHASS-ready import/export price sensors safely.

## Notes

- This is read-only. It does not pay bills, submit meter reads, edit account details, or download PDFs.
- Captcha-required logins are reported as unsupported because they require browser interaction.
