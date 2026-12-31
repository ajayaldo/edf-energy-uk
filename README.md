# EDF Energy (Kraken)

A separate, read-only Home Assistant integration (`edf_energy_plus`) that shows more of what EDF's
customer API offers. It runs alongside `edf_energy` and does not change it.

- **Queries:** `custom_components/edf_energy_plus/queries.py`, each checked against EDF's published schema.
- **Feeds:** every topic is polled on its own, so one refused query does not blank the rest. The
  "Data feeds working" sensor lists each feed and EDF's error code.
- **Sensors appear only once EDF has a value for them.**
- **Three devices:** EDF Account, EDF Electricity MPAN and EDF Gas MPRN. Every sensor is shown with its device's
  name in front. The numbers are in each device's model and "Number" sensor, so hide them in screenshots.
- **Never requested:** names, addresses, emails, phone numbers, bank details.
- **Sign-in:** EDF email and password, then a saved refresh token. EDF has marked email and password
  sign-in as deprecated, with removal due on or after 21 September 2026.

The EDF logo is EDF's trademark and is only used to identify the service.

Unofficial: this project is not made, endorsed or supported by EDF. It has been tested with
simulated EDF data and one real account; which sensors appear depends on what EDF returns for your account.

## Install
Copy `custom_components/edf_energy_plus` into Home Assistant's `custom_components`, restart, then add
"EDF Energy (Kraken)" in Settings > Devices & services. To undo, remove the integration and the folder, then restart.

## Tests
Run `schema/fetch.py` first: it downloads EDF's schema, which is not kept in this repository.
`tests/check_queries.py` checks the queries, `tests/run.py` runs the unit tests (needs
`pytest-homeassistant-custom-component` and `graphql-core`), and `tests/smoke_live.py` starts a real
Home Assistant 2026.12.2 on localhost against a fake EDF. None of them use a real EDF account.
